"""日程安排存储、定期展开引擎、稳定背景投影、远期召回与看板管理接口测试。"""

from __future__ import annotations

from datetime import datetime, timezone

import httpx
import pytest

from maigo.config import MaiGOConfig, SynthesizerConfig
from maigo.core.models import ScheduleExceptionRow, ScheduleItemRow
from maigo.core.schedule import (
    expand_schedule_range,
    expand_upcoming_for_context,
    render_schedule_brief_section,
)
from maigo.server import create_app
from maigo.storage import SCHEMA_VERSION, MaiGODatabase


def _ms(year: int, month: int, day: int, hour: int = 12, minute: int = 0) -> int:
    # UTC+8 本地时刻转 epoch 毫秒，供固定时钟测试使用
    dt = datetime(year, month, day, hour, minute, tzinfo=timezone.utc)
    return int((dt.timestamp() - 8 * 3600) * 1000)


def _make_item(**overrides: object) -> ScheduleItemRow:
    base = dict(
        id=1,
        title="示例直播",
        notes="",
        category="live",
        certainty="confirmed",
        status="planned",
        visibility="public",
        start_date="2026-05-01",
        time_mode="exact",
        slot_key="",
        start_time="20:00",
        end_time="22:00",
        recurrence="none",
        weekdays=[],
        month_day=None,
        until_date=None,
        pin_preview=False,
        created_at_ms=1000,
        updated_at_ms=1000,
    )
    base.update(overrides)
    return ScheduleItemRow(**base)  # type: ignore[arg-type]


def test_expand_weekly_monthly_clamp_and_exceptions() -> None:
    """验证每周选星期、每月 31 号小月夹值，以及单次取消与跨日改期例外。"""
    # 2026-02-01 是周日（isoweekday=7）；每周五(5)、周六(6)
    weekly = _make_item(
        id=10,
        title="固定杂谈夜",
        recurrence="weekly",
        weekdays=[5, 6],
        start_date="2026-02-01",
        until_date="2026-02-20",
    )
    # 每月 31 号在 2026-02（28天）应自动夹到 2026-02-28
    monthly = _make_item(
        id=11,
        title="月末复盘",
        category="task",
        time_mode="slot",
        slot_key="afternoon",
        start_time="",
        end_time="",
        recurrence="monthly",
        month_day=31,
        start_date="2026-01-31",
    )
    excs = [
        # 2026-02-06（周五）单次取消
        ScheduleExceptionRow(
            id=1,
            item_id=10,
            occurrence_date="2026-02-06",
            action="cancelled",
            override_date=None,
            override_title=None,
            override_notes=None,
            override_time_mode=None,
            override_slot_key=None,
            override_start_time=None,
            override_end_time=None,
            override_certainty=None,
            created_at_ms=1000,
            updated_at_ms=1000,
        ),
        # 2026-02-14（周六）改期到 2026-02-15（周日）并改标题与时间
        ScheduleExceptionRow(
            id=2,
            item_id=10,
            occurrence_date="2026-02-14",
            action="override",
            override_date="2026-02-15",
            override_title="特别杂谈加场",
            override_notes="临时延后一天",
            override_time_mode="exact",
            override_slot_key="",
            override_start_time="21:00",
            override_end_time="23:00",
            override_certainty="tentative",
            created_at_ms=1000,
            updated_at_ms=1000,
        ),
    ]

    occs = expand_schedule_range(
        [weekly, monthly],
        excs,
        start_date="2026-02-01",
        end_date="2026-02-28",
        include_cancelled=False,
    )
    weekly_dates = [(o.date_key, o.title, o.original_date) for o in occs if o.item_id == 10]
    assert weekly_dates == [
        ("2026-02-07", "固定杂谈夜", "2026-02-07"),
        ("2026-02-13", "固定杂谈夜", "2026-02-13"),
        ("2026-02-15", "特别杂谈加场", "2026-02-14"),
        ("2026-02-20", "固定杂谈夜", "2026-02-20"),
    ]
    moved = next(o for o in occs if o.date_key == "2026-02-15")
    assert moved.start_time == "21:00"
    assert moved.certainty == "tentative"
    assert moved.has_exception is True

    monthly_dates = [o.date_key for o in occs if o.item_id == 11]
    assert monthly_dates == ["2026-02-28"]


