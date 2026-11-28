"""写闪 × 切槽 争用域：碰撞桶与重放对读接口。"""
from __future__ import annotations
from fastapi import APIRouter
from app.db import db
from app.services import arbitration as arb
from app.services import replay

router = APIRouter(tags=["写切裁决"])


@router.get("/写切碰撞桶")
def collision_bucket():
    with db() as conn:
        rows = arb.list_collisions(conn)
        return {
            "裁决口径": arb.POLICY,
            "碰撞条数": len(rows),
            "桶": rows,
        }


@router.get("/写切裁决/对读")
def read_side_cross_check():
    """读侧最终写态与现运行可重放：重放投影对读实表 + 碰撞桶账实核对。"""
    with arb.arb_tx() as conn:
        replay.ensure_baseline(conn)
        return replay.cross_check(conn)


@router.get("/写切裁决/口径")
def policy_semantics():
    return {
        "先后口径": arb.POLICY,
        "赢家": arb.WINNER_FLASH,
        "规则": [
            "同板同槽区间重叠：切槽整笔终局拒收，目标槽不升现运行，碰撞桶仅计一次",
            "写闪先成且无重叠：切槽可正常落成，不进碰撞桶",
            "写闪失败：槽打回空、解绑固件、写态灯灭，重叠切槽不自动放行",
            "现运行槽写态恒完好，对现运行槽开写终局拒收",
            "所有裁决追加 arb_journal，读侧可重放重建并与实表对读",
        ],
    }
