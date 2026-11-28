"""写闪 × 切槽 同板争用裁决域。

全局唯一先后口径（贯穿全工程，禁止再分叉）：
    POLICY = "写闪吃切"

语义：
- 同板同槽，切槽落笔时刻若与任一「写闪中」区间（已开未收口，end_seq 为空）重叠，
  切槽整笔终局拒收：目标槽不升现运行，写切碰撞桶计且仅计一次。
- 写闪先成、切槽后到且无区间重叠：不构成碰撞，切槽可正常落成。
- 写闪失败：槽位打回空、解绑固件、写态灯灭；与之重叠的切槽不会被自动放行。
- 现运行槽写态恒为「完好」，故对现运行槽开写直接终局拒收（杜绝现运行空写态）。
- 所有裁决追加进 arb_journal（单调 seq），读侧可据此重放重建，见 services/replay.py。

注意：这里只处理写闪与切槽争用；回退拨由另题负责，本域不改动其口径。
"""
from __future__ import annotations

import json
import threading
from contextlib import contextmanager
from typing import Any

from app.db import connect
from app.services.common import now_iso

# ---------------------------------------------------------------- 全局口径
POLICY = "写闪吃切"
WINNER_FLASH = "写闪"

# 写闪单状态
FLASH_OPEN = "写闪中"
FLASH_DONE = "已完成"
FLASH_FAILED = "已失败"

# 槽位写态灯
WS_EMPTY = "空"
WS_WRITING = "写闪中"
WS_GOOD = "完好"

ROLE_ACTIVE = "现运行"
ROLE_IDLE = "空闲"

# 切槽裁决
CUT_COMMITTED = "已落成"
CUT_REJECTED = "已拒收"
CUT_NOOP = "无操作"

# 终局拒收原因码（不是忙线：调用方不得重试原笔，需重新开单）
R_COLLISION = "写切碰撞_写闪吃切"
R_SLOT_NOT_GOOD = "目标槽未写满"
R_ACTIVE_SLOT = "现运行槽禁写"
R_DOUBLE_FLASH = "同槽已有在途写闪"
R_NOT_FOUND = "对象不存在"


class ArbError(Exception):
    """裁决域终局错误。携带 HTTP 状态码与结构化回执。"""

    def __init__(self, status_code: int, reason: str, message: str, receipt: dict[str, Any] | None = None):
        super().__init__(message)
        self.status_code = status_code
        self.reason = reason
        self.message = message
        self.receipt = receipt or {"裁决口径": POLICY, "原因码": reason, "说明": message}


# 进程内裁决串行点：与 SQLite 写事务配合，保证「检查—裁决—落笔」同笔原子。
# 部署约束：API 以单 uvicorn worker 运行（见 backend/Dockerfile），故进程内 RLock
# 即可串行化全部裁决；连接层另开 WAL + busy_timeout 兜底偶发跨连接写竞争。
# 若未来改为多 worker/多进程，需把本锁换成跨进程互斥（如 SQLite 写事务 BEGIN IMMEDIATE）。
_ARB_LOCK = threading.RLock()


@contextmanager
def arb_tx():
    """裁决事务：自持连接，锁贯穿到 commit，消除「检查—落笔—提交」窗口。

    - ArbError 是预期内的终局裁决（含拒收）：其审计/碰撞账必须落库，故显式提交，
      再把异常向上抛给 HTTP 层转结构化回执——绝不因回滚抹掉拒收账，也不依赖
      外层上下文的隐式行为。
    - 任何其它异常：显式回滚，保证半截脏双态不外泄。
    """
    conn = connect()
    with _ARB_LOCK:
        try:
            yield conn
        except ArbError:
            conn.commit()
            raise
        except BaseException:
            conn.rollback()
            raise
        else:
            conn.commit()
        finally:
            conn.close()


def _journal(conn, kind: str, board_id: int, slot_key: str, ref_table: str | None,
             ref_id: int | None, payload: dict[str, Any], ts: str) -> int:
    cur = conn.execute(
        """
        INSERT INTO arb_journal(kind, board_id, slot_key, ref_table, ref_id, payload, at)
        VALUES (?,?,?,?,?,?,?)
        """,
        (kind, board_id, slot_key, ref_table, ref_id, json.dumps(payload, ensure_ascii=False), ts),
    )
    return int(cur.lastrowid)


def _legacy_event(conn, kind: str, ref: str, detail: str, ts: str) -> None:
    conn.execute(
        "INSERT INTO events(kind, ref, detail, at) VALUES (?,?,?,?)",
        (kind, ref, detail, ts),
    )


