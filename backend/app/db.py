from __future__ import annotations
import sqlite3
from contextlib import contextmanager
from app.config import DB_PATH


def connect() -> sqlite3.Connection:
    # WAL + 显式忙等：裁决锁串行化临界区，连接级忙等兜底并发写者。
    conn = sqlite3.connect(DB_PATH, check_same_thread=False, timeout=15.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA busy_timeout = 15000")
    return conn


@contextmanager
def db():
    conn = connect()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


# 写闪吃切域新增表的增量 DDL。对已存在的库幂等（IF NOT EXISTS），
# 不触碰回退拨等其它题域的既有结构。
_MIGRATIONS = [
    """
    CREATE TABLE IF NOT EXISTS cut_orders (
      id INTEGER PRIMARY KEY,
      board_id INTEGER NOT NULL,
      target_slot TEXT NOT NULL,
      seq INTEGER NOT NULL,
      verdict TEXT NOT NULL,
      reason TEXT,
      collision_id INTEGER,
      created_at TEXT NOT NULL,
      FOREIGN KEY(board_id) REFERENCES boards(id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS write_cut_collisions (
      id INTEGER PRIMARY KEY,
      board_id INTEGER NOT NULL,
      slot_key TEXT NOT NULL,
      flash_order_id INTEGER NOT NULL,
      cut_order_id INTEGER NOT NULL UNIQUE,
      policy TEXT NOT NULL,
      winner TEXT NOT NULL,
      flash_begin_seq INTEGER NOT NULL,
      cut_seq INTEGER NOT NULL,
      note TEXT,
      created_at TEXT NOT NULL,
      FOREIGN KEY(board_id) REFERENCES boards(id),
      FOREIGN KEY(flash_order_id) REFERENCES flash_orders(id),
      FOREIGN KEY(cut_order_id) REFERENCES cut_orders(id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS arb_journal (
      seq INTEGER PRIMARY KEY AUTOINCREMENT,
      kind TEXT NOT NULL,
      board_id INTEGER NOT NULL,
      slot_key TEXT NOT NULL,
      ref_table TEXT,
      ref_id INTEGER,
      payload TEXT NOT NULL,
      at TEXT NOT NULL
    )
    """,
    "ALTER TABLE flash_orders ADD COLUMN begin_seq INTEGER",
    "ALTER TABLE flash_orders ADD COLUMN end_seq INTEGER",
]


def _column_names(conn: sqlite3.Connection, table: str) -> set[str]:
    return {r["name"] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}


def init_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS firmwares (
          id INTEGER PRIMARY KEY,
          name TEXT NOT NULL,
          version TEXT NOT NULL,
          digest TEXT NOT NULL,
          verify_state TEXT NOT NULL,
          size_kb INTEGER NOT NULL DEFAULT 0,
          ready_at TEXT
        );
        CREATE TABLE IF NOT EXISTS boards (
          id INTEGER PRIMARY KEY,
          name TEXT NOT NULL,
          active_slot TEXT NOT NULL,
          watchdog_sec INTEGER NOT NULL DEFAULT 30
        );
        CREATE TABLE IF NOT EXISTS slots (
          id INTEGER PRIMARY KEY,
          board_id INTEGER NOT NULL,
          slot_key TEXT NOT NULL,
          role TEXT NOT NULL,
          firmware_id INTEGER,
          write_state TEXT NOT NULL,
          boot_color TEXT NOT NULL DEFAULT '灰',
          FOREIGN KEY(board_id) REFERENCES boards(id),
          FOREIGN KEY(firmware_id) REFERENCES firmwares(id),
          UNIQUE(board_id, slot_key)
        );
        CREATE TABLE IF NOT EXISTS flash_orders (
          id INTEGER PRIMARY KEY,
          board_id INTEGER NOT NULL,
          target_slot TEXT NOT NULL,
          firmware_id INTEGER NOT NULL,
          status TEXT NOT NULL,
          note TEXT,
          created_at TEXT NOT NULL,
          FOREIGN KEY(board_id) REFERENCES boards(id),
          FOREIGN KEY(firmware_id) REFERENCES firmwares(id)
        );
        CREATE TABLE IF NOT EXISTS boot_chain (
          id INTEGER PRIMARY KEY,
          board_id INTEGER NOT NULL UNIQUE,
          pending_slot TEXT,
          color TEXT NOT NULL,
          fail_streak INTEGER NOT NULL DEFAULT 0,
          updated_at TEXT,
          FOREIGN KEY(board_id) REFERENCES boards(id)
        );
        CREATE TABLE IF NOT EXISTS rollback_policy (
          id INTEGER PRIMARY KEY CHECK (id = 1),
          mode TEXT NOT NULL,
          hold_sec INTEGER NOT NULL DEFAULT 20
        );
        CREATE TABLE IF NOT EXISTS events (
          id INTEGER PRIMARY KEY,
          kind TEXT NOT NULL,
          ref TEXT,
          detail TEXT NOT NULL,
          at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS settings (
          key TEXT PRIMARY KEY,
          value TEXT NOT NULL
        );
        """
    )
    # 增量迁移：新表幂等创建；新增列需先探测，旧库已存在该列时跳过。
    existing_cols = _column_names(conn, "flash_orders")
    for stmt in _MIGRATIONS:
        if stmt.startswith("ALTER TABLE flash_orders ADD COLUMN begin_seq"):
            if "begin_seq" in existing_cols:
                continue
        if stmt.startswith("ALTER TABLE flash_orders ADD COLUMN end_seq"):
            if "end_seq" in existing_cols:
                continue
        conn.execute(stmt)
    conn.commit()
