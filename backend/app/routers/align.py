from __future__ import annotations
from fastapi import APIRouter
from app.services import arbitration as arb
from app.services import replay

router = APIRouter(tags=["校验屏"])


@router.get("/校验")
def align_snapshot():
    with arb.arb_tx() as conn:
        replay.ensure_baseline(conn)
        slots = conn.execute(
            """
            SELECT s.board_id, b.name AS board_name, s.slot_key, s.role, s.write_state,
                   s.boot_color, b.active_slot
            FROM slots s JOIN boards b ON b.id=s.board_id
            ORDER BY s.board_id, s.slot_key
            """
        ).fetchall()
        boots = conn.execute(
            "SELECT board_id, color, fail_streak, pending_slot FROM boot_chain"
        ).fetchall()
        orders = conn.execute(
            "SELECT id, board_id, target_slot, status FROM flash_orders ORDER BY id DESC LIMIT 20"
        ).fetchall()
        cuts = conn.execute(
            "SELECT id, board_id, target_slot, verdict, reason FROM cut_orders ORDER BY id DESC LIMIT 20"
        ).fetchall()
        policy = conn.execute("SELECT mode, hold_sec FROM rollback_policy WHERE id=1").fetchone()
        return {
            "裁决口径": arb.POLICY,
            "闪槽投影": [dict(r) for r in slots],
            "启动链投影": [dict(r) for r in boots],
            "写闪近单": [dict(r) for r in orders],
            "切槽近单": [dict(r) for r in cuts],
            "写切碰撞桶": arb.list_collisions(conn),
            "重放对读": replay.cross_check(conn),
            "回退拨": dict(policy) if policy else {},
        }