def _slot(conn, board_id: int, slot_key: str):
    return conn.execute(
        "SELECT * FROM slots WHERE board_id=? AND slot_key=?",
        (board_id, slot_key),
    ).fetchone()


def _open_flash_order(conn, board_id: int, slot_key: str):
    return conn.execute(
        """
        SELECT * FROM flash_orders
        WHERE board_id=? AND target_slot=? AND status=?
        ORDER BY id DESC LIMIT 1
        """,
        (board_id, slot_key, FLASH_OPEN),
    ).fetchone()


def _slot_snapshot(conn, board_id: int, slot_key: str) -> dict[str, Any]:
    row = _slot(conn, board_id, slot_key)
    board = conn.execute("SELECT active_slot FROM boards WHERE id=?", (board_id,)).fetchone()
    return {
        "板卡": board_id,
        "槽": slot_key,
        "角色": row["role"],
        "写态灯": row["write_state"],
        "固件id": row["firmware_id"],
        "板现运行格": board["active_slot"] if board else None,
    }


# ---------------------------------------------------------------- 写闪开单
def open_flash(conn, board_id: int, target_slot: str, firmware_id: int) -> dict[str, Any]:
    ts = now_iso()
    with _ARB_LOCK:
        board = conn.execute("SELECT * FROM boards WHERE id=?", (board_id,)).fetchone()
        fw = conn.execute("SELECT * FROM firmwares WHERE id=?", (firmware_id,)).fetchone()
        slot = _slot(conn, board_id, target_slot)
        if not board or not fw or not slot:
            raise ArbError(400, R_NOT_FOUND, "板卡/固件/槽位不存在")

        # 不变量：现运行槽写态必须恒为完好，禁止把现运行槽拖入半截写态。
        if slot["role"] == ROLE_ACTIVE or board["active_slot"] == target_slot:
            begin_seq = _journal(
                conn, "写闪拒", board_id, target_slot, None, None,
                {"原因码": R_ACTIVE_SLOT, "固件id": firmware_id}, ts,
            )
            _legacy_event(conn, "写闪拒收", f"board-{board_id}",
                          f"现运行槽 {target_slot} 禁写（seq={begin_seq}）", ts)
            raise ArbError(409, R_ACTIVE_SLOT,
                           f"槽 {target_slot} 为现运行槽，禁止开写（保护现运行写态恒完好）")

        # 同槽在途写闪：终局拒收，而非只弹忙线。
        if _open_flash_order(conn, board_id, target_slot) is not None:
            begin_seq = _journal(
                conn, "写闪拒", board_id, target_slot, None, None,
                {"原因码": R_DOUBLE_FLASH, "固件id": firmware_id}, ts,
            )
            _legacy_event(conn, "写闪拒收", f"board-{board_id}",
                          f"同槽在途写闪冲突（seq={begin_seq}）", ts)
            raise ArbError(409, R_DOUBLE_FLASH,
                           f"槽 {target_slot} 已有在途写闪，本笔终局拒收，请待其收口后另开新单")

        begin_seq = _journal(
            conn, "写闪开", board_id, target_slot, "flash_orders", None,
            {"固件id": firmware_id, "固件版本": fw["version"]}, ts,
        )
        cur = conn.execute(
            """
            INSERT INTO flash_orders(board_id, target_slot, firmware_id, status, note, created_at, begin_seq)
            VALUES (?,?,?,?,?,?,?)
            """,
            (board_id, target_slot, firmware_id, FLASH_OPEN, f"{POLICY}域开写", ts, begin_seq),
        )
        oid = int(cur.lastrowid)
        # 写态灯转写闪中；固件先挂为待落盘版本，角色保持空闲（未收口绝不升现运行）。
        conn.execute(
            "UPDATE slots SET write_state=?, firmware_id=? WHERE id=?",
            (WS_WRITING, firmware_id, slot["id"]),
        )
        _legacy_event(conn, "写闪", f"order-{oid}",
                      f"开写闪 {board['name']}/{target_slot}（seq={begin_seq}）", ts)
        row = conn.execute("SELECT * FROM flash_orders WHERE id=?", (oid,)).fetchone()
        receipt = dict(row)
        receipt["裁决口径"] = POLICY
        receipt["槽位快照"] = _slot_snapshot(conn, board_id, target_slot)
        return receipt


