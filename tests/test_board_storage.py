"""留言板的表结构升级测试。"""

from __future__ import annotations

from maigo.storage.db import MaiGODatabase
from maigo.storage.schema import SCHEMA_VERSION


async def test_upgrade_from_v6_adds_board_tables(tmp_path) -> None:
    db_path = tmp_path / "upgrade.db"
    db = MaiGODatabase(db_path)
    conn = db.open_sync()
    # 模拟一个停在版本 6 的旧库：去掉留言板的三张表与版本 7 迁移记录
    for table in ("board_materials", "board_targets", "board_messages"):
        conn.execute(f"DROP TABLE {table}")
    conn.execute("DELETE FROM schema_migrations WHERE version = 7")
    conn.commit()
    db.close_sync()

    reopened = MaiGODatabase(db_path)
    conn2 = reopened.open_sync()
    ver = conn2.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0]
    assert ver == SCHEMA_VERSION == 7
    names = {row[0] for row in conn2.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
    assert {"board_messages", "board_targets", "board_materials"} <= names
    reopened.close_sync()
