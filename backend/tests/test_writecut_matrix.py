"""写闪 × 切槽「写闪吃切」复现矩阵。

覆盖：
1. 口径全局唯一
2. 先写后切（在途写闪 → 切槽整笔拒收，不升现运行，碰撞桶计一次）
3. 先切后写（切成后禁写现运行槽，杜绝现运行空写态）
4. 双人并发落点（随机先后，现运行格绝不被空/写态槽抢占，账实一致）
5. 半截脏双态回滚（写闪失败打回空）
6. 写闪失败后切槽不自动放行（未写满禁切）
7. 切成未写满缺口 → 回填完好 → 再切成
8. 无重叠写闪成功后切槽落成
9. 现运行槽禁写
10. 同槽在途写闪双开拒收
11. 重放对读 / 重启后仍一致 / 不变量
12. 碰撞桶不双账
13. 收口幂等
14. 切槽无操作
15. 回执互证（写闪/切槽/写态灯/现运行格/碰撞桶）
"""
from __future__ import annotations

import threading

import pytest

BOARD = 1
IDLE_SLOT = "B"
ACTIVE_SLOT = "A"
FW = 1


# ---------------------------------------------------------------- 辅助
def open_flash(client, board=BOARD, slot=IDLE_SLOT, fw=FW):
    return client.post("/api/写闪单", json={"board_id": board, "target_slot": slot, "firmware_id": fw})


def cut(client, board=BOARD, slot=IDLE_SLOT):
    return client.post("/api/启动链/切槽", json={"board_id": board, "target_slot": slot})


def close(client, oid, outcome="成功"):
    return client.post(f"/api/写闪单/{oid}/收口", json={"outcome": outcome})


def slot_state(ctx, board=BOARD, slot=IDLE_SLOT):
    conn = ctx.db.connect()
    try:
        row = conn.execute(
            "SELECT role, write_state, firmware_id, boot_color FROM slots WHERE board_id=? AND slot_key=?",
            (board, slot),
        ).fetchone()
        active = conn.execute("SELECT active_slot FROM boards WHERE id=?", (board,)).fetchone()["active_slot"]
        return dict(row), active
    finally:
        conn.close()


def bucket(client):
    return client.get("/api/写切碰撞桶").json()


def cross(client):
    return client.get("/api/写切裁决/对读").json()


def reset_domain(ctx):
    """并发轮次间把域内状态重置回种子形态并重建基线。"""
    conn = ctx.db.connect()
    try:
        conn.execute("DELETE FROM write_cut_collisions")
        conn.execute("DELETE FROM cut_orders")
        conn.execute("DELETE FROM arb_journal")
        conn.execute("DELETE FROM flash_orders")
        conn.execute(
            "UPDATE slots SET role='现运行', write_state='完好', firmware_id=1, boot_color='绿' "
            "WHERE board_id=1 AND slot_key='A'"
        )
        conn.execute(
            "UPDATE slots SET role='空闲', write_state='空', firmware_id=NULL, boot_color='灰' "
            "WHERE board_id=1 AND slot_key='B'"
        )
        conn.execute("UPDATE boards SET active_slot='A' WHERE id=1")
        conn.execute("UPDATE boot_chain SET pending_slot=NULL, color='绿', fail_streak=0 WHERE board_id=1")
        conn.commit()
        ctx.replay.ensure_baseline(conn)
        conn.commit()
    finally:
        conn.close()


# ---------------------------------------------------------------- 1 口径
def test_01_policy_is_fixed_flash_eats_cut(ctx):
    doc = ctx.client.get("/api/写切裁决/口径").json()
    assert doc["先后口径"] == "写闪吃切"
    assert doc["赢家"] == "写闪"