# ---------------------------------------------------------------- 写闪收口
def close_flash(conn, order_id: int, outcome: str) -> dict[str, Any]:
    if outcome not in ("成功", "失败"):
        raise ArbError(400, "收口参数非法", "outcome 只允许 成功/失败")
    ts = now_iso()
    with _ARB_LOCK:
        order = conn.execute("SELECT * FROM flash_orders WHERE id=?", (order_id,)).fetchone()
        if not order:
            raise ArbError(404, R_NOT_FOUND, "写闪单不存在")
        # 幂等：已收口单原样回显，不重复落账。
        if order["status"] != FLASH_OPEN:
            receipt = dict(order)
            receipt["裁决口径"] = POLICY
            receipt["槽位快照"] = _slot_snapshot(conn, order["board_id"], order["target_slot"])
            return receipt

        board_id, slot_key = order["board_id"], order["target_slot"]
        slot = _slot(conn, board_id, slot_key)

        if outcome == "成功":
            end_seq = _journal(
                conn, "写闪成", board_id, slot_key, "flash_orders", order_id,
                {"固件id": order["firmware_id"]}, ts,
            )
            conn.execute(
                "UPDATE flash_orders SET status=?, note=?, end_seq=? WHERE id=?",
                (FLASH_DONE, "写闪落成，写态灯转完好", end_seq, order_id),
            )
            conn.execute(
                "UPDATE slots SET write_state=? WHERE id=?",
                (WS_GOOD, slot["id"]),
            )
            _legacy_event(conn, "写闪收口", f"order-{order_id}",
                          f"写闪落成（seq={end_seq}），槽 {slot_key} 完好", ts)
        else:
            # 半截脏双态回滚：打回空、解绑固件、灯灭、角色不变（本就空闲）。
            end_seq = _journal(
                conn, "写闪败", board_id, slot_key, "flash_orders", order_id,
                {"固件id": order["firmware_id"], "回滚": "槽位打回空"}, ts,
            )
            conn.execute(
                "UPDATE flash_orders SET status=?, note=?, end_seq=? WHERE id=?",
                (FLASH_FAILED, "写闪失败，槽位回滚为空", end_seq, order_id),
            )
            conn.execute(
                "UPDATE slots SET write_state=?, firmware_id=NULL, boot_color=? WHERE id=?",
                (WS_EMPTY, "灰", slot["id"]),
            )
            _legacy_event(conn, "写闪收口", f"order-{order_id}",
                          f"写闪失败回滚（seq={end_seq}），槽 {slot_key} 打回空", ts)

        row = conn.execute("SELECT * FROM flash_orders WHERE id=?", (order_id,)).fetchone()
        receipt = dict(row)
        receipt["裁决口径"] = POLICY
        receipt["槽位快照"] = _slot_snapshot(conn, board_id, slot_key)
        return receipt


