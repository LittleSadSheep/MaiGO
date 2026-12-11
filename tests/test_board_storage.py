"""留言板的表结构升级与附图文件存储测试（已读与贴留言接口另有测试）。"""

from __future__ import annotations

from maigo.storage.db import MaiGODatabase
from maigo.storage.media import DurableMediaStore, TempMediaStore
from maigo.storage.schema import SCHEMA_VERSION

PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"0" * 32


class MutableClock:
    """可手拨的毫秒时钟。"""

    def __init__(self, initial_ms: int) -> None:
        self.now_ms = initial_ms

    def __call__(self) -> int:
        return self.now_ms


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
    assert ver == SCHEMA_VERSION == 10
    names = {row[0] for row in conn2.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
    assert {"board_messages", "board_targets", "board_materials"} <= names
    reopened.close_sync()


async def test_durable_store_keeps_files_and_adoption_moves_them(tmp_path) -> None:
    # 图片编号里的时间戳要求是 10 到 16 位，所以时钟从一个真实的毫秒时间戳起步
    clock = MutableClock(1_795_488_000_000)
    temp = TempMediaStore(tmp_path / "media", ttl_hours=24, clock_ms=clock)
    durable = DurableMediaStore(tmp_path / "board_media", clock_ms=clock)
    # 体积上限是同一套校验，长期存储不放宽容许的图片大小
    assert durable.max_bytes == temp.max_bytes

    # 收作附图：文件从临时目录挪到长期目录
    saved = temp.save_bytes(PNG_BYTES)
    adopted = durable.adopt_from(temp, saved.media_id)
    assert adopted is not None
    assert adopted.media_id == saved.media_id and adopted.size_bytes == len(PNG_BYTES)
    assert not (temp.dir / saved.media_id).exists()
    assert (durable.dir / saved.media_id).is_file()

    # 过期只是临时存储的事：过了四百天，长期存储的图还在，清理也不删
    clock.now_ms += 400 * 24 * 3600 * 1000
    assert durable.prune_expired() == 0
    assert durable.read_bytes(saved.media_id) == (PNG_BYTES, "image/png")

    # 临时目录里已经没有的、编号格式不对的，都不收
    assert durable.adopt_from(temp, saved.media_id) is None
    assert durable.adopt_from(temp, "not-a-media-id") is None

    # 过期的临时图片不收
    stale = temp.save_bytes(PNG_BYTES)
    clock.now_ms += 2 * 24 * 3600 * 1000
    assert durable.adopt_from(temp, stale.media_id) is None

    # 退还：刚收的图回到临时目录，长期目录里不再留它
    recent = temp.save_bytes(PNG_BYTES)
    assert durable.adopt_from(temp, recent.media_id) is not None
    durable.give_back(temp, recent.media_id)
    assert (temp.dir / recent.media_id).is_file()
    assert not (durable.dir / recent.media_id).exists()
