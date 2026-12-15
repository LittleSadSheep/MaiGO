"""往来记录集成测试：表与迁移、仓储、记录器、中间件与查询接口、实时通知。"""

from __future__ import annotations

import asyncio
import json
import sqlite3
import threading
import time
from typing import Any, Dict, List, Sequence

import httpx
import pytest

from maigo.config import MaiGOConfig, MediaConfig, SynthesizerConfig
from maigo.container import MaiGOContext, build_context
from maigo.core.interactions import (
    EVENT_INTERACTION_LOGGED,
    InteractionEntry,
    InteractionLog,
)
from maigo.runtime import ClockMs
from maigo.server import create_app
from maigo.server.interactions_middleware import decide_recording, match_api_kind, operator_summary
from maigo.server.mcp import _dispatch_tool
from maigo.storage.db import MaiGODatabase
from maigo.storage.schema import SCHEMA_VERSION
from maigo.storage.repos import InteractionRepo

# 全部测试用的虚构端标识与内容（不指向任何真实账号或路径）
BRANCH_DEMO = "maibot"


class MutableClock:
    """可手拨的毫秒时钟。"""

    def __init__(self, initial_ms: int) -> None:
        self.now_ms = initial_ms

    def __call__(self) -> int:
        return self.now_ms


class FakeMonotonic:
    """可手拨的单调秒表（供节流测试，不写真实等待）。"""

    def __init__(self, initial: float = 100.0) -> None:
        self.value = initial

    def __call__(self) -> float:
        return self.value


def make_config(tmp_path, *, auth_token: str = "") -> MaiGOConfig:
    return MaiGOConfig(
        db_path=str(tmp_path / "interactions.sqlite3"),
        auth_token=auth_token,
        synthesizer=SynthesizerConfig(auto_background=False),
        # 临时图片也放进临时目录，测试不往仓库根的 data/media 里留文件
        media=MediaConfig(dir=str(tmp_path / "media")),
    )


async def flush_and_list(ctx: MaiGOContext, **filters: Any) -> List[InteractionEntry]:
    """把记录器队列写完再按条件取全部往来记录（测试断言专用）。"""
    assert await ctx.interactions.flush() >= 0
    return await ctx.interactions.list_entries(since_ms=0, until_ms=9_999_999_999_999, limit=1000, **filters)


class EntryWatcher:
    """测试断言助手：只取自上次以来新落库的往来记录，避免旧记录干扰断言。"""

    def __init__(self, ctx: MaiGOContext) -> None:
        self._ctx = ctx
        self._last_id = 0

    async def new_entries(self, **filters: Any) -> List[InteractionEntry]:
        entries = await flush_and_list(self._ctx, **filters)
        fresh = [e for e in entries if (e.id or 0) > self._last_id]
        if entries:
            self._last_id = max(int(e.id or 0) for e in entries)
        return fresh


async def test_new_db_creates_interaction_table(tmp_path) -> None:
    db = MaiGODatabase(tmp_path / "fresh.db")
    conn = db.open_sync()
    ver = conn.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0]
    assert ver == SCHEMA_VERSION == 10
    names = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
    assert "interaction_log" in names
    db.close_sync()