# ---------------------------------------------------------------- 切槽
def cut_slot(conn, board_id: int, target_slot: str) -> dict[str, Any]:
    ts = now_iso()
    with _ARB_LOCK:
        board = conn.execute("SELECT * FROM boards WHERE id=?", (board_id,)).fetchone()
        slot = _slot(conn, board_id, target_slot)
        if not board or not slot:
            raise ArbError(400, R_NOT_FOUND, "板卡或槽位不存在")

        cut_seq = _journal(
            conn, "切槽请", board_id, target_slot, None, None,
            {"请求时写态": slot["write_state"], "请求时角色": slot["role"]}, ts,
        )

        # 已现运行：无操作，不开碰撞桶（不存在争用）。
        if board["active_slot"] == target_slot or slot["role"] == ROLE_ACTIVE:
            cur = conn.execute(
                """
                INSERT INTO cut_orders(board_id, target_slot, seq, verdict, reason, created_at)
                VALUES (?,?,?,?,?,?)
                """,
                (board_id, target_slot, cut_seq, CUT_NOOP, "目标已是现运行", ts),
            )
            cut_id = int(cur.lastrowid)
            _legacy_event(conn, "切槽", f"board-{board_id}",
                          f"切 {target_slot} 无操作（已现运行, seq={cut_seq}）", ts)
            return _cut_receipt(conn, cut_id)

        # 核心碰撞判定：同槽存在 end_seq 为空的写闪区间 => 写闪吃切。
        open_flash = _open_flash_order(conn, board_id, target_slot)
        if open_flash is not None:
            cur = conn.execute(
                """
                INSERT INTO cut_orders(board_id, target_slot, seq, verdict, reason, created_at)
                VALUES (?,?,?,?,?,?)
                """,
                (board_id, target_slot, cut_seq, CUT_REJECTED, R_COLLISION, ts),
            )
            cut_id = int(cur.lastrowid)
            col_cur = conn.execute(
                """
                INSERT INTO write_cut_collisions(
                    board_id, slot_key, flash_order_id, cut_order_id, policy, winner,
                    flash_begin_seq, cut_seq, note, created_at)
                VALUES (?,?,?,?,?,?,?,?,?,?)
                """,
                (board_id, target_slot, open_flash["id"], cut_id, POLICY, WINNER_FLASH,
                 open_flash["begin_seq"], cut_seq,
                 f"写闪单#{open_flash['id']}在途，切槽单#{cut_id}整笔拒收，槽不升现运行", ts),
            )
            collision_id = int(col_cur.lastrowid)
            conn.execute(
                "UPDATE cut_orders SET collision_id=? WHERE id=?",
                (collision_id, cut_id),
            )
            _journal(
                conn, "切槽拒", board_id, target_slot, "cut_orders", cut_id,
                {"原因码": R_COLLISION, "碰撞桶id": collision_id,
                 "写闪单": open_flash["id"], "赢家": WINNER_FLASH}, ts,
            )
            _legacy_event(conn, "写切碰撞", f"cut-{cut_id}",
                          f"槽 {target_slot} 写闪吃切：切槽拒收，碰撞桶#{collision_id}", ts)
            receipt = _cut_receipt(conn, cut_id)
            raise ArbError(409, R_COLLISION,
                           f"槽 {target_slot} 有在途写闪（写闪单#{open_flash['id']}），"
                           "按写闪吃切本笔切槽整笔失败，目标槽不升现运行",
                           receipt=receipt)

        # 无在途写闪，但槽位未写满（空）：禁止升现运行，杜绝「现运行空写态」。
        if slot["write_state"] != WS_GOOD:
            cur = conn.execute(
                """
                INSERT INTO cut_orders(board_id, target_slot, seq, verdict, reason, created_at)
                VALUES (?,?,?,?,?,?)
                """,
                (board_id, target_slot, cut_seq, CUT_REJECTED, R_SLOT_NOT_GOOD, ts),
            )
            cut_id = int(cur.lastrowid)
            _journal(
                conn, "切槽拒", board_id, target_slot, "cut_orders", cut_id,
                {"原因码": R_SLOT_NOT_GOOD, "当前写态": slot["write_state"]}, ts,
            )
            _legacy_event(conn, "切槽拒收", f"cut-{cut_id}",
                          f"槽 {target_slot} 写态={slot['write_state']}，未写满禁切（seq={cut_seq}）", ts)
            receipt = _cut_receipt(conn, cut_id)
            raise ArbError(409, R_SLOT_NOT_GOOD,
                           f"槽 {target_slot} 写态为 {slot['write_state']}，未写满不可升现运行",
                           receipt=receipt)

        # 无碰撞且槽位完好：切槽整笔落成（角色/现运行格/启动链同笔更新）。
        conn.execute(
            "UPDATE slots SET role=? WHERE board_id=? AND slot_key!=?",
            (ROLE_IDLE, board_id, target_slot),
        )
        conn.execute(
            "UPDATE slots SET role=? WHERE board_id=? AND slot_key=?",
            (ROLE_ACTIVE, board_id, target_slot),
        )
        conn.execute(
            "UPDATE boards SET active_slot=? WHERE id=?",
            (target_slot, board_id),
        )
        conn.execute(
            "UPDATE boot_chain SET pending_slot=NULL, color=?, fail_streak=0, updated_at=? WHERE board_id=?",
            ("绿", ts, board_id),
        )
        cur = conn.execute(
            """
            INSERT INTO cut_orders(board_id, target_slot, seq, verdict, reason, created_at)
            VALUES (?,?,?,?,?,?)
            """,
            (board_id, target_slot, cut_seq, CUT_COMMITTED, None, ts),
        )
        cut_id = int(cur.lastrowid)
        _journal(
            conn, "切槽成", board_id, target_slot, "cut_orders", cut_id,
            {"升现运行": target_slot}, ts,
        )
        _legacy_event(conn, "切槽", f"board-{board_id}",
                      f"切到 {target_slot} 落成（seq={cut_seq}）", ts)
        return _cut_receipt(conn, cut_id)


def _cut_receipt(conn, cut_id: int) -> dict[str, Any]:
    row = conn.execute("SELECT * FROM cut_orders WHERE id=?", (cut_id,)).fetchone()
    receipt = dict(row)
    receipt["裁决口径"] = POLICY
    receipt["槽位快照"] = _slot_snapshot(conn, row["board_id"], row["target_slot"])
    return receipt


# ---------------------------------------------------------------- 碰撞桶
def list_collisions(conn) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT c.*, f.status AS flash_status, cu.verdict AS cut_verdict
        FROM write_cut_collisions c
        JOIN flash_orders f ON f.id = c.flash_order_id
        JOIN cut_orders cu ON cu.id = c.cut_order_id
        ORDER BY c.id
        """
    ).fetchall()
    return [dict(r) for r in rows]
