from __future__ import annotations
from fastapi import APIRouter
from pydantic import BaseModel, Field
from app.db import db
from app.services import arbitration as arb

router = APIRouter(tags=["写闪单"])


class FlashBody(BaseModel):
    board_id: int
    target_slot: str = Field(pattern="^[AB]$")
    firmware_id: int


class FlashCloseBody(BaseModel):
    # 成功=写闪落成（灯转完好）；失败=半截脏双态回滚（槽打回空）。
    outcome: str = Field(default="成功", pattern="^(成功|失败)$")


@router.get("/写闪单")
def list_orders():
    with db() as conn:
        rows = conn.execute(
            """
            SELECT o.id, o.board_id, b.name AS board_name, o.target_slot, o.firmware_id,
                   f.version AS firmware_version, o.status, o.note, o.created_at,
                   o.begin_seq, o.end_seq
            FROM flash_orders o
            JOIN boards b ON b.id = o.board_id
            JOIN firmwares f ON f.id = o.firmware_id
            ORDER BY o.id DESC
            """
        ).fetchall()
        return [dict(r) for r in rows]


@router.post("/写闪单")
def create_order(body: FlashBody):
    with arb.arb_tx() as conn:
        # 开写即进入裁决域；在途碰撞/现运行禁写均为终局拒收（由 ArbError 处理器回结构化回执）。
        return arb.open_flash(conn, body.board_id, body.target_slot, body.firmware_id)


@router.post("/写闪单/{oid}/收口")
def close_order(oid: int, body: FlashCloseBody | None = None):
    outcome = body.outcome if body else "成功"
    with arb.arb_tx() as conn:
        return arb.close_flash(conn, oid, outcome)