# ---------------------------------------------------------------- 2 先写后切
def test_02_write_then_cut_collision_rejects_and_never_promotes(ctx):
    r = open_flash(ctx.client)
    assert r.status_code == 200
    oid = r.json()["id"]
    assert r.json()["status"] == "写闪中"

    cr = cut(ctx.client)
    assert cr.status_code == 409  # 终局拒收，不是忙线
    body = cr.json()
    assert body["裁决口径"] == "写闪吃切"
    assert body["reason"] == "写切碰撞_写闪吃切"
    assert body["verdict"] == "已拒收"

    s, active = slot_state(ctx)
    assert active == ACTIVE_SLOT            # 现运行格未被改写
    assert s["role"] == "空闲"               # 目标槽未升现运行
    assert s["write_state"] == "写闪中"      # 写闪仍在途，未被切槽打回空

    bk = bucket(ctx.client)
    assert bk["碰撞条数"] == 1
    row = bk["桶"][0]
    assert row["winner"] == "写闪" and row["policy"] == "写闪吃切"
    assert row["flash_order_id"] == oid
    assert row["cut_order_id"] == body["id"]
    # 切槽单本身记为已拒收
    cuts = ctx.client.get("/api/启动链/切槽单").json()
    assert cuts[0]["verdict"] == "已拒收"


# ---------------------------------------------------------------- 3 先切后写
def test_03_cut_commits_then_writing_active_slot_is_blocked(ctx):
    # 先把空闲槽 B 写满
    oid = open_flash(ctx.client).json()["id"]
    close(ctx.client, oid, "成功")
    # 切槽先落成：B 升现运行
    assert cut(ctx.client).status_code == 200
    _, active = slot_state(ctx)
    assert active == "B"
    # 此时对现运行槽 B 开写 → 终局拒收，保护现运行写态恒完好
    wr = open_flash(ctx.client, slot="B")
    assert wr.status_code == 409
    assert wr.json()["原因码"] == "现运行槽禁写"
    s, active2 = slot_state(ctx, slot="B")
    assert active2 == "B" and s["write_state"] == "完好" and s["role"] == "现运行"
    assert bucket(ctx.client)["碰撞条数"] == 0  # 禁写不进写切碰撞桶


# ---------------------------------------------------------------- 4 双人并发
def test_04_concurrent_write_and_cut_never_promotes_unwritten_slot(ctx):
    rounds = 24
    for _ in range(rounds):
        reset_domain(ctx)
        barrier = threading.Barrier(2)
        outcomes = {}

        def writer():
            barrier.wait()
            try:
                with ctx.arb.arb_tx() as conn:
                    o = ctx.arb.open_flash(conn, BOARD, IDLE_SLOT, FW)
                outcomes["flash"] = ("ok", o["id"])
            except ctx.arb.ArbError as e:
                outcomes["flash"] = ("err", e.reason)

        def cutter():
            barrier.wait()
            try:
                with ctx.arb.arb_tx() as conn:
                    ctx.arb.cut_slot(conn, BOARD, IDLE_SLOT)
                outcomes["cut"] = ("ok", None)
            except ctx.arb.ArbError as e:
                outcomes["cut"] = ("err", e.reason)

        t1 = threading.Thread(target=writer)
        t2 = threading.Thread(target=cutter)
        t1.start(); t2.start(); t1.join(); t2.join()

        s, active = slot_state(ctx)
        # 无论谁先串行化，B 都绝不允许升现运行（空槽禁切 / 在途碰撞禁切）。
        assert active == "A"
        assert s["role"] == "空闲"
        # 现运行槽永远完好；B 若有写态只能是 写闪中/空，绝不能是「现运行+非完好」。
        assert not (s["role"] == "现运行" and s["write_state"] != "完好")

        bk = bucket(ctx.client)
        # 碰撞桶每条都对应一次真实的在途写闪碰撞，且切槽单为已拒收。
        for row in bk["桶"]:
            assert row["winner"] == "写闪"
        assert cross(ctx.client)["一致"] is True

        # 若写闪落成在途，则收口清理，避免污染下一轮 reset 外的断言。
        if outcomes.get("flash", ("",))[0] == "ok":
            fid = outcomes["flash"][1]
            close(ctx.client, fid, "成功")