def test_expand_upcoming_and_empty_brief_rendering() -> None:
    """无排期时显式声明暂未排定；远期预告项即使周期重复也只预告下一次。"""
    empty_sec = render_schedule_brief_section([], window_start="2026-05-01", window_end="2026-05-07")
    assert "【近期日程与未来安排】" in empty_sec
    assert "5月1日至5月7日目前暂未排定具体日程或开播时间" in empty_sec
    assert "不自行定档" in empty_sec

    far_pinned = _make_item(
        id=20,
        title="月度企划大回",
        category="event",
        start_date="2026-05-20",
        recurrence="weekly",
        weekdays=[3],
        pin_preview=True,
    )
    start_k, end_k, upcoming = expand_upcoming_for_context(
        [far_pinned],
        [],
        current_day="2026-05-01",
        window_days=7,
        preview_horizon_days=60,
    )
    assert (start_k, end_k) == ("2026-05-01", "2026-05-07")
    assert len(upcoming) == 1
    assert upcoming[0].date_key == "2026-05-20"
    assert upcoming[0].is_pinned_preview is True
    rendered = render_schedule_brief_section(upcoming, window_start=start_k, window_end=end_k)
    assert "远期预告" in rendered
    assert "月度企划大回" in rendered


@pytest.mark.asyncio
async def test_schedule_api_context_visibility_and_recall(tmp_path) -> None:
    """端到端验证看板日程 CRUD、单次例外、上下文可见性隔离、前缀缓存稳定与 recall_life 检索远期排期。"""
    now_ref = [_ms(2026, 6, 1, 14, 0)]  # 2026-06-01 周一 14:00
    cfg = MaiGOConfig(
        db_path=str(tmp_path / "schedule.sqlite3"),
        auth_token="test-token",
        synthesizer=SynthesizerConfig(auto_background=False),
    )
    app = create_app(cfg, clock_ms=lambda: now_ref[0])
    headers = {"Authorization": "Bearer test-token"}

    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            # 1. 空排期时，稳定背景必须显式提示“暂未排定”
            r_empty = await client.get(
                "/api/v1/views/context",
                params={"branch_id": "maibot", "target_visibility": "public"},
                headers=headers,
            )
            assert r_empty.status_code == 200
            d_empty = r_empty.json()
            assert "6月1日至6月7日目前暂未排定具体日程或开播时间" in (d_empty["stable_brief"] or "")
            assert d_empty["upcoming_schedule"] == []
            assert d_empty["schedule_window_start"] == "2026-06-01"
            assert d_empty["schedule_window_end"] == "2026-06-07"

            # 2. 创建一条公开每周定期直播、一条私聊彩排、一条远期大活动（不开 pin_preview，靠 recall_life 查）
            r_pub = await client.post(
                "/api/v1/dashboard/schedule",
                json={
                    "title": "星海建造直播",
                    "notes": "继续修自动产线",
                    "category": "live",
                    "certainty": "confirmed",
                    "visibility": "public",
                    "start_date": "2026-06-01",
                    "time_mode": "exact",
                    "start_time": "20:00",
                    "end_time": "22:00",
                    "recurrence": "weekly",
                    "weekdays": [3, 6],  # 周三(6/3)、周六(6/6)
                },
                headers=headers,
            )
            assert r_pub.status_code == 200
            pub_id = r_pub.json()["item"]["id"]

            r_priv = await client.post(
                "/api/v1/dashboard/schedule",
                json={
                    "title": "内部流程压测",
                    "category": "task",
                    "visibility": "private",
                    "start_date": "2026-06-02",
                    "time_mode": "slot",
                    "slot_key": "afternoon",
                },
                headers=headers,
            )
            assert r_priv.status_code == 200

            r_far = await client.post(
                "/api/v1/dashboard/schedule",
                json={
                    "title": "盛夏联动音乐会",
                    "notes": "夏日特别歌回企划",
                    "category": "event",
                    "certainty": "tentative",
                    "visibility": "public",
                    "start_date": "2026-07-18",
                    "time_mode": "exact",
                    "start_time": "19:30",
                    "pin_preview": False,
                },
                headers=headers,
            )
            assert r_far.status_code == 200

            # 3. 公开视图应看到 6/3 和 6/6 的星海建造直播，看不到私聊内部流程压测，也不被未勾选预告的 7/18 占屏
            r_ctx_pub = await client.get(
                "/api/v1/views/context",
                params={"branch_id": "maibot", "target_visibility": "public"},
                headers=headers,
            )
            assert r_ctx_pub.status_code == 200
            ctx_pub = r_ctx_pub.json()
            assert "星海建造直播" in (ctx_pub["stable_brief"] or "")
            assert "内部流程压测" not in (ctx_pub["stable_brief"] or "")
            assert "盛夏联动音乐会" not in (ctx_pub["stable_brief"] or "")
            assert [o["date_key"] for o in ctx_pub["upcoming_schedule"]] == ["2026-06-03", "2026-06-06"]

            # 同日推进 2 小时，稳定背景与 etag 保持逐字节不变
            now_ref[0] = _ms(2026, 6, 1, 16, 0)
            r_ctx_hit = await client.get(
                "/api/v1/views/context",
                params={
                    "branch_id": "maibot",
                    "target_visibility": "public",
                    "if_brief_etag": ctx_pub["brief_etag"],
                },
                headers=headers,
            )
            assert r_ctx_hit.json()["stable_unchanged"] is True
            assert r_ctx_hit.json()["stable_brief"] is None

            # 私聊视图可见内部流程压测
            r_ctx_priv = await client.get(
                "/api/v1/views/context",
                params={"branch_id": "maibot", "target_visibility": "private"},
                headers=headers,
            )
            assert "内部流程压测" in (r_ctx_priv.json()["stable_brief"] or "")

            # 4. 为 6/3 设置单次取消例外：公开排期应只剩 6/6，且 etag 自动变化
            r_exc = await client.put(
                f"/api/v1/dashboard/schedule/{pub_id}/exceptions/2026-06-03",
                json={"action": "cancelled"},
                headers=headers,
            )
            assert r_exc.status_code == 200

            r_ctx_after = await client.get(
                "/api/v1/views/context",
                params={"branch_id": "maibot", "target_visibility": "public"},
                headers=headers,
            )
            assert r_ctx_after.json()["brief_etag"] != ctx_pub["brief_etag"]
            assert [o["date_key"] for o in r_ctx_after.json()["upcoming_schedule"]] == ["2026-06-06"]

            # 5. recall_life 可搜到 7 月远期活动，且同样遵守可见性隔离
            r_recall = await client.get(
                "/api/v1/views/recall",
                params={"query": "盛夏联动音乐会", "days": 0, "target_visibility": "public"},
                headers=headers,
            )
            assert r_recall.status_code == 200
            assert "盛夏联动音乐会" in r_recall.json()["text"]
            assert "7月18日" in r_recall.json()["text"]

            r_recall_priv = await client.get(
                "/api/v1/views/recall",
                params={"query": "内部流程压测", "days": 0, "target_visibility": "public"},
                headers=headers,
            )
            assert "没有找到" in r_recall_priv.json()["text"]
            assert "日程规划" not in r_recall_priv.json()["text"]

            # 6. 时间线页查未来日期（2026-06-06）应正常返回当日展开的日程安排
            r_tl = await client.get(
                "/api/v1/dashboard/timeline",
                params={"day_key": "2026-06-06", "events_for_day": "true"},
                headers=headers,
            )
            assert r_tl.status_code == 200
            tl = r_tl.json()
            assert tl["day_key"] == "2026-06-06"
            assert any(o["title"] == "星海建造直播" for o in tl["schedule_occurrences"])

            # 7. 月历区间查询 & 删除例外恢复
            r_del_exc = await client.delete(
                f"/api/v1/dashboard/schedule/{pub_id}/exceptions/2026-06-03",
                headers=headers,
            )
            assert r_del_exc.status_code == 200
            r_cal = await client.get(
                "/api/v1/dashboard/schedule",
                params={"start_date": "2026-06-01", "end_date": "2026-06-14"},
                headers=headers,
            )
            assert r_cal.status_code == 200
            pub_occs = [o["date_key"] for o in r_cal.json()["occurrences"] if o["item_id"] == pub_id]
            assert pub_occs == ["2026-06-03", "2026-06-06", "2026-06-10", "2026-06-13"]


def test_upgrade_from_v7_adds_schedule_tables(tmp_path) -> None:
    """验证从 Schema v7 升级到 v8 时无损创建 schedule_items 与 schedule_exceptions。"""
    db_path = tmp_path / "upgrade_v7.sqlite3"
    db = MaiGODatabase(db_path)
    conn = db.open_sync()
    conn.execute("DROP TABLE schedule_exceptions")
    conn.execute("DROP TABLE schedule_items")
    conn.execute("DELETE FROM schema_migrations WHERE version = 8")
    conn.commit()
    db.close_sync()

    reopened = MaiGODatabase(db_path)
    conn2 = reopened.open_sync()
    ver = conn2.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0]
    assert ver == SCHEMA_VERSION == 10
    names = {row[0] for row in conn2.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
    assert {"schedule_items", "schedule_exceptions"}.issubset(names)
    reopened.close_sync()
