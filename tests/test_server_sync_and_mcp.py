"""阶段 3 HTTP REST API、SSE 与同端口 MCP 服务集成测试。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import asyncio
import socket
import uvicorn

import httpx
import httpx2
from mcp.client.session import ClientSession
from mcp.client.streamable_http import streamable_http_client

from maigo.config import MaiGOConfig, SynthesizerConfig
from maigo.core.models import NewExperienceEvent
from maigo.server import create_app


def _ms(year: int, month: int, day: int, hour: int, minute: int = 0) -> int:
    tz = timezone(timedelta(hours=8))
    return int(datetime(year, month, day, hour, minute, tzinfo=tz).timestamp() * 1000)


class MutableClock:
    def __init__(self, initial_ms: int) -> None:
        self.now_ms = initial_ms

    def __call__(self) -> int:
        return self.now_ms


async def test_auth_events_context_and_sessions_flow(tmp_path) -> None:
    clock = MutableClock(_ms(2026, 11, 24, 20, 0))
    cfg = MaiGOConfig(
        db_path=str(tmp_path / "api.sqlite3"),
        auth_token="secret-demo-token",
        synthesizer=SynthesizerConfig(auto_background=False),
    )
    app = create_app(cfg, clock_ms=clock)
    headers = {"Authorization": "Bearer secret-demo-token"}

    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            # 1. 健康检查无鉴权，业务接口缺失令牌返回 401
            assert (await client.get("/health")).status_code == 200
            assert (await client.get("/api/v1/views/context?branch_id=maibot")).status_code == 401

            # 2. 创建跨端人物并绑定 QQ 与 B站
            p_resp = await client.post(
                "/api/v1/dashboard/persons",
                headers=headers,
                json={"display_name": "老熟人甲", "notes": "爱做手工"},
            )
            assert p_resp.status_code == 200
            pid = p_resp.json()["person"]["id"]

            await client.post(
                "/api/v1/dashboard/persons/bind",
                headers=headers,
                json={"person_id": pid, "platform": "qq", "external_id": "10001", "external_name": "甲QQ"},
            )
            await client.post(
                "/api/v1/dashboard/persons/bind",
                headers=headers,
                json={"person_id": pid, "platform": "bilibili", "external_id": "20002", "external_name": "甲B站"},
            )

            # 3. 批量上报单条与批量事件（测试幂等）
            ev_bili = {
                "idempotency_key": "bili-101",
                "branch_id": "bilibili_ops",
                "occurred_at_ms": _ms(2026, 11, 24, 15, 0),
                "kind": "browsed",
                "actor_role": "self",
                "visibility": "public",
                "context_scope": "bilibili:video:BV999",
                "actors": [{"platform": "bilibili", "external_id": "20002", "display_name": "甲B站"}],
                "summary": "下午在B站刷到手工粘土甲鱼视频",
                "verbatim": "这个眼睛呆得好真实",
                "reaction": "晚上直播可以顺着聊手工翻车",
            }
            ev_priv = {
                "idempotency_key": "qq-priv-102",
                "branch_id": "maibot",
                "occurred_at_ms": _ms(2026, 11, 24, 15, 30),
                "kind": "interaction",
                "actor_role": "peer",
                "visibility": "private",
                "context_scope": "qq:private:10001",
                "actors": [{"platform": "qq", "external_id": "10001", "display_name": "甲QQ"}],
                "summary": "私聊说自己明天要体检",
            }
            ing1 = await client.post("/api/v1/events", headers=headers, json={"events": [ev_bili, ev_priv]})
            assert ing1.status_code == 200
            assert ing1.json()["accepted"] == 2

            # 幂等重投不重复插入
            ing_dup = await client.post("/api/v1/events", headers=headers, json=ev_bili)
            assert ing_dup.status_code == 200
            assert ing_dup.json()["accepted"] == 0
            assert ing_dup.json()["deduplicated"] == 1

            # 4. 手动触发日内整理后拉取群聊视图，检查 etag 与脱敏
            synth_resp = await client.post("/api/v1/dashboard/synthesize", headers=headers)
            assert synth_resp.status_code == 200
            assert synth_resp.json()["report"]["sealed_slots"] >= 1

            ctx1 = await client.get(
                "/api/v1/views/context",
                headers=headers,
                params={"branch_id": "maibot", "target_visibility": "group", "active_actors": "qq:10001"},
            )
            assert ctx1.status_code == 200
            data1 = ctx1.json()
            assert data1["stable_brief"] is not None
            assert "粘土" in data1["stable_brief"]
            assert "体检" not in data1["stable_brief"]
            assert "10001" not in data1["actor_cards"][0]["hint"]
            assert len(data1["fresh_topics"]) >= 1
            topic_id = data1["fresh_topics"][0]["id"]

            # etag 命中时省略 stable_brief
            ctx_cached = await client.get(
                "/api/v1/views/context",
                headers=headers,
                params={
                    "branch_id": "maibot",
                    "target_visibility": "group",
                    "if_brief_etag": data1["brief_etag"],
                },
            )
            assert ctx_cached.json()["stable_unchanged"] is True
            assert ctx_cached.json()["stable_brief"] is None

            # 标记该待聊话题在群聊消费过
            cons_resp = await client.post(
                f"/api/v1/topics/{topic_id}/consume", headers=headers, json={"branch_id": "maibot"}
            )
            assert cons_resp.status_code == 200
            assert "maibot" in cons_resp.json()["consumed_branches"]

            # 5. 显式丢弃的场次签出/签入不得进入正式记忆
            reh_out = await client.post(
                "/api/v1/sessions/checkout",
                headers=headers,
                json={
                    "branch_id": "amaidesu",
                    "external_session_id": "reh-1",
                    "kind": "rehearsal",
                    "title": "彩排测试场",
                },
            )
            reh_id = reh_out.json()["checkout_id"]
            reh_in = await client.post(
                f"/api/v1/sessions/{reh_id}/checkin",
                headers=headers,
                json={
                    "ended_at_ms": clock() + 5000,
                    "overview": "彩排内容绝不进库",
                    "archive_lines": [{"title": "彩排虚构事件", "verbatim": "彩排台词"}],
                    "discarded": True,
                },
            )
            assert reh_in.json()["ignored_rehearsal"] is True

            # 6. 正式场签出 -> 心跳 -> 签入
            live_out = await client.post(
                "/api/v1/sessions/checkout",
                headers=headers,
                json={
                    "branch_id": "amaidesu",
                    "external_session_id": "live-101",
                    "kind": "live",
                    "title": "夜晚杂谈与建灯塔",
                    "platform": "bilibili",
                    "room_id": "999001",
                    "segment_title": "杂谈",
                    "save_id": "mc-save-1",
                },
            )
            assert live_out.status_code == 200
            live_data = live_out.json()
            live_id = live_data["checkout_id"]
            assert any("提过一嘴" in c["transition_hint"] for c in live_data["topic_cards"])

            hb = await client.post(
                f"/api/v1/sessions/{live_id}/heartbeat",
                headers=headers,
                json={"segment_title": "MC建灯塔", "consumed_seed_ids": [topic_id]},
            )
            assert hb.status_code == 200
            assert hb.json()["consumed_count"] == 1

            # 此时 MaiBot 拉取视图能看到“你此刻正在bilibili开直播”
            mb_live = await client.get(
                "/api/v1/views/context",
                headers=headers,
                params={"branch_id": "maibot", "target_visibility": "group"},
            )
            assert "开直播（你自己是主播）" in mb_live.json()["live_context"]

            ci = await client.post(
                f"/api/v1/sessions/{live_id}/checkin",
                headers=headers,
                json={
                    "ended_at_ms": _ms(2026, 11, 24, 22, 0),
                    "overview": "今晚直播成功建成了海边新灯塔",
                    "save_id": "mc-save-1",
                    "save_summary": "海边灯塔已竣工亮灯",
                    "archive_lines": [
                        {
                            "title": "建成海边新灯塔",
                            "verbatim": "我们的海边灯塔终于亮起来啦",
                            "highlight": True,
                        }
                    ],
                    "promises": [
                        {
                            "content": "下次带大家建自动烤鸡机",
                            "verbatim": "下次开播咱们做个自动烤鸡机",
                            "status": "open",
                        }
                    ],
                },
            )
            assert ci.status_code == 200
            assert ci.json()["ingested_events"] >= 2
            assert ci.json()["synthesis_queued"] is True
            # 签入后索引与封存已转入后台异步队列，测试中显式等待排空后再核对稳定背景
            await app.state.maigo_ctx.bg_synthesizer.drain_post_checkin()

            # 下播后回到群聊，稳定背景立即能看到建成的灯塔与新约定
            mb_after = await client.get(
                "/api/v1/views/context",
                headers=headers,
                params={"branch_id": "maibot", "target_visibility": "group", "save_id": "mc-save-1"},
            )
            after_json = mb_after.json()
            assert "海边新灯塔" in (after_json["stable_brief"] or "")
            assert "彩排内容" not in (after_json["stable_brief"] or "")
            assert "自动烤鸡机" in (after_json["stable_brief"] or "")
            assert all("成功建成" not in p["content"] for p in after_json["open_promises"])
            assert "海边灯塔已竣工亮灯" in after_json["save_brief"]


async def test_mcp_streamable_http_tools_and_dashboard_routes(tmp_path) -> None:
    clock = MutableClock(_ms(2026, 11, 24, 20, 0))
    cfg = MaiGOConfig(
        db_path=str(tmp_path / "mcp.sqlite3"),
        auth_token="mcp-token",
        synthesizer=SynthesizerConfig(auto_background=False),
    )
    app = create_app(cfg, clock_ms=clock)
    headers = {"Authorization": "Bearer mcp-token"}

    async with app.router.lifespan_context(app):
        # 1. 准备基础数据与测试鉴权
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            p = (
                await client.post("/api/v1/dashboard/persons", headers=headers, json={"display_name": "老熟人甲"})
            ).json()
            pid = p["person"]["id"]
            await client.post(
                "/api/v1/dashboard/persons/bind",
                headers=headers,
                json={"person_id": pid, "platform": "qq", "external_id": "10001"},
            )
            await client.post(
                "/api/v1/dashboard/simulate-event",
                headers=headers,
                json={
                    "idempotency_key": "sim-1",
                    "branch_id": "bilibili_ops",
                    "occurred_at_ms": _ms(2026, 11, 24, 15, 0),
                    "kind": "browsed",
                    "actor_role": "self",
                    "visibility": "public",
                    "actors": [{"platform": "bilibili", "external_id": "20002"}],
                    "summary": "下午刷到像素风动画短片",
                    "verbatim": "转场太丝滑了",
                },
            )
            anc_resp = await client.post(
                "/api/v1/dashboard/anchors",
                headers=headers,
                json={
                    "anchor_type": "promise",
                    "content": "发一条像素动画感想动态",
                    "verbatim": "今晚发条动态安利这个动画",
                },
            )
            anchor_id = anc_resp.json()["item"]["id"]

            # 检查看板其余核心接口
            tl = await client.get("/api/v1/dashboard/timeline", headers=headers)
            assert tl.status_code == 200
            assert len(tl.json()["events"]) >= 1
            pv = await client.get(f"/api/v1/dashboard/persons/{pid}/preview", headers=headers)
            assert pv.status_code == 200
            assert "10001" not in pv.json()["card"]["hint"]
            br = await client.get("/api/v1/dashboard/branches", headers=headers)
            assert br.status_code == 200

            # 跨端 REST 回想接口：校验鉴权、命中公开经历与私聊可见性隔离
            await client.post(
                "/api/v1/events",
                headers=headers,
                json={
                    "idempotency_key": "priv-secret-1",
                    "branch_id": "maibot",
                    "occurred_at_ms": _ms(2026, 11, 24, 16, 0),
                    "kind": "interaction",
                    "actor_role": "peer",
                    "visibility": "private",
                    "actors": [{"platform": "qq", "external_id": "10001"}],
                    "summary": "私聊悄悄提起像素密码箱",
                },
            )
            unauth_recall = await client.get("/api/v1/views/recall", params={"query": "像素"})
            assert unauth_recall.status_code == 401
            pub_recall = await client.get(
                "/api/v1/views/recall",
                headers=headers,
                params={"query": "像素", "target_visibility": "group"},
            )
            assert pub_recall.status_code == 200
            pub_text = pub_recall.json()["text"]
            assert pub_recall.json()["ok"] is True
            assert "像素风动画" in pub_text
            assert "像素密码箱" not in pub_text
            priv_recall = await client.get(
                "/api/v1/views/recall",
                headers=headers,
                params={"query": "像素", "target_visibility": "private"},
            )
            assert priv_recall.status_code == 200
            assert "像素密码箱" in priv_recall.json()["text"]

        # 2. MCP 未鉴权拦截测试
        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app),
            base_url="http://testserver",
        ) as unauth_mcp:
            r = await unauth_mcp.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
            assert r.status_code == 401

        # 3. 使用官方 MCP StreamableHTTP 客户端调用全部三个工具
        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app),
            base_url="http://testserver",
            headers=headers,
        ) as mcp_http:
            async with streamable_http_client(
                "http://testserver/mcp",
                http_client=mcp_http,
                terminate_on_close=False,
            ) as (read_stream, write_stream):
                async with ClientSession(read_stream, write_stream) as session:
                    await session.initialize()
                    tools_res = await session.list_tools()
                    names = {t.name for t in tools_res.tools}
                    assert names == {
                        "maigo_recall_life",
                        "maigo_lookup_person",
                        "maigo_resolve_promise",
                        "maigo_get_context",
                        "maigo_report_sighting",
                        "maigo_report_speech",
                        "maigo_post_board",
                    }

                    recall_res = await session.call_tool("maigo_recall_life", {"query": "像素", "days": 7})
                    assert not recall_res.is_error
                    assert "像素风动画" in recall_res.content[0].text

                    lookup_res = await session.call_tool(
                        "maigo_lookup_person",
                        {"platform": "qq", "external_id": "10001", "target_visibility": "public"},
                    )
                    assert not lookup_res.is_error
                    assert "老熟人甲" in lookup_res.content[0].text
                    assert "10001" not in lookup_res.content[0].text

                    resolve_res = await session.call_tool(
                        "maigo_resolve_promise",
                        {"anchor_id": anchor_id, "status": "closed", "evidence": "B站动态已发出"},
                    )
                    assert not resolve_res.is_error
                    assert "已标记兑现" in resolve_res.content[0].text


async def test_real_uvicorn_sse_stream(tmp_path) -> None:
    """用真实本地环回端口启动 Uvicorn 验证 SSE 首帧与增量事件实时送达。"""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()

    cfg = MaiGOConfig(
        host="127.0.0.1",
        port=port,
        db_path=str(tmp_path / "sse.sqlite3"),
        auth_token="sse-tok",
        synthesizer=SynthesizerConfig(auto_background=False),
    )
    app = create_app(cfg)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    task = asyncio.create_task(server.serve())
    try:
        while not server.started:
            await asyncio.sleep(0.05)
        async with httpx.AsyncClient(
            base_url=f"http://127.0.0.1:{port}", headers={"Authorization": "Bearer sse-tok"}
        ) as client:
            async with client.stream("GET", "/api/v1/stream/notifications") as sse_resp:
                assert sse_resp.status_code == 200
                got_connected = False
                async for line in sse_resp.aiter_lines():
                    if "connected" in line:
                        got_connected = True
                        break
                assert got_connected is True
    finally:
        server.should_exit = True
        await task


async def test_checkin_is_async_and_promise_resolve_endpoint_works(tmp_path) -> None:
    """回归：/checkin 不阻塞在慢整理/慢建索引，且 /promises/{id}/resolve 与 promise 更新具类型/备注护栏。"""
    clock = MutableClock(_ms(2026, 12, 1, 22, 0))
    cfg = MaiGOConfig(
        db_path=str(tmp_path / "async_ci.sqlite3"),
        auth_token="async-tok",
        synthesizer=SynthesizerConfig(auto_background=False),
    )
    app = create_app(cfg, clock_ms=clock)
    ctx = app.state.maigo_ctx
    headers = {"Authorization": "Bearer async-tok"}

    release_synthesis = asyncio.Event()
    synth_entered = asyncio.Event()
    orig_synth = ctx.synthesizer.synthesize_pending

    async def slow_synthesize_pending(*, force_seal: bool = False):
        synth_entered.set()
        await release_synthesis.wait()
        return await orig_synth(force_seal=force_seal)

    ctx.synthesizer.synthesize_pending = slow_synthesize_pending  # type: ignore[method-assign]

    async with app.router.lifespan_context(app):
        # 预埋 1 条 stance 与 2 条 promise（带原备注）
        def _seed(conn):
            ev = ctx.events_repo.ingest_batch(
                conn,
                [
                    NewExperienceEvent(
                        idempotency_key="seed-self-1",
                        branch_id="amaidesu",
                        occurred_at_ms=clock() - 10_000,
                        kind="speech",
                        actor_role="self",
                        visibility="public",
                        summary="麦麦说喜欢海边建筑",
                        verbatim="我最喜欢在海边盖灯塔了",
                    )
                ],
            )
            ev_id = ev.inserted_ids[0]
            stance = ctx.anchors_repo.create(
                conn,
                anchor_type="stance",
                content="喜欢在海边盖灯塔",
                verbatim="我最喜欢在海边盖灯塔了",
                source_event_id=ev_id,
                branch_id="amaidesu",
                visibility="public",
                status="active",
                note="原立场备注",
            )
            p1 = ctx.anchors_repo.create(
                conn,
                anchor_type="promise",
                content="帮朋友修红石门",
                verbatim="下回帮你修红石门",
                source_event_id=ev_id,
                branch_id="amaidesu",
                visibility="public",
                status="open",
                note="原有备注要保留",
            )
            p2 = ctx.anchors_repo.create(
                conn,
                anchor_type="promise",
                content="带大家看萤石灯",
                verbatim="下次带大家看萤石灯",
                source_event_id=ev_id,
                branch_id="amaidesu",
                visibility="public",
                status="open",
                note="旧备注",
            )
            return stance.id, p1.id, p2.id

        stance_id, p1_id, p2_id = await ctx.db.run(_seed)

        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            co = await client.post(
                "/api/v1/sessions/checkout",
                headers=headers,
                json={"branch_id": "amaidesu", "external_session_id": "live-async-1", "kind": "live"},
            )
            checkout_id = co.json()["checkout_id"]

            # 1) 即使底层 synthesize_pending 挂起等待，/checkin 必须在超时阈值内立刻返回
            ci = await asyncio.wait_for(
                client.post(
                    f"/api/v1/sessions/{checkout_id}/checkin",
                    headers=headers,
                    json={
                        "ended_at_ms": clock(),
                        "overview": "测试异步签入与约定防护",
                        "archive_lines": [{"title": "异步签入档案", "verbatim": "很快返回不卡下播"}],
                        "promises": [
                            {"anchor_id": stance_id, "content": "误改立场", "status": "closed", "note": "不该生效"},
                            {"anchor_id": p2_id, "content": "带大家看萤石灯", "status": "closed", "note": ""},
                        ],
                    },
                ),
                timeout=1.0,
            )
            assert ci.status_code == 200
            ci_body = ci.json()
            assert ci_body["synthesis_queued"] is True
            assert ci_body["sealed_slots"] == 0
            # 只有真正 promise 被更新，且空 note 保留了原备注
            assert ci_body["updated_promises"] == 1

            # 放行后台整理并等待排空
            await synth_entered.wait()
            release_synthesis.set()
            await ctx.bg_synthesizer.drain_post_checkin()

            # 2) 验证独立 /api/v1/promises/{anchor_id}/resolve 端点
            res_ok = await client.post(
                f"/api/v1/promises/{p1_id}/resolve",
                headers=headers,
                json={"status": "closed", "note": "", "branch_id": "amaidesu"},
            )
            assert res_ok.status_code == 200
            assert res_ok.json()["status"] == "closed"
            assert res_ok.json()["note"] == "原有备注要保留"

            res_bad_type = await client.post(
                f"/api/v1/promises/{stance_id}/resolve",
                headers=headers,
                json={"status": "closed", "note": "尝试改立场"},
            )
            assert res_bad_type.status_code == 400

            res_missing = await client.post(
                "/api/v1/promises/999999/resolve",
                headers=headers,
                json={"status": "void"},
            )
            assert res_missing.status_code == 404

        stance_row = await ctx.db.run(lambda c: ctx.anchors_repo.get_by_id(c, stance_id))
        p2_row = await ctx.db.run(lambda c: ctx.anchors_repo.get_by_id(c, p2_id))
        assert stance_row is not None and stance_row.status == "active"
        assert p2_row is not None and p2_row.status == "closed" and p2_row.note == "旧备注"


async def test_mcp_universal_agent_workflow(tmp_path) -> None:
    """验证通用 Agent（如 Hermes）经 /mcp 完成“拉上下文与兴趣 -> 报见闻/本人发言 -> 贴留言板”闭环。"""
    clock = MutableClock(_ms(2026, 12, 8, 16, 0))
    cfg = MaiGOConfig(
        db_path=str(tmp_path / "mcp_agent.sqlite3"),
        auth_token="agent-tok",
        synthesizer=SynthesizerConfig(auto_background=False),
    )
    cfg.media.dir = str(tmp_path / "media")
    app = create_app(cfg, clock_ms=clock)
    headers = {"Authorization": "Bearer agent-tok"}
    tiny_png_b64 = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8DwHwAFBQIAX8jx0gAAAABJRU5ErkJggg=="

    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            # 预置运营置顶与屏蔽兴趣、一条私聊隐私事件，以及直播间留给 B 站端的留言
            await client.post(
                "/api/v1/dashboard/interests",
                headers=headers,
                json={"display_name": "机械动力", "category": "game", "status": "pinned"},
            )
            await client.post(
                "/api/v1/dashboard/interests",
                headers=headers,
                json={"display_name": "低质引战", "category": "general", "status": "muted"},
            )
            await client.post(
                "/api/v1/events",
                headers=headers,
                json={
                    "idempotency_key": "priv-guard-1",
                    "branch_id": "maibot",
                    "occurred_at_ms": clock(),
                    "kind": "interaction",
                    "actor_role": "peer",
                    "visibility": "private",
                    "summary": "私聊提到绝密个人体检报告",
                },
            )
            await client.post(
                "/api/v1/board/messages",
                headers=headers,
                json={
                    "idempotency_key": "live-to-bili-1",
                    "branch_id": "amaidesu",
                    "occurred_at_ms": clock(),
                    "kind": "milestone",
                    "actor_role": "self",
                    "visibility": "public",
                    "summary": "今晚灯塔竣工啦，可以写条动态预告剪辑",
                    "to": ["bilibili_ops"],
                    "materials": [
                        {"kind": "link", "url": "https://example.com/recap/101", "title": "灯塔竣工录播"},
                    ],
                },
            )
            media_resp = await client.post("/api/v1/media", headers=headers, json={"image_base64": tiny_png_b64})
            assert media_resp.status_code == 200
            media_id = media_resp.json()["media_id"]

        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app),
            base_url="http://testserver",
            headers=headers,
        ) as mcp_http:
            async with streamable_http_client(
                "http://testserver/mcp",
                http_client=mcp_http,
                terminate_on_close=False,
            ) as (read_stream, write_stream):
                async with ClientSession(read_stream, write_stream) as session:
                    await session.initialize()

                    # 1. 拉取上下文：应包含置顶/屏蔽兴趣与未读留言详情，不泄露私聊内容；二次拉取后该留言已读不再重复出现
                    ctx_res1 = await session.call_tool(
                        "maigo_get_context",
                        {"branch_id": "bilibili_ops", "target_visibility": "public"},
                    )
                    assert not ctx_res1.is_error
                    ctx_text1 = ctx_res1.content[0].text
                    assert "机械动力" in ctx_text1
                    assert "低质引战" in ctx_text1
                    assert "灯塔竣工啦" in ctx_text1
                    assert "https://example.com/recap/101" in ctx_text1
                    assert "绝密个人体检报告" not in ctx_text1

                    ctx_res2 = await session.call_tool(
                        "maigo_get_context",
                        {"branch_id": "bilibili_ops", "target_visibility": "public"},
                    )
                    assert not ctx_res2.is_error
                    assert "提及本端的未读留言详情" not in ctx_res2.content[0].text

                    # 2. 上报结构化见闻（含 B 站与 Telegram 频道）+ 幂等判重 + 非法链接拦截
                    s_res = await session.call_tool(
                        "maigo_report_sighting",
                        {
                            "branch_id": "bilibili_ops",
                            "idempotency_key": "bili-watch-BV1demo99",
                            "title": "浮空飞艇齿轮箱教程",
                            "summary": "详细演示了低耗能浮空飞艇动力布局",
                            "reaction": "很适合下次直播拿来试搭",
                            "scope_type": "world",
                            "epistemic": "confirmed",
                            "event_date": "2026-12-20",
                            "source_platform": "bilibili",
                            "source_url": "https://example.com/video/BV1demo99",
                            "source_author": "方块工匠",
                            "tags": ["机械动力", "飞艇"],
                        },
                    )
                    assert not s_res.is_error
                    assert "已入库" in s_res.content[0].text

                    s_dup = await session.call_tool(
                        "maigo_report_sighting",
                        {
                            "branch_id": "bilibili_ops",
                            "idempotency_key": "bili-watch-BV1demo99",
                            "title": "浮空飞艇齿轮箱教程",
                            "summary": "详细演示了低耗能浮空飞艇动力布局",
                        },
                    )
                    assert not s_dup.is_error
                    assert "幂等判重" in s_dup.content[0].text

                    tg_res = await session.call_tool(
                        "maigo_report_sighting",
                        {
                            "branch_id": "tg_channels",
                            "idempotency_key": "tg-chan-post-42",
                            "title": "独立游戏春季展定档通知",
                            "summary": "某独立游戏频道发布春季展直播时间表",
                            "source_platform": "telegram",
                            "tags": ["独立游戏"],
                        },
                    )
                    assert not tg_res.is_error

                    s_bad = await session.call_tool(
                        "maigo_report_sighting",
                        {
                            "branch_id": "bilibili_ops",
                            "idempotency_key": "bili-bad-url",
                            "title": "非法链接测试",
                            "summary": "尝试提交危险协议链接",
                            "source_url": "javascript:alert(1)",
                        },
                    )
                    assert s_bad.is_error

                    # 3. 上报本人发言：缺原话被防投毒拦截，带原话正常入库
                    sp_bad = await session.call_tool(
                        "maigo_report_speech",
                        {
                            "branch_id": "bilibili_ops",
                            "idempotency_key": "bili-sp-empty",
                            "summary": "发了一条动态",
                            "verbatim": "   ",
                        },
                    )
                    assert sp_bad.is_error

                    sp_ok = await session.call_tool(
                        "maigo_report_speech",
                        {
                            "branch_id": "bilibili_ops",
                            "idempotency_key": "bili-sp-1",
                            "summary": "在 B 站动态里答应周末试搭浮空飞艇",
                            "verbatim": "周末直播我来试试这个浮空飞艇齿轮箱！",
                            "context_scope": "bilibili:dynamic:555",
                        },
                    )
                    assert not sp_ok.is_error
                    assert "本人发言已入库" in sp_ok.content[0].text

                    # 4. 贴留言板：提及自己被拦；合法贴出（含链接与临时图片）后直播端签出即可读到
                    b_self = await session.call_tool(
                        "maigo_post_board",
                        {
                            "branch_id": "bilibili_ops",
                            "idempotency_key": "board-self-1",
                            "to": ["bilibili_ops"],
                            "summary": "不能提及自己",
                        },
                    )
                    assert b_self.is_error

                    b_ok = await session.call_tool(
                        "maigo_post_board",
                        {
                            "branch_id": "bilibili_ops",
                            "idempotency_key": "board-bili-1",
                            "to": ["amaidesu", "maibot"],
                            "summary": "刷到超稳浮空飞艇教程，直播可以试试",
                            "reaction": "结构很清晰",
                            "links": [{"url": "https://example.com/video/BV1demo99", "title": "飞艇教程"}],
                            "media_ids": [media_id],
                        },
                    )
                    assert not b_ok.is_error
                    assert "直播间、QQ群" in b_ok.content[0].text

                    b_dup = await session.call_tool(
                        "maigo_post_board",
                        {
                            "branch_id": "bilibili_ops",
                            "idempotency_key": "board-bili-1",
                            "to": ["amaidesu", "maibot"],
                            "summary": "刷到超稳浮空飞艇教程，直播可以试试",
                        },
                    )
                    assert not b_dup.is_error
                    assert "重复提交" in b_dup.content[0].text

        # 核验入库不变量：外界见闻关联原始事件必须为 browsed/system；直播端签出能收到留言与附图编号
        ctx = app.state.maigo_ctx
        ev_roles = await ctx.db.run(
            lambda c: {
                row["idempotency_key"]: (row["kind"], row["actor_role"])
                for row in c.execute("SELECT idempotency_key, kind, actor_role FROM experience_events").fetchall()
            }
        )
        assert ev_roles["bili-watch-BV1demo99"] == ("browsed", "system")
        assert ev_roles["bili-sp-1"] == ("speech", "self")

        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            co = await client.post(
                "/api/v1/sessions/checkout",
                headers=headers,
                json={"branch_id": "amaidesu", "external_session_id": "live-board-check", "kind": "live"},
            )
            assert co.status_code == 200
            board_msgs = co.json()["board_messages"]
            assert len(board_msgs) == 1
            assert board_msgs[0]["source_branch"] == "bilibili_ops"
            assert any(m["kind"] == "link" and m["url"] == "https://example.com/video/BV1demo99" for m in board_msgs[0]["materials"])
            assert any(m["kind"] == "image" and m["material_id"] is not None for m in board_msgs[0]["materials"])