# ---------------------------------------------------------------- 5 半截脏双态回滚
def test_05_failed_flash_rolls_back_to_empty(ctx):
    oid = open_flash(ctx.client).json()["id"]
    s, _ = slot_state(ctx)
    assert s["write_state"] == "写闪中" and s["firmware_id"] == FW

    r = close(ctx.client, oid, "失败")
    assert r.status_code == 200
    assert r.json()["status"] == "已失败"
    s, active = slot_state(ctx)
    assert s["write_state"] == "空"
    assert s["firmware_id"] is None
    assert s["role"] == "空闲" and s["boot_color"] == "灰"
    assert active == "A"
    # 重放投影必须等于回滚后的实表
    assert cross(ctx.client)["一致"] is True


# ---------------------------------------------------------------- 6 失败后切槽不自动放行
def test_06_cut_not_auto_released_after_failed_flash(ctx):
    oid = open_flash(ctx.client).json()["id"]
    close(ctx.client, oid, "失败")
    before = bucket(ctx.client)["碰撞条数"]

    cr = cut(ctx.client)
    assert cr.status_code == 409
    assert cr.json()["reason"] == "目标槽未写满"   # 缺口可核，未装作完好
    _, active = slot_state(ctx)
    assert active == "A"                          # 没有自动放行升现运行
    assert bucket(ctx.client)["碰撞条数"] == before  # 未写满禁切不进碰撞桶


# ---------------------------------------------------------------- 7 缺口回填后再切
def test_07_fill_gap_then_cut_commits(ctx):
    # 空槽直接切 → 拒收（缺口）
    first = cut(ctx.client)
    assert first.status_code == 409 and first.json()["reason"] == "目标槽未写满"
    # 回填：写闪成功 → 完好
    oid = open_flash(ctx.client).json()["id"]
    close(ctx.client, oid, "成功")
    s, _ = slot_state(ctx)
    assert s["write_state"] == "完好"
    # 再切 → 落成，且现运行写态完好
    assert cut(ctx.client).status_code == 200
    s, active = slot_state(ctx)
    assert active == "B" and s["role"] == "现运行" and s["write_state"] == "完好"
    assert cross(ctx.client)["一致"] is True


# ---------------------------------------------------------------- 8 无重叠写闪成功后切槽
def test_08_successful_flash_then_cut_without_overlap(ctx):
    oid = open_flash(ctx.client).json()["id"]
    close(ctx.client, oid, "成功")
    assert bucket(ctx.client)["碰撞条数"] == 0
    r = cut(ctx.client)
    assert r.status_code == 200
    assert r.json()["切槽回执"]["verdict"] == "已落成"
    assert bucket(ctx.client)["碰撞条数"] == 0  # 无重叠不进桶


# ---------------------------------------------------------------- 9 现运行槽禁写
def test_09_cannot_flash_active_slot(ctx):
    r = open_flash(ctx.client, slot=ACTIVE_SLOT)
    assert r.status_code == 409 and r.json()["原因码"] == "现运行槽禁写"
    s, active = slot_state(ctx, slot=ACTIVE_SLOT)
    assert s["write_state"] == "完好" and active == "A"


# ---------------------------------------------------------------- 10 双开拒收
def test_10_duplicate_inflight_flash_rejected_not_busy(ctx):
    open_flash(ctx.client)
    r2 = open_flash(ctx.client)
    assert r2.status_code == 409 and r2.json()["原因码"] == "同槽已有在途写闪"
    # 仍是同一张在途单，没有产生第二张
    rows = [o for o in ctx.client.get("/api/写闪单").json() if o["status"] == "写闪中"]
    assert len(rows) == 1


