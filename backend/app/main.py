from __future__ import annotations
from contextlib import asynccontextmanager
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from app.config import PROJECT_NAME
from app.db import connect, init_schema
from app.routers import align, boards, boot, firmwares, orders, policy, settings, slots, writecut
from app.seed import seed_if_empty
from app.services.arbitration import ArbError
from app.services.replay import ensure_baseline

seed_if_empty()


@asynccontextmanager
async def lifespan(_: FastAPI):
    # 启动时确保裁决账本存在基线（重放起点），重启安全、幂等。
    conn = connect()
    try:
        init_schema(conn)
        ensure_baseline(conn)
        conn.commit()
    finally:
        conn.close()
    yield


app = FastAPI(title=PROJECT_NAME, lifespan=lifespan)
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])
for mod in (firmwares, boards, slots, orders, boot, writecut, align, policy, settings):
    app.include_router(mod.router, prefix="/api")


@app.exception_handler(ArbError)
def arb_error_handler(_: Request, exc: ArbError):
    # 终局拒收回执（非忙线）：带原因码与裁决口径，调用方据回执另开新单，不重试原笔。
    return JSONResponse(status_code=exc.status_code, content=exc.receipt)


@app.get("/api/健康")
def health_check():
    return {"产品": PROJECT_NAME, "状态": "正常"}
