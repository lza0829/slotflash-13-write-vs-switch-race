"""读侧重放与对读（单一账本，禁止双账）。

arb_journal 是写闪×切槽裁决的唯一追加账本。本模块：
1. ensure_baseline：库首次进入裁决域时，落一条「基线」快照作为重放起点（重启安全、幂等）。
2. replay：从基线起按 seq 重放全部裁决，重建每槽写态灯/角色与每板现运行格。
3. cross_check：把重放投影与 slots/boards 实表投影逐格对读，并校验硬性不变量，
   任何不一致都显式报出，不允许「写态灯与现运行格对照碰撞桶后双账」。
"""
from __future__ import annotations

import json

from app.services import arbitration as arb
from app.services.common import now_iso


def ensure_baseline(conn) -> int | None:
    """若无基线则落一条全量快照。返回基线 seq（已存在则返回既有 seq）。"""
    existing = conn.execute(
        "SELECT seq FROM arb_journal WHERE kind='基线' ORDER BY seq LIMIT 1"
    ).fetchone()
    if existing:
        return int(existing["seq"])

    ts = now_iso()
    boards = conn.execute("SELECT id, active_slot FROM boards ORDER BY id").fetchall()
    slots = conn.execute(
        "SELECT board_id, slot_key, role, write_state, firmware_id FROM slots ORDER BY board_id, slot_key"
    ).fetchall()
    snapshot = {
        "boards": [dict(b) for b in boards],
        "slots": [dict(s) for s in slots],
    }
    cur = conn.execute(
        """
        INSERT INTO arb_journal(kind, board_id, slot_key, ref_table, ref_id, payload, at)
        VALUES ('基线', 0, '*', NULL, NULL, ?, ?)
        """,
        (json.dumps(snapshot, ensure_ascii=False), ts),
    )
    return int(cur.lastrowid)


def _blank_state() -> dict:
    return {"slots": {}, "boards": {}}


def replay(conn) -> dict:
    """从基线重放，返回 {slots: {(board,slot): {...}}, boards: {board: active_slot}}。"""
    rows = conn.execute(
        "SELECT * FROM arb_journal ORDER BY seq ASC"
    ).fetchall()
    state = _blank_state()
    started = False

    for r in rows:
        payload = json.loads(r["payload"])
        if r["kind"] == "基线":
            state = _blank_state()
            for s in payload["slots"]:
                state["slots"][(s["board_id"], s["slot_key"])] = {
                    "role": s["role"],
                    "write_state": s["write_state"],
                    "firmware_id": s["firmware_id"],
                }
            for b in payload["boards"]:
                state["boards"][b["id"]] = b["active_slot"]
            started = True
            continue
        if not started:
            # 理论上不会出现：基线永远是首条。防御性跳过。
            continue

        key = (r["board_id"], r["slot_key"])
        slot = state["slots"].setdefault(
            key, {"role": arb.ROLE_IDLE, "write_state": arb.WS_EMPTY, "firmware_id": None}
        )

        if r["kind"] == "写闪开":
            slot["write_state"] = arb.WS_WRITING
            slot["firmware_id"] = payload.get("固件id")
        elif r["kind"] == "写闪成":
            slot["write_state"] = arb.WS_GOOD
            slot["firmware_id"] = payload.get("固件id", slot["firmware_id"])
        elif r["kind"] == "写闪败":
            slot["write_state"] = arb.WS_EMPTY
            slot["firmware_id"] = None
        elif r["kind"] == "切槽成":
            # 同板其余槽降空闲，目标升现运行，现运行格指向目标。
            for (b, sk), v in state["slots"].items():
                if b == r["board_id"]:
                    v["role"] = arb.ROLE_ACTIVE if sk == r["slot_key"] else arb.ROLE_IDLE
            state["boards"][r["board_id"]] = r["slot_key"]
        # 写闪拒 / 切槽拒 / 切槽请：不改变已提交状态（拒收笔无副作用）。

    return state


def _physical_projection(conn) -> dict:
    state = _blank_state()
    for s in conn.execute(
        "SELECT board_id, slot_key, role, write_state, firmware_id FROM slots"
    ).fetchall():
        state["slots"][(s["board_id"], s["slot_key"])] = {
            "role": s["role"],
            "write_state": s["write_state"],
            "firmware_id": s["firmware_id"],
        }
    for b in conn.execute("SELECT id, active_slot FROM boards").fetchall():
        state["boards"][b["id"]] = b["active_slot"]
    return state


