"""测试夹具：每个用例使用独立临时库，导入 app 前固定 SLOTFLASH_DB。"""
from __future__ import annotations

import importlib
import os
import sys
import tempfile
from pathlib import Path

import pytest

# 让 `import app...` 可用（backend 根目录）。
BACKEND_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND_ROOT))


def _fresh_db_path() -> Path:
    tmp = Path(tempfile.mkdtemp(prefix="slotflash_test_"))
    return tmp / "test.db"


@pytest.fixture()
def ctx():
    """返回带全新种子库的模块句柄（每次重新加载，确保库隔离）。"""
    db_path = _fresh_db_path()
    os.environ["SLOTFLASH_DB"] = str(db_path)

    import app.config as config
    importlib.reload(config)
    import app.db as dbmod
    importlib.reload(dbmod)
    import app.services.common as common
    importlib.reload(common)
    import app.services.arbitration as arb
    importlib.reload(arb)
    import app.services.replay as replay
    importlib.reload(replay)
    import app.seed as seed
    importlib.reload(seed)

    conn = dbmod.connect()
    dbmod.init_schema(conn)
    seed.seed_if_empty()
    replay.ensure_baseline(conn)
    conn.commit()
    conn.close()

    import app.routers.orders
    import app.routers.boot
    import app.routers.writecut
    import app.routers.align
    for m in (app.routers.orders, app.routers.boot,
              app.routers.writecut, app.routers.align):
        importlib.reload(m)
    import app.main as main
    importlib.reload(main)

    from fastapi.testclient import TestClient
    client = TestClient(main.app)

    class Ctx:
        pass

    c = Ctx()
    c.client = client
    c.arb = arb
    c.replay = replay
    c.db = dbmod
    c.path = db_path
    return c