# ---------------------------------------------------------------- 11 重放/重启/不变量
def test_11_replay_matches_and_survives_reopen(ctx):
    oid = open_flash(ctx.client).json()["id"]
    cut(ctx.client)  # 碰撞拒收
    close(ctx.client, oid, "成功")
    cut(ctx.client)  # 现落成
    cc = cross(ctx.client)
    assert cc["一致"] is True
    assert cc["差异"] == [] and cc["不变量违例"] == []

    # 模拟重启：用全新连接重开同一库文件再对读
    conn = ctx.db.connect()
    try:
        again = ctx.replay.cross_check(conn)
        assert again["一致"] is True and again["不变量违例"] == []
    finally:
        conn.close()


# ---------------------------------------------------------------- 12 碰撞桶不双账
def test_12_bucket_no_double_counting(ctx):
    for _ in range(3):
        oid = open_flash(ctx.client).json()["id"]
        cr = cut(ctx.client)
        assert cr.status_code == 409
        close(ctx.client, oid, "成功")
        cut(ctx.client)  # 落成，不进桶
        # 为下一轮把 B 降回：切回 A（A 仍完好）
        cut(ctx.client, slot="A")
    bk = bucket(ctx.client)
    assert bk["碰撞条数"] == 3
    conn = ctx.db.connect()
    try:
        rejected = conn.execute(
            "SELECT COUNT(*) c FROM cut_orders WHERE reason='写切碰撞_写闪吃切'"
        ).fetchone()["c"]
        committed_in_bucket = conn.execute(
            """
            SELECT COUNT(*) c FROM write_cut_collisions w
            JOIN cut_orders cu ON cu.id=w.cut_order_id WHERE cu.verdict!='已拒收'
            """
        ).fetchone()["c"]
    finally:
        conn.close()
    assert rejected == 3 and committed_in_bucket == 0
    assert cross(ctx.client)["一致"] is True


# ---------------------------------------------------------------- 13 收口幂等
def test_13_close_idempotent(ctx):
    oid = open_flash(ctx.client).json()["id"]
    first = close(ctx.client, oid, "成功").json()
    second = close(ctx.client, oid, "成功").json()
    assert first["end_seq"] == second["end_seq"]
    assert second["status"] == "已完成"
    s, _ = slot_state(ctx)
    assert s["write_state"] == "完好"


# ---------------------------------------------------------------- 14 切槽无操作
def test_14_cut_already_active_is_noop(ctx):
    r = cut(ctx.client, slot=ACTIVE_SLOT)
    assert r.status_code == 200
    assert r.json()["切槽回执"]["verdict"] == "无操作"
    assert bucket(ctx.client)["碰撞条数"] == 0


# ---------------------------------------------------------------- 15 回执互证
def test_15_receipts_lamps_grid_and_bucket_corroborate(ctx):
    fr = open_flash(ctx.client).json()
    assert fr["begin_seq"] > 0 and fr["裁决口径"] == "写闪吃切"
    # 写态灯
    slots = {s["slot_key"]: s for s in ctx.client.get("/api/闪槽").json() if s["board_id"] == BOARD}
    assert slots["B"]["write_state"] == "写闪中"
    # 现运行格
    boards = {b["id"]: b for b in ctx.client.get("/api/板卡").json()}
    assert boards[BOARD]["active_slot"] == "A"
    # 切槽回执与碰撞桶互证
    cr = cut(ctx.client).json()
    bk = bucket(ctx.client)["桶"][0]
    assert bk["cut_order_id"] == cr["id"] and bk["flash_order_id"] == fr["id"]
    assert cr["槽位快照"]["写态灯"] == "写闪中"
    assert cr["槽位快照"]["板现运行格"] == "A"
    # 收口回执带 end_seq，灯转完好
    done = close(ctx.client, fr["id"], "成功").json()
    assert done["end_seq"] >= fr["begin_seq"]
    slots2 = {s["slot_key"]: s for s in ctx.client.get("/api/闪槽").json() if s["board_id"] == BOARD}
    assert slots2["B"]["write_state"] == "完好"