def _normalize(state: dict) -> dict:
    return {
        "slots": {f"{b}:{sk}": dict(v) for (b, sk), v in sorted(state["slots"].items())},
        "boards": {str(b): a for b, a in sorted(state["boards"].items())},
    }


def cross_check(conn) -> dict:
    """重放投影 vs 实表投影对读 + 不变量 + 碰撞桶账实核对。"""
    replayed = _normalize(replay(conn))
    physical = _normalize(_physical_projection(conn))

    diffs: list[dict] = []
    all_slot_keys = set(replayed["slots"]) | set(physical["slots"])
    for k in sorted(all_slot_keys):
        if replayed["slots"].get(k) != physical["slots"].get(k):
            diffs.append({"格": f"闪槽:{k}",
                          "重放": replayed["slots"].get(k), "实表": physical["slots"].get(k)})
    all_boards = set(replayed["boards"]) | set(physical["boards"])
    for k in sorted(all_boards):
        if replayed["boards"].get(k) != physical["boards"].get(k):
            diffs.append({"格": f"现运行格:板{k}",
                          "重放": replayed["boards"].get(k), "实表": physical["boards"].get(k)})

    violations: list[dict] = []
    # 不变量1：现运行格写态灯必须恒为完好（禁止现运行空写态 / 完好非现运行之外的脏态）。
    for key, v in physical["slots"].items():
        board_id, slot_key = (int(key.split(":")[0]), key.split(":")[1])
        if physical["boards"].get(str(board_id)) == slot_key and v["write_state"] != arb.WS_GOOD:
            violations.append({"不变量": "现运行槽写态恒完好", "槽": key, "实写态": v["write_state"]})
    # 不变量2：每板恰好一个现运行，且与现运行格一致。
    for board_id_str, active in physical["boards"].items():
        actives = [k.split(":")[1] for k, v in physical["slots"].items()
                   if k.startswith(f"{board_id_str}:") and v["role"] == arb.ROLE_ACTIVE]
        if actives != [active]:
            violations.append({"不变量": "现运行角色与现运行格一致",
                               "板": board_id_str, "现运行角色槽": actives, "现运行格": active})

    # 碰撞桶账实核对（禁止双账）：
    # 桶内每条切槽单必须是「已拒收+碰撞原因」；桶条数 == 碰撞拒收切槽单数；
    # 不存在同时「已落成」又进桶的切槽单（写切碰撞桶不得计双成）。
    bucket = conn.execute("SELECT COUNT(*) AS c FROM write_cut_collisions").fetchone()["c"]
    rejected_cuts = conn.execute(
        "SELECT COUNT(*) AS c FROM cut_orders WHERE reason=?", (arb.R_COLLISION,)
    ).fetchone()["c"]
    if bucket != rejected_cuts:
        violations.append({"不变量": "碰撞桶与切槽单账实一致",
                           "碰撞桶条数": bucket, "碰撞拒收切槽单数": rejected_cuts})
    double_count = conn.execute(
        """
        SELECT COUNT(*) AS c FROM write_cut_collisions w
        JOIN cut_orders cu ON cu.id = w.cut_order_id
        WHERE cu.verdict != ?
        """,
        (arb.CUT_REJECTED,),
    ).fetchone()["c"]
    if double_count:
        violations.append({"不变量": "碰撞桶不得计双成", "异常条数": double_count})
    # 同一切槽单在桶内至多一条（UNIQUE 已强约束，再核一次账）。
    dup = conn.execute(
        "SELECT cut_order_id FROM write_cut_collisions GROUP BY cut_order_id HAVING COUNT(*)>1"
    ).fetchall()
    if dup:
        violations.append({"不变量": "每切槽单至多一条碰撞账", "重复": [dict(d) for d in dup]})

    return {
        "裁决口径": arb.POLICY,
        "一致": not diffs and not violations,
        "重放投影": replayed,
        "实表投影": physical,
        "差异": diffs,
        "不变量违例": violations,
    }