async def test_upgrade_from_v5_adds_interaction_table(tmp_path) -> None:
    db_path = tmp_path / "upgrade.db"
    db = MaiGODatabase(db_path)
    conn = db.open_sync()
    # 模拟一个停在版本 5 的旧库：去掉往来记录表与版本 6 迁移记录
    conn.execute("DROP TABLE interaction_log")
    conn.execute("DELETE FROM schema_migrations WHERE version = 6")
    conn.commit()
    db.close_sync()

    reopened = MaiGODatabase(db_path)
    conn2 = reopened.open_sync()
    ver = conn2.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0]
    assert ver == SCHEMA_VERSION == 10
    names = {row[0] for row in conn2.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
    assert "interaction_log" in names
    reopened.close_sync()


async def test_repo_list_pagination_filters_and_summary(tmp_path) -> None:
    ctx = build_context(make_config(tmp_path))
    await ctx.db.initialize()
    repo = InteractionRepo()

    def _seed(conn) -> None:
        repo.insert_batch(
            conn,
            [
                InteractionEntry(occurred_ms=1000, kind="pull", status="ok", branch_id=BRANCH_DEMO, scope="public"),
                InteractionEntry(occurred_ms=2000, kind="pull", status="rejected", branch_id=BRANCH_DEMO, status_code=422),
                InteractionEntry(occurred_ms=3000, kind="events", status="ok", branch_id="bilibili_ops"),
                InteractionEntry(occurred_ms=4000, kind="synthesis", status="ok", branch_id="", summary="自动 · 处理 3 条"),
            ],
        )

    await ctx.db.run(_seed)
    entries = await ctx.interactions.list_entries(since_ms=0, until_ms=99999)
    assert [e.occurred_ms for e in entries] == [4000, 3000, 2000, 1000]

    # 翻页：只取编号比首条小的
    paged = await ctx.interactions.list_entries(since_ms=0, until_ms=99999, limit=2, before_id=entries[0].id)
    assert [e.occurred_ms for e in paged] == [3000, 2000]

    assert [e.occurred_ms for e in await ctx.interactions.list_entries(since_ms=0, until_ms=99999, kinds=["events"])] == [3000]
    assert [e.occurred_ms for e in await ctx.interactions.list_entries(since_ms=0, until_ms=99999, statuses=["rejected"])] == [2000]
    assert [e.occurred_ms for e in await ctx.interactions.list_entries(since_ms=0, until_ms=99999, branch_id="bilibili_ops")] == [3000]
    assert await ctx.interactions.count_entries(since_ms=0, until_ms=99999, kinds=["pull"]) == 2

    summary = await ctx.interactions.summarize(since_ms=0, until_ms=99999)
    assert summary.total == 4
    assert summary.by_kind == {"pull": 2, "events": 1, "synthesis": 1}
    assert summary.by_status == {"ok": 3, "rejected": 1}
    # 按往来数量从多到少排序，空端标识不进各端概况
    assert [b.branch_id for b in summary.branches] == [BRANCH_DEMO, "bilibili_ops"]
    assert summary.branches[0].total == 2
    assert summary.branches[0].problems == 1
    assert summary.branches[0].last_occurred_ms == 2000
    assert summary.branches[0].by_kind == {"pull": 2}
    assert summary.maigo_count == 1
    assert summary.maigo_last_occurred_ms == 4000

    await ctx.db.close()


async def test_logger_flush_and_throttled_notify(tmp_path) -> None:
    ctx = build_context(make_config(tmp_path))
    await ctx.db.initialize()
    mono = FakeMonotonic()
    notified: List[Dict[str, Any]] = []
    notify_event = asyncio.Event()

    def _notifier(event_type: str, data: Dict[str, Any]) -> None:
        notified.append({"event": event_type, **data})
        notify_event.set()

    log = InteractionLog(ctx.db, notifier=_notifier, monotonic=mono)
    log.start()
    try:
        log.record(InteractionEntry(occurred_ms=1, kind="events", status="ok", summary="1 条 · 入库 1"))
        await asyncio.wait_for(notify_event.wait(), timeout=2)
        assert notified == [{"event": EVENT_INTERACTION_LOGGED, "count": 1}]

        # 两秒窗口内的再次落库先欠着，不立刻发通知
        notify_event.clear()
        mono.value += 1.0
        log.record(InteractionEntry(occurred_ms=2, kind="events", status="ok", summary="1 条 · 入库 1"))
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(notify_event.wait(), timeout=0.2)
        assert len(notified) == 1

        # 窗口过去后补发一次，把欠的与新写的合并，不漏掉最后一批
        mono.value += 1.5
        log.record(InteractionEntry(occurred_ms=3, kind="events", status="ok", summary="1 条 · 入库 1"))
        await asyncio.wait_for(notify_event.wait(), timeout=2)
        assert notified[-1]["count"] == 2
        assert len(notified) == 2
    finally:
        await log.stop()

    entries = await ctx.interactions.list_entries(since_ms=0, until_ms=99999)
    assert len(entries) == 3
    await ctx.db.close()


async def test_stop_waits_for_the_batch_being_written(tmp_path) -> None:
    """停机时正有一批在写：要等它写完并提交，不能硬取消协程把这一批弄丢。"""
    started = threading.Event()
    release = threading.Event()

    class SlowRepo(InteractionRepo):
        """写得慢的仓储：进来先报个到，等测试放行才真的写，把“正写着”这个时刻固定住。"""

        def insert_batch(self, conn: sqlite3.Connection, entries: Sequence[InteractionEntry]) -> int:
            started.set()
            assert release.wait(timeout=5)
            return super().insert_batch(conn, entries)

    ctx = build_context(make_config(tmp_path))
    await ctx.db.initialize()
    log = InteractionLog(ctx.db, notifier=None, repo=SlowRepo())
    log.record(InteractionEntry(occurred_ms=1, kind="events", status="ok", summary="正写着的一批"))
    log.start()
    # 等到工作线程真的进了写入函数再喊停：此刻这一批正在写
    while not started.is_set():
        await asyncio.sleep(0)
    stopping = asyncio.create_task(log.stop())
    await asyncio.sleep(0)
    release.set()
    await asyncio.wait_for(stopping, timeout=5)
    await ctx.db.close()

    # 关库后重新打开还读得到，说明这一批已经提交，不是停在没提交的事务里
    reopened = MaiGODatabase(make_config(tmp_path).db_path)
    conn = reopened.open_sync()
    rows = InteractionRepo(clock_ms=lambda: 0).list_entries(conn, since_ms=0, until_ms=99999)
    assert [row.summary for row in rows] == ["正写着的一批"]
    reopened.close_sync()


async def test_logger_write_failure_does_not_break_service(tmp_path) -> None:
    ctx = build_context(make_config(tmp_path))
    await ctx.db.initialize()

    class BrokenRepo(InteractionRepo):
        def insert_batch(self, conn, entries) -> int:  # type: ignore[override]
            raise RuntimeError("模拟写库失败")

    log = InteractionLog(ctx.db, repo=BrokenRepo())
    log.record(InteractionEntry(occurred_ms=1, kind="events", status="ok"))
    assert await log.flush() == 0  # 写库失败丢掉这一批但不抛出
    # 换回正常仓储后服务照常工作
    log._repo = InteractionRepo()  # noqa: SLF001 - 测试注入正常仓储
    log.record(InteractionEntry(occurred_ms=2, kind="events", status="ok"))
    assert await log.flush() == 1
    await ctx.db.close()


def test_decide_recording_rules() -> None:
    assert decide_recording("GET", "/api/v1/stream/notifications") is None
    assert decide_recording("GET", "/health") is None
    assert decide_recording("GET", "/api/v1/dashboard/interactions") is None
    assert decide_recording("GET", "/assets/app.js") is None
    assert decide_recording("GET", "/some-page") is None
    assert decide_recording("POST", "/api/v1/dashboard/topics").kind == "operator"
    assert decide_recording("GET", "/api/v1/dashboard/backup") is None
    assert decide_recording("POST", "/mcp").mode == "mcp"
    assert match_api_kind("POST", "/api/v1/events") == "events"
    assert match_api_kind("GET", "/api/v1/views/context") == "pull"
    assert match_api_kind("POST", "/api/v1/sessions/abc/heartbeat") == "heartbeat"
    assert match_api_kind("PATCH", "/api/v1/sessions/abc/signals/3") == "signal"
    assert match_api_kind("GET", "/api/v1/unknown/path") == "other"
    assert operator_summary("POST", "/api/v1/dashboard/arcs") == "新建持续主线"
    assert operator_summary("DELETE", "/api/v1/dashboard/arcs/12") == "删除持续主线"
    assert operator_summary("POST", "/api/v1/dashboard/whatever") == "看板操作"


async def _make_client(tmp_path, *, auth_token: str = "") -> tuple[Any, MaiGOContext, httpx.AsyncClient]:
    app = create_app(make_config(tmp_path, auth_token=auth_token))
    ctx: MaiGOContext = app.state.maigo_ctx
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver")
    return app, ctx, client


async def test_middleware_endpoint_success_and_dashboard_rules(tmp_path) -> None:
    app, ctx, client = await _make_client(tmp_path)
    async with app.router.lifespan_context(app):
        watcher = EntryWatcher(ctx)
        resp = await client.post(
            "/api/v1/events",
            json={
                "idempotency_key": "demo-ev-1",
                "branch_id": BRANCH_DEMO,
                "occurred_at_ms": 1000,
                "kind": "browsed",
                "actor_role": "self",
                "visibility": "public",
                "summary": "示例见闻",
            },
        )
        assert resp.status_code == 200
        entries = await watcher.new_entries()
        assert len(entries) == 1
        entry = entries[0]
        assert entry.kind == "events"
        assert entry.branch_id == BRANCH_DEMO
        assert entry.status == "ok"
        assert entry.status_code == 200
        assert "入库 1" in entry.summary
        assert entry.detail == ""

        # 看板的 GET 不记
        assert (await client.get("/api/v1/dashboard/branches")).status_code == 200
        assert await watcher.new_entries() == []

        # 看板的 POST 记成运营操作，动作名按路径给
        resp = await client.post(
            "/api/v1/dashboard/topics",
            json={"title": "示例话题", "summary": "示例话题摘要", "source_branch": "operator"},
        )
        assert resp.status_code == 200
        entries = await watcher.new_entries()
        assert len(entries) == 1
        assert entries[0].kind == "operator"
        assert entries[0].branch_id == "operator"
        assert entries[0].summary == "录入待聊话题"

        # 看板的往来查询接口本身不产生往来记录
        resp = await client.get("/api/v1/dashboard/interactions")
        assert resp.status_code == 200
        assert await watcher.new_entries() == []
    await ctx.db.close()


async def test_middleware_rejections_and_fallbacks(tmp_path) -> None:
    app, ctx, client = await _make_client(tmp_path)
    async with app.router.lifespan_context(app):
        watcher = EntryWatcher(ctx)
        # 请求体校验不过：记字段位置与原因，不含提交的原文
        resp = await client.post(
            "/api/v1/events",
            content=json.dumps({"summary": "不该出现的原文内容"}).encode(),
            headers={"content-type": "application/json"},
        )
        assert resp.status_code == 422
        entries = await watcher.new_entries()
        assert entries[0].kind == "events"
        assert entries[0].status == "rejected"
        assert entries[0].status_code == 422
        assert "idempotency_key" in entries[0].detail
        assert "Field required" in entries[0].detail
        assert "不该出现的原文内容" not in entries[0].detail

        # 没对上的接口路径
        resp = await client.get("/api/v1/definitely-not-here", headers={"authorization": "Bearer x"})
        assert resp.status_code == 404
        entries = await watcher.new_entries()
        assert entries[-1].kind == "other"
        assert entries[-1].summary == "没有这个接口"

        # 不被允许的方法：响应和框架默认的一样，原有响应头不丢
        resp = await client.delete("/api/v1/events")
        assert resp.status_code == 405
        assert "allow" in resp.headers
        entries = await watcher.new_entries()
        assert entries[-1].kind == "other"
        assert entries[-1].summary == "这个接口不支持 DELETE 请求"

        # 一批事件来自同一个端、其中一条缺了必填字段：端标识从请求体里认出来，
        # 原因写到出错的下标，响应正文还是框架默认的列表
        resp = await client.post(
            "/api/v1/events",
            json={
                "events": [
                    {
                        "idempotency_key": "demo-batch-1",
                        "branch_id": BRANCH_DEMO,
                        "occurred_at_ms": 1000,
                        "kind": "browsed",
                        "actor_role": "self",
                        "summary": "第一条的原文",
                    },
                    {
                        "idempotency_key": "demo-batch-2",
                        "branch_id": BRANCH_DEMO,
                        "occurred_at_ms": 1001,
                        "actor_role": "self",
                        "summary": "第二条的原文",
                    },
                ]
            },
        )
        assert resp.status_code == 422
        assert isinstance(resp.json()["detail"], list)
        entries = await watcher.new_entries()
        assert entries[-1].branch_id == BRANCH_DEMO
        assert "events[1].kind" in entries[-1].detail
        assert "第二条的原文" not in entries[-1].detail

        # 路由抛出的 HTTPException 的原因被记下（且端标识从请求体兜底取到）
        resp = await client.post(
            "/api/v1/topics/999999/consume",
            json={"branch_id": BRANCH_DEMO},
        )
        assert resp.status_code == 404
        entries = await watcher.new_entries()
        assert entries[-1].kind == "topic"
        assert entries[-1].branch_id == BRANCH_DEMO
        assert "待聊话题不存在" in entries[-1].detail

        # SSE 流不记：httpx 的 ASGI 传输不支持流式响应，这里只验证路径级跳过决定
        # （SSE 首帧的真实送达由 test_real_uvicorn_sse_stream 覆盖，跳过规则见 test_decide_recording_rules）
        assert decide_recording("GET", "/api/v1/stream/notifications") is None
        # SSE 流之外没有新增任何往来记录
        assert await watcher.new_entries() == []
    await ctx.db.close()


async def test_middleware_records_unhandled_exception(tmp_path, monkeypatch) -> None:
    """路由处理途中炸了没接住：异常照常往上抛，往来记成失败，原因只写异常的类名。"""
    app, ctx, client = await _make_client(tmp_path)
    async with app.router.lifespan_context(app):
        watcher = EntryWatcher(ctx)

        async def broken_recall(**_kwargs: Any) -> str:
            raise RuntimeError("检索时出的错")

        monkeypatch.setattr(ctx.projector, "recall_life", broken_recall)
        with pytest.raises(RuntimeError):
            await client.get(f"/api/v1/views/recall?query=灯塔&branch_id={BRANCH_DEMO}")
        entries = await watcher.new_entries()
        assert entries[-1].kind == "recall"
        assert entries[-1].branch_id == BRANCH_DEMO
        assert entries[-1].status == "failed"
        assert entries[-1].status_code is None
        assert entries[-1].detail == "RuntimeError"
    await ctx.db.close()


async def test_raw_content_never_reaches_the_log(tmp_path) -> None:
    """上报原文、检索词、账号与口令都不进往来记录的任何字段，成功的和被拒的请求都一样。"""
    marker = "raw-content-marker-9f3c"
    app, ctx, client = await _make_client(tmp_path, auth_token=f"secret-{marker}")
    async with app.router.lifespan_context(app):
        auth = {"authorization": f"Bearer secret-{marker}"}
        # 成功的请求：原文、检索词、账号各自只出现在请求里
        await client.post(
            "/api/v1/events",
            json={
                "idempotency_key": "demo-raw-1",
                "branch_id": BRANCH_DEMO,
                "occurred_at_ms": 1000,
                "kind": "speech",
                "actor_role": "self",
                "visibility": "group",
                "summary": f"说了一句带记号的话 {marker}",
                "verbatim": f"{marker} 这是原话",
            },
            headers=auth,
        )
        await client.get(
            "/api/v1/views/recall",
            params={"query": marker, "days": 3, "branch_id": BRANCH_DEMO},
            headers=auth,
        )
        await client.get(f"/api/v1/views/context?branch_id={BRANCH_DEMO}", headers=auth)
        await _dispatch_tool(ctx, name="maigo_recall_life", args={"query": marker, "days": 3, "branch_id": BRANCH_DEMO})
        await _dispatch_tool(ctx, name="maigo_lookup_person", args={"platform": "qq", "external_id": marker})
        await _dispatch_tool(
            ctx,
            name="maigo_get_context",
            args={"branch_id": "bilibili_ops", "active_actors": f"bilibili:{marker}"},
        )
        await _dispatch_tool(
            ctx,
            name="maigo_report_sighting",
            args={
                "branch_id": "bilibili_ops",
                "idempotency_key": f"sight-{marker}",
                "title": f"标题 {marker}",
                "summary": f"见闻正文 {marker}",
                "source_url": f"https://example.com/{marker}",
                "source_author": f"作者 {marker}",
            },
        )
        await _dispatch_tool(
            ctx,
            name="maigo_report_speech",
            args={
                "branch_id": "bilibili_ops",
                "idempotency_key": f"speech-{marker}",
                "summary": f"发言概括 {marker}",
                "verbatim": f"发言原话 {marker}",
            },
        )
        await _dispatch_tool(
            ctx,
            name="maigo_post_board",
            args={
                "branch_id": "bilibili_ops",
                "idempotency_key": f"board-{marker}",
                "to": ["amaidesu"],
                "summary": f"留言内容 {marker}",
                "links": [{"url": f"https://example.com/link/{marker}", "title": f"链接 {marker}"}],
            },
        )
        await client.post(
            "/api/v1/dashboard/quick-note",
            json={
                "kind": "note",
                "content": f"随手记的一笔 {marker}",
                "visibility": "public",
                "branch_id": "operator",
                "synthesize_now": False,
            },
            headers=auth,
        )
        # 被拒的请求：令牌不对、请求体缺了必填的字段
        await client.get(
            "/api/v1/views/recall",
            params={"query": marker, "branch_id": BRANCH_DEMO},
            headers={"authorization": f"Bearer wrong-{marker}"},
        )
        await client.post(
            "/api/v1/events",
            json={
                "idempotency_key": "demo-raw-2",
                "branch_id": BRANCH_DEMO,
                "kind": "speech",
                "actor_role": "self",
                "summary": f"{marker} 缺了必填的字段",
            },
            headers=auth,
        )
        entries = await flush_and_list(ctx)
        # 先确认每种往来都记到了、被拒的也记到了，下面的“不含记号”才不是因为没记录
        kinds = {entry.kind for entry in entries}
        assert {"events", "recall", "pull", "mcp", "operator"} <= kinds
        assert {entry.status for entry in entries} == {"ok", "rejected"}
        for entry in entries:
            fields = " ".join(str(value) for value in vars(entry).values())
            assert marker not in fields.lower(), fields
    await ctx.db.close()


async def test_auth_rejected_request_fallback(tmp_path) -> None:
    """令牌不对的端请求没进路由：种类按路径给，端标识从查询参数兜底。"""
    app, ctx, client = await _make_client(tmp_path, auth_token="secret-token")
    async with app.router.lifespan_context(app):
        watcher = EntryWatcher(ctx)
        resp = await client.get(
            f"/api/v1/views/context?branch_id={BRANCH_DEMO}", headers={"authorization": "Bearer wrong"}
        )
        assert resp.status_code == 401
        entries = await watcher.new_entries()
        assert entries[-1].kind == "pull"
        assert entries[-1].branch_id == BRANCH_DEMO
        assert entries[-1].status == "rejected"
        assert entries[-1].detail

        # 带请求体的请求令牌不对：端标识从请求体里认；要点不拿种类的叫法来凑，留空
        resp = await client.post(
            "/api/v1/events",
            json={
                "idempotency_key": "demo-ev-401",
                "branch_id": BRANCH_DEMO,
                "occurred_at_ms": 1000,
                "kind": "browsed",
                "actor_role": "self",
                "summary": "令牌不对的上报",
            },
            headers={"authorization": "Bearer wrong"},
        )
        assert resp.status_code == 401
        entries = await watcher.new_entries()
        assert entries[-1].kind == "events"
        assert entries[-1].branch_id == BRANCH_DEMO
        assert entries[-1].summary == ""
    await ctx.db.close()


async def test_mcp_entry_and_tool_calls_recorded(tmp_path) -> None:
    app, ctx, client = await _make_client(tmp_path, auth_token="secret-token")
    async with app.router.lifespan_context(app):
        watcher = EntryWatcher(ctx)
        # 令牌不对的 /mcp 请求：状态码不小于 400 才在入口记一条
        resp = await client.post("/mcp", content=b"{}", headers={"content-type": "application/json"})
        assert resp.status_code == 401
        entries = await watcher.new_entries()
        assert entries[-1].kind == "mcp"
        assert entries[-1].status == "rejected"
        assert entries[-1].status_code == 401

        # 工具调用由分发函数记录；任何字段都不含检索词
        text, is_error = await _dispatch_tool(ctx, name="maigo_recall_life", args={"query": "绝密检索词", "days": 7})
        assert is_error is False
        entries = await watcher.new_entries()
        entry = entries[-1]
        assert entry.kind == "mcp"
        assert entry.status == "ok"
        assert entry.status_code is None
        assert entry.summary == "回忆检索 · 近 7 天"
        blob = json.dumps([e.__dict__ for e in entries], ensure_ascii=False)
        assert "绝密检索词" not in blob

        # 返回错误文字的工具调用记被拒；调用不存在的工具时要点写明，原因不重复，也不回写它传来的工具名
        text, is_error = await _dispatch_tool(ctx, name="maigo_unknown_tool", args={})
        assert is_error is True
        entries = await watcher.new_entries()
        assert entries[-1].status == "rejected"
        assert entries[-1].summary == "没有这个工具"
        assert entries[-1].detail == ""

        # 查跨端人物档案不写外部账号
        text, is_error = await _dispatch_tool(
            ctx, name="maigo_lookup_person", args={"platform": "qq", "external_id": "99988877"}
        )
        blob = json.dumps([e.__dict__ for e in await watcher.new_entries()], ensure_ascii=False)
        assert "99988877" not in blob
    await ctx.db.close()


async def test_synthesis_round_recorded(tmp_path) -> None:
    app, ctx, client = await _make_client(tmp_path)
    async with app.router.lifespan_context(app):
        watcher = EntryWatcher(ctx)
        report = await ctx.bg_synthesizer.trigger_now(force_seal=False, trigger="看板上手动触发")
        assert report.processed_events == 0
        entries = await watcher.new_entries()
        entry = entries[-1]
        assert entry.kind == "synthesis"
        assert entry.branch_id == ""
        assert entry.status == "ok"
        assert entry.status_code is None
        assert entry.summary == "看板上手动触发 · 没有要处理的事件"

        # 整理抛异常时记 failed（detail 写异常类名）并照常往上抛
        async def _boom(*args: Any, **kwargs: Any) -> Any:
            raise RuntimeError("整理炸了")

        original = ctx.synthesizer.synthesize_pending
        ctx.synthesizer.synthesize_pending = _boom  # type: ignore[method-assign]
        with pytest.raises(RuntimeError):
            await ctx.bg_synthesizer.trigger_now(force_seal=False, trigger="签入后触发")
        ctx.synthesizer.synthesize_pending = original  # type: ignore[method-assign]
        entries = await watcher.new_entries()
        assert entries[-1].status == "failed"
        assert entries[-1].detail == "RuntimeError"
    await ctx.db.close()


async def test_broker_publishes_interaction_logged(tmp_path) -> None:
    app, ctx, client = await _make_client(tmp_path)
    async with app.router.lifespan_context(app):
        queue = ctx.broker.subscribe()
        resp = await client.post(
            "/api/v1/events",
            json={
                "idempotency_key": "demo-ev-notify",
                "branch_id": BRANCH_DEMO,
                "occurred_at_ms": 1000,
                "kind": "browsed",
                "actor_role": "self",
                "visibility": "public",
                "summary": "示例见闻二",
            },
        )
        assert resp.status_code == 200
        frame = ""
        for _ in range(10):
            frame = await asyncio.wait_for(queue.get(), timeout=5)
            if "interaction_logged" in frame:
                break
        assert "interaction_logged" in frame
        ctx.broker.unsubscribe(queue)
    await ctx.db.close()


async def test_interaction_list_endpoint_shapes(tmp_path) -> None:
    app, ctx, client = await _make_client(tmp_path)
    async with app.router.lifespan_context(app):
        clock: ClockMs = ctx.clock_ms
        now = int(clock())
        ctx.interactions.record(InteractionEntry(occurred_ms=now - 5000, kind="pull", status="ok", branch_id=BRANCH_DEMO))
        ctx.interactions.record(InteractionEntry(occurred_ms=now - 4000, kind="pull", status="rejected", branch_id=BRANCH_DEMO, status_code=422))
        ctx.interactions.record(InteractionEntry(occurred_ms=now - 3000, kind="events", status="ok", branch_id="bilibili_ops"))
        ctx.interactions.record(InteractionEntry(occurred_ms=now - 2000, kind="synthesis", status="ok", branch_id=""))
        assert await ctx.interactions.flush() == 4

        resp = await client.get("/api/v1/dashboard/interactions")
        assert resp.status_code == 200
        data = resp.json()
        assert data["total"] == 4
        assert data["has_more"] is False
        assert [item["occurred_ms"] for item in data["items"]] == [now - 2000, now - 3000, now - 4000, now - 5000]
        assert set(data["items"][0].keys()) >= {
            "id", "occurred_ms", "branch_id", "kind", "shape", "scope",
            "summary", "status", "status_code", "duration_ms", "detail",
        }

        # 翻页与筛选
        resp = await client.get("/api/v1/dashboard/interactions", params={"limit": 2})
        data = resp.json()
        assert data["total"] == 4
        assert data["has_more"] is True
        assert len(data["items"]) == 2
        next_page = await client.get(
            "/api/v1/dashboard/interactions", params={"limit": 2, "before_id": data["items"][-1]["id"]}
        )
        assert [i["occurred_ms"] for i in next_page.json()["items"]] == [now - 4000, now - 5000]

        resp = await client.get("/api/v1/dashboard/interactions", params={"branch_id": BRANCH_DEMO})
        assert resp.json()["total"] == 2
        resp = await client.get("/api/v1/dashboard/interactions", params={"kind": "pull,events"})
        assert resp.json()["total"] == 3
        resp = await client.get("/api/v1/dashboard/interactions", params={"status": "rejected,failed"})
        assert resp.json()["total"] == 1

        # 概况接口的形状
        resp = await client.get("/api/v1/dashboard/interactions/summary")
        assert resp.status_code == 200
        s = resp.json()
        assert s["total"] == 4
        assert s["by_kind"]["pull"] == 2
        assert s["by_status"]["rejected"] == 1
        assert s["branches"][0]["branch_id"] == BRANCH_DEMO
        assert s["branches"][0]["problems"] == 1
        assert s["maigo"]["count"] == 1
        assert s["maigo"]["last_occurred_ms"] == now - 2000
        assert set(s["today_window"].keys()) == {"start_ms", "end_ms"}
        assert s["since_ms"] == s["until_ms"] - 3_600_000
        # until 与 now 是两次读钟，允许同毫秒附近的微小差值
        assert 0 <= s["now_ms"] - s["until_ms"] < 100
        assert s["today_window"]["start_ms"] < s["today_window"]["end_ms"]

        # last_ms：以服务端当前时间为终点往前推窗口；显式 since_ms/until_ms 优先
        resp = await client.get("/api/v1/dashboard/interactions/summary", params={"last_ms": 60000})
        s2 = resp.json()
        # last_ms：以服务端当前时间为终点往前推窗口；until 与 now 两次读钟允许微差
        assert 0 <= int(clock()) - s2["until_ms"] < 100
        assert s2["since_ms"] == s2["until_ms"] - 60000
        resp = await client.get(
            "/api/v1/dashboard/interactions/summary",
            params={"since_ms": now - 10000, "until_ms": now - 1000, "last_ms": 60000},
        )
        s3 = resp.json()
        assert s3["since_ms"] == now - 10000
        assert s3["until_ms"] == now - 1000

        # 时间窗口内没有任何 MaiGO 自身动作时 maigo 为 null
        resp = await client.get("/api/v1/dashboard/interactions/summary", params={"since_ms": 1, "until_ms": 2})
        assert resp.json()["maigo"] is None
    await ctx.db.close()


async def _new_of_kind(watcher: EntryWatcher, kind: str) -> InteractionEntry:
    """取自上次以来新落库的往来里指定种类的唯一一条；别的种类（比如签入后后台触发的整理）忽略。"""
    matched = [e for e in await watcher.new_entries() if e.kind == kind]
    assert len(matched) == 1, f"期望恰好一条 {kind}，实际 {[e.kind for e in matched]}"
    return matched[0]


async def test_log_loop_yields_to_event_loop_in_throttle_window(tmp_path) -> None:
    """节流窗口内又来新记录时，后台循环必须让出事件循环。

    回归：早先的循环在窗口内空转、不让出事件循环，整个服务在每次往来之后的最多两秒里没有响应。
    """
    ctx = build_context(make_config(tmp_path))
    await ctx.db.initialize()
    notified: List[int] = []
    log = InteractionLog(ctx.db, notifier=lambda _event, data: notified.append(int(data["count"])))
    log.start()

    def _count(conn) -> int:
        return int(conn.execute("SELECT COUNT(*) FROM interaction_log").fetchone()[0])

    try:
        log.record(InteractionEntry(occurred_ms=1, kind="events", status="ok"))
        # 等后台循环把第一条写完并发出通知；写库要在线程里做，多让出几次
        for _ in range(200):
            await asyncio.sleep(0)
        assert await ctx.db.run(_count) == 1
        assert notified == [1]

        # 两秒窗口内再来六条：照常写入，通知先欠着
        for index in range(2, 8):
            log.record(InteractionEntry(occurred_ms=index, kind="events", status="ok"))
        started = time.perf_counter()
        for _ in range(200):
            await asyncio.sleep(0)
        assert time.perf_counter() - started < 0.5
        for _ in range(200):
            if await ctx.db.run(_count) == 7:
                break
            await asyncio.sleep(0)
        assert await ctx.db.run(_count) == 7
        assert notified == [1]
    finally:
        await log.stop()
    await ctx.db.close()


# 一张 1×1 像素的 PNG，测试上传临时图片用
TINY_PNG_B64 = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8DwHwAFBQIAX8jx0gAAAABJRU5ErkJggg=="


async def test_route_notes_match_what_happened(tmp_path) -> None:
    """各路由补的要点要和实际发生的对得上：没写总标题的场次、信令从哪个端到哪个端、谁改了信令等。"""
    app, ctx, client = await _make_client(tmp_path)
    async with app.router.lifespan_context(app):
        watcher = EntryWatcher(ctx)
        now = int(ctx.clock_ms())

        # 只填了分段标题的彩排：签出和心跳的要点都用分段标题
        resp = await client.post(
            "/api/v1/sessions/checkout",
            json={
                "branch_id": "mc_runner",
                "external_session_id": "demo-rehearsal-1",
                "kind": "rehearsal",
                "segment_title": "修矿车漏斗",
            },
        )
        assert resp.status_code == 200
        game_checkout = resp.json()["checkout_id"]
        checkout_entry = await _new_of_kind(watcher, "checkout")
        assert checkout_entry.summary == "彩排 · 修矿车漏斗"

        assert (await client.post(f"/api/v1/sessions/{game_checkout}/heartbeat", json={})).status_code == 200
        heartbeat_entry = await _new_of_kind(watcher, "heartbeat")
        assert heartbeat_entry.summary == "修矿车漏斗"
        assert heartbeat_entry.branch_id == "mc_runner"

        # 直播间签出一场直播，群里的端给它发一条信令：要点用两端的中文名
        resp = await client.post(
            "/api/v1/sessions/checkout",
            json={
                "branch_id": "amaidesu",
                "external_session_id": "demo-live-1",
                "kind": "live",
                "title": "灯塔顶层封顶",
            },
        )
        assert resp.status_code == 200
        live_checkout = resp.json()["checkout_id"]
        await _new_of_kind(watcher, "checkout")
        resp = await client.post(
            f"/api/v1/sessions/{live_checkout}/signals",
            json={"source_branch": BRANCH_DEMO, "content": "看看灯塔顶层的红石", "visibility": "group"},
        )
        assert resp.status_code == 200
        assert resp.json()["live"] is True
        signal_id = resp.json()["signal"]["id"]
        relay_entry = await _new_of_kind(watcher, "signal")
        assert relay_entry.branch_id == BRANCH_DEMO
        assert relay_entry.summary == f"行动请求 #{signal_id} · QQ群 → 直播间 · 待处理"

        # 下一次心跳把信令带回去：形态记 signal，要点写带回几条
        assert (await client.post(f"/api/v1/sessions/{live_checkout}/heartbeat", json={})).status_code == 200
        beat_entry = await _new_of_kind(watcher, "heartbeat")
        assert beat_entry.shape == "signal"
        assert beat_entry.summary == "灯塔顶层封顶 · 带回信令 1 条"

        # 拉取信令列表：端标识认成这场直播的端
        assert (await client.get(f"/api/v1/sessions/{live_checkout}/signals")).status_code == 200
        list_entry = await _new_of_kind(watcher, "signal")
        assert list_entry.shape == "list"
        assert list_entry.branch_id == "amaidesu"
        assert list_entry.summary == "拉取信令 1 条"

        # 改信令状态的是收信令的一方
        resp = await client.patch(
            f"/api/v1/sessions/{live_checkout}/signals/{signal_id}",
            json={"status": "accepted"},
        )
        assert resp.status_code == 200
        patch_entry = await _new_of_kind(watcher, "signal")
        assert patch_entry.branch_id == "amaidesu"
        assert patch_entry.summary == f"信令 #{signal_id} · 已答应去办"

        # 签入：这一场没有别的东西入库，只把那条行动请求记成了约定，要点就写标题和约定的条数
        resp = await client.post(f"/api/v1/sessions/{live_checkout}/checkin", json={"ended_at_ms": now})
        assert resp.status_code == 200
        checkin_entry = await _new_of_kind(watcher, "checkin")
        assert checkin_entry.branch_id == "amaidesu"
        assert checkin_entry.summary == "灯塔顶层封顶 · 约定 1 条"

        # 快捷录入没填“算在哪个端”：只写种类，不拖一句空的“算在”
        resp = await client.post(
            "/api/v1/dashboard/quick-note",
            json={"kind": "browsed", "content": "示例见闻", "branch_id": "  ", "synthesize_now": False},
        )
        assert resp.status_code == 200
        quick_entry = await _new_of_kind(watcher, "operator")
        assert quick_entry.summary == "快捷录入：见闻"

        # 拉取上下文时带了空的版本号：当作第一次拉取；要点里有实时动态的字数
        resp = await client.get(f"/api/v1/views/context?branch_id={BRANCH_DEMO}&if_brief_etag=")
        assert resp.status_code == 200
        pull_entry = await _new_of_kind(watcher, "pull")
        assert pull_entry.shape == "first"
        assert "带回稳定背景" in pull_entry.summary
        assert "实时动态" in pull_entry.summary

        # 上传一张很小的图：不写成 0 KB
        resp = await client.post("/api/v1/media", json={"image_base64": TINY_PNG_B64})
        assert resp.status_code == 200
        media_entry = await _new_of_kind(watcher, "media")
        assert media_entry.summary == "上传图片 不到 1 KB"
    await ctx.db.close()
