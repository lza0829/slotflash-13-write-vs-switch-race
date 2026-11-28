from __future__ import annotations
from fastapi import APIRouter
from pydantic import BaseModel, Field
from app.db import db
from app.services import arbitration as arb

router = APIRouter(tags=["启动链"])


class BootBody(BaseModel):
    board_id: int
    target_slot: str = Field(pattern="^[AB]$")


class BootColorBody(BaseModel):
    color: str
    fail_streak: int = 0


@router.get("/启动链")
def list_boot():
    with db() as conn:
        rows = conn.execute(
            """
            SELECT c.board_id, b.name AS board_name, b.active_slot, c.pending_slot,
                   c.color, c.fail_streak, c.updated_at
            FROM boot_chain c
            JOIN boards b ON b.id = b.board_id
            ORDER BY c.board_id
            """
        ).fetchall()
        return [dict(r) for r in rows]


@router.post("/启动链/切槽")
def switch_slot(body: BootBody):
    with arb.arb_tx() as conn:
        # 切槽落笔即同笔裁决：碰撞/未写满均为终局拒收（ArbError 回结构化回执，禁止只弹忙线）。
        receipt = arb.cut_slot(conn, body.board_id, body.target_slot)
        return {
            "board_id": body.board_id,
            "active_slot": receipt["槽位快照"]["板现运行格"],
            "color": "绿",
            "切槽回执": receipt,
        }


@router.get("/启动链/切槽单")
def list_cut_orders():
    with db() as conn:
        rows = conn.execute(
            """
            SELECT cu.*, b.name AS board_name
            FROM cut_orders cu JOIN boards b ON b.id = cu.board_id
            ORDER BY cu.id DESC
            """
        ).fetchall()
        return [dict(r) for r in rows]


@router.post("/启动链/{board_id}/探针色")
def set_boot_color(board_id: int, body: BootColorBody):
    with db() as conn:
        row = conn.execute("SELECT * FROM boot_chain WHERE board_id=?", (board_id,)).fetchone()
        if not row:
            from fastapi import HTTPException
            raise HTTPException(404, "启动链不存在")
        from app.services.common import now_iso
        ts = now_iso()
        conn.execute(
            "UPDATE boot_chain SET color=?, fail_streak=?, updated_at=? WHERE board_id=?",
            (body.color, body.fail_streak, ts, board_id),
        )
        return dict(conn.execute("SELECT * FROM boot_chain WHERE board_id=?", (board_id,)).fetchone())
