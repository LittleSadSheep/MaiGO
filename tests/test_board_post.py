"""贴留言接口集成测试：收图、同事务落库、查重、被拒回滚、取附图与往来记录脱敏。"""

from __future__ import annotations

import asyncio
import base64
import sqlite3
from typing import Any, Dict, List

import httpx

from maigo.config import MaiGOConfig, MediaConfig, SynthesizerConfig
from maigo.container import MaiGOContext
from maigo.server import create_app
from maigo.storage.media import sniff_image_type

# 全部测试用的虚构端标识与内容（不指向任何真实账号或路径）
BRANCH_DEMO = "maibot"
BRANCH_LIVE = "amaidesu"
BRANCH_GAME = "mc_runner"

# 正文与链接里各埋一个独特记号，用来断言往来记录里不出现留言内容
SUMMARY_MARKER = "summary-marker-4e7a"
URL_MARKER = "url-marker-b19d"


class MutableClock:
    """可手拨的毫秒时钟。"""

    def __init__(self, initial_ms: int) -> None:
        self.now_ms = initial_ms

    def __call__(self) -> int:
        return self.now_ms


def make_config(tmp_path) -> MaiGOConfig:
    return MaiGOConfig(
        db_path=str(tmp_path / "board.sqlite3"),
        synthesizer=SynthesizerConfig(auto_background=False),
        # 临时图片放进临时目录，测试不往仓库根的 data/media 里留文件；保留期固定 1 小时方便拨钟
        media=MediaConfig(dir=str(tmp_path / "media"), ttl_hours=1),
    )


async def make_client(tmp_path, clock: MutableClock) -> tuple[Any, MaiGOContext, httpx.AsyncClient]:
    app = create_app(make_config(tmp_path), clock_ms=clock)
    ctx: MaiGOContext = app.state.maigo_ctx
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver")
    return app, ctx, client


def jpeg_bytes() -> bytes:
    """按 JPEG 文件头拼几张字节，能被 sniff_image_type 认出来即可。"""
    return b"\xff\xd8\xff" + b"demo-image-body" * 4


def png_bytes() -> bytes:
    """按 PNG 文件头拼几张字节。"""
    return b"\x89PNG\r\n\x1a\n" + b"demo-image-body" * 4


async def upload_image(client: httpx.AsyncClient, raw: bytes) -> str:
    """走真实的临时图片接口上传一张图，返回 media_id。"""
    resp = await client.post("/api/v1/media", json={"image_base64": base64.b64encode(raw).decode()})
    assert resp.status_code == 200, resp.text
    return str(resp.json()["media_id"])


def board_message_payload(**overrides: Any) -> Dict[str, Any]:
    """一条最小可用的贴留言请求体，测试按需覆盖字段。"""
    payload: Dict[str, Any] = {
        "idempotency_key": "demo-board-1",
        "branch_id": BRANCH_DEMO,
        "occurred_at_ms": 1000,
        "kind": "speech",
        "actor_role": "self",
        "visibility": "public",
        "summary": f"给直播间带句话 {SUMMARY_MARKER}",
        "to": [BRANCH_LIVE],
        "materials": [{"kind": "link", "url": f"https://example.com/{URL_MARKER}", "title": "示例链接"}],
    }
    payload.update(overrides)
    return payload


async def scalar(ctx: MaiGOContext, sql: str) -> int:
    """在库上跑一条只读聚合查询并返回整数结果。"""

    def _query(conn: sqlite3.Connection) -> int:
        return int(conn.execute(sql).fetchone()[0])

    return await ctx.db.run(_query)


async def test_post_message_with_link_and_image(tmp_path) -> None:
    clock = MutableClock(1_700_000_000_000)
    app, ctx, client = await make_client(tmp_path, clock)
    async with app.router.lifespan_context(app):
        media_id = await upload_image(client, jpeg_bytes())

        resp = await client.post("/api/v1/board/messages", json=board_message_payload(materials=[
            {"kind": "link", "url": f"https://example.com/{URL_MARKER}", "title": "示例链接"},
            {"kind": "image", "media_id": media_id},
        ]))
        assert resp.status_code == 200, resp.text
        data = resp.json()
        assert data["ok"] is True
        assert data["deduplicated"] is False

        # 原始事件与留言都入库了，留言指向这条事件
        event_id = int(data["event_id"])
        assert await scalar(ctx, "SELECT COUNT(*) FROM experience_events") == 1
        assert await scalar(ctx, "SELECT COUNT(*) FROM board_messages") == 1
        assert await scalar(ctx, "SELECT source_event_id FROM board_messages") == event_id
        assert await scalar(ctx, "SELECT COUNT(*) FROM board_targets") == 1
        assert await scalar(ctx, "SELECT COUNT(*) FROM board_materials") == 2

        # 点名记录还是未读
        assert await scalar(
            ctx, "SELECT COUNT(*) FROM board_targets WHERE target_branch = 'amaidesu' AND read_at_ms IS NULL"
        ) == 1

        # 图片文件从临时目录挪进了长期目录，临时目录里不再留这一张
        durable_names = {p.name for p in ctx.durable_media_store.dir.iterdir()}
        temp_names = {p.name for p in ctx.media_store.dir.iterdir()} if ctx.media_store.dir.is_dir() else set()
        assert media_id in durable_names
        assert media_id not in temp_names
    await ctx.db.close()


async def test_duplicate_idempotency_key_returns_existing(tmp_path) -> None:
    clock = MutableClock(1_700_000_000_000)
    app, ctx, client = await make_client(tmp_path, clock)
    async with app.router.lifespan_context(app):
        media_id_first = await upload_image(client, jpeg_bytes())
        media_id_second = await upload_image(client, png_bytes())
        payload = board_message_payload(materials=[{"kind": "image", "media_id": media_id_first}])
        first = await client.post("/api/v1/board/messages", json=payload)
        assert first.status_code == 200

        # 同一个去重编号再贴一次，这次带的是另一张图：直接返回已有的那条，不报错
        second = await client.post(
            "/api/v1/board/messages",
            json=board_message_payload(idempotency_key="demo-board-1", materials=[
                {"kind": "image", "media_id": media_id_second},
            ]),
        )
        assert second.status_code == 200
        data = second.json()
        assert data["deduplicated"] is True
        assert data["message_id"] == first.json()["message_id"]

        # 库里不重复；第二张图原封不动留在临时目录，没有被挪走
        assert await scalar(ctx, "SELECT COUNT(*) FROM board_messages") == 1
        assert await scalar(ctx, "SELECT COUNT(*) FROM experience_events") == 1
        assert media_id_second in {p.name for p in ctx.media_store.dir.iterdir()}
        assert media_id_second not in {p.name for p in ctx.durable_media_store.dir.iterdir()}
    await ctx.db.close()


async def test_concurrent_duplicate_submissions_return_one_message(tmp_path) -> None:
    clock = MutableClock(1_700_000_000_000)
    app, ctx, client = await make_client(tmp_path, clock)
    async with app.router.lifespan_context(app):
        # 端等超时后重试：同一个去重编号、同一张图，两次提交同时到达
        media_id = await upload_image(client, jpeg_bytes())
        payload = board_message_payload(materials=[{"kind": "image", "media_id": media_id}])
        first, second = await asyncio.gather(
            client.post("/api/v1/board/messages", json=payload),
            client.post("/api/v1/board/messages", json=payload),
        )

        # 两次都成功并指向同一条留言，后到的按重复提交返回；
        # 没有被误报成“图片不存在”——那张图已经被先到的收走了
        assert first.status_code == 200, first.text
        assert second.status_code == 200, second.text
        assert first.json()["message_id"] == second.json()["message_id"]
        assert sorted([first.json()["deduplicated"], second.json()["deduplicated"]]) == [False, True]
        assert await scalar(ctx, "SELECT COUNT(*) FROM board_messages") == 1
        assert await scalar(ctx, "SELECT COUNT(*) FROM board_targets") == 1
        assert await scalar(ctx, "SELECT COUNT(*) FROM board_materials") == 1
    await ctx.db.close()


async def test_idempotency_key_taken_by_plain_event_is_rejected(tmp_path) -> None:
    clock = MutableClock(1_700_000_000_000)
    app, ctx, client = await make_client(tmp_path, clock)
    async with app.router.lifespan_context(app):
        # 这个去重编号已经被一条普通事件用过
        plain = await client.post(
            "/api/v1/events",
            json={
                "idempotency_key": "demo-board-1",
                "branch_id": BRANCH_DEMO,
                "occurred_at_ms": 1000,
                "kind": "browsed",
                "actor_role": "self",
                "summary": "一条普通事件",
            },
        )
        assert plain.status_code == 200, plain.text

        media_id = await upload_image(client, jpeg_bytes())
        resp = await client.post(
            "/api/v1/board/messages",
            json=board_message_payload(materials=[{"kind": "image", "media_id": media_id}]),
        )
        # 留言要指向它自己的原始事件，不能挂到别人的事件上：整条被拒，原因点名去重编号
        assert resp.status_code == 400, resp.text
        assert "idempotency_key" in str(resp.json()["detail"])

        # 库里没有留言，事件还是原来那一条；图片退回了临时目录
        assert await scalar(ctx, "SELECT COUNT(*) FROM board_messages") == 0
        assert await scalar(ctx, "SELECT COUNT(*) FROM experience_events") == 1
        assert media_id in {p.name for p in ctx.media_store.dir.iterdir()}
        assert media_id not in {p.name for p in ctx.durable_media_store.dir.iterdir()}
    await ctx.db.close()


async def test_request_validation_rejections(tmp_path) -> None:
    clock = MutableClock(1_700_000_000_000)
    app, ctx, client = await make_client(tmp_path, clock)
    async with app.router.lifespan_context(app):
        media_id = await upload_image(client, jpeg_bytes())
        bad_bodies = [
            # 点名的端为空
            board_message_payload(to=["  "]),
            # 点名自己
            board_message_payload(to=[BRANCH_DEMO.upper()]),
            # 重复点名同一个端
            board_message_payload(to=[BRANCH_LIVE, BRANCH_LIVE]),
            # 图片缺 media_id
            board_message_payload(materials=[{"kind": "image"}]),
            # 链接缺 url
            board_message_payload(materials=[{"kind": "link", "title": "没带地址"}]),
            # 超过 3 张图片
            board_message_payload(materials=[{"kind": "image", "media_id": media_id} for _ in range(4)]),
        ]
        for body in bad_bodies:
            resp = await client.post("/api/v1/board/messages", json=body)
            assert resp.status_code == 422, (body, resp.text)
        # 校验不过的请求什么都不写
        assert await scalar(ctx, "SELECT COUNT(*) FROM board_messages") == 0
        assert await scalar(ctx, "SELECT COUNT(*) FROM experience_events") == 0
    await ctx.db.close()


async def test_missing_image_rejects_and_returns_adopted_ones(tmp_path) -> None:
    clock = MutableClock(1_700_000_000_000)
    app, ctx, client = await make_client(tmp_path, clock)
    async with app.router.lifespan_context(app):
        # 第一张图真实有效，第二张指向一个不存在的 media_id：整条按被拒处理
        good_id = await upload_image(client, jpeg_bytes())
        resp = await client.post(
            "/api/v1/board/messages",
            json=board_message_payload(materials=[
                {"kind": "image", "media_id": good_id},
                {"kind": "image", "media_id": "9999999999999-deadbeefcafe.jpg"},
            ]),
        )
        assert resp.status_code == 400, resp.text
        detail = str(resp.json()["detail"])
        assert "materials[1]" in detail
        assert "第 2 张" in detail

        # 排在前面已收走的那张退回了临时目录；库里没有这条留言和事件
        assert good_id in {p.name for p in ctx.media_store.dir.iterdir()}
        assert good_id not in {p.name for p in ctx.durable_media_store.dir.iterdir()}
        assert await scalar(ctx, "SELECT COUNT(*) FROM board_messages") == 0
        assert await scalar(ctx, "SELECT COUNT(*) FROM experience_events") == 0

        # 这次被拒也进了往来：归属的端、被拒的状态和原因都在
        await ctx.interactions.flush()
        rejected = await ctx.interactions.list_entries(
            since_ms=0, until_ms=9_999_999_999_999, kinds=["board"], limit=100
        )
        assert [(entry.branch_id, entry.status, entry.status_code) for entry in rejected] == [(BRANCH_DEMO, "rejected", 400)]
        assert "第 2 张图片不存在或已过期" in rejected[0].detail

        # 已过期：把时钟拨过临时图片的保留期（1 小时）再贴，同样整条被拒
        clock.now_ms += 3_600_001 + 1
        media_id = await upload_image(client, png_bytes())
        clock.now_ms += 3_600_001
        resp = await client.post(
            "/api/v1/board/messages",
            json=board_message_payload(idempotency_key="demo-board-expired", materials=[
                {"kind": "image", "media_id": media_id},
            ]),
        )
        assert resp.status_code == 400
        assert await scalar(ctx, "SELECT COUNT(*) FROM board_messages") == 0
    await ctx.db.close()


async def test_read_material_returns_original_bytes(tmp_path) -> None:
    clock = MutableClock(1_700_000_000_000)
    app, ctx, client = await make_client(tmp_path, clock)
    async with app.router.lifespan_context(app):
        raw = png_bytes()
        media_id = await upload_image(client, raw)
        resp = await client.post(
            "/api/v1/board/messages",
            json=board_message_payload(materials=[
                {"kind": "link", "url": "https://example.com/demo-link", "title": "示例链接"},
                {"kind": "image", "media_id": media_id},
            ]),
        )
        assert resp.status_code == 200
        material_id = await scalar(ctx, "SELECT MIN(id) FROM board_materials WHERE kind = 'image'")

        got = await client.get(f"/api/v1/board/materials/{material_id}")
        assert got.status_code == 200
        assert got.content == raw
        ext, mime = sniff_image_type(raw) or ("", "")
        assert got.headers["content-type"] == mime
        assert ext in ("jpg", "png")

        # 不存在的材料编号回 404
        missing = await client.get("/api/v1/board/materials/999999")
        assert missing.status_code == 404

        # 链接材料不是图片，也回 404
        link_material_id = await scalar(ctx, "SELECT MIN(id) FROM board_materials WHERE kind = 'link'")
        assert (await client.get(f"/api/v1/board/materials/{link_material_id}")).status_code == 404
    await ctx.db.close()


async def test_post_wakes_synthesizer_and_broadcasts(tmp_path) -> None:
    clock = MutableClock(1_700_000_000_000)
    app, ctx, client = await make_client(tmp_path, clock)
    async with app.router.lifespan_context(app):
        # 记下整理引擎被通知到的未整理事件数；不真跑整理，只验证唤醒链路
        notified: List[int] = []
        ctx.bg_synthesizer.notify_new_events = lambda hint=None: notified.append(hint)  # type: ignore[method-assign]

        queue = ctx.broker.subscribe()
        try:
            resp = await client.post(
                "/api/v1/board/messages",
                json=board_message_payload(kind="browsed", summary="示例见闻留言"),
            )
            assert resp.status_code == 200

            # 整理引擎被告知库里有 1 条未整理事件
            assert notified == [1]

            # 广播里收到 board_message 帧，带留言编号、贴的端与被点名的端
            frames: List[str] = []
            for _ in range(10):
                frame = await asyncio.wait_for(queue.get(), timeout=5)
                frames.append(frame)
                if "board_message" in frame:
                    break
            board_frame = next(f for f in frames if "board_message" in f)
            assert str(resp.json()["message_id"]) in board_frame
            assert BRANCH_DEMO in board_frame
            assert BRANCH_LIVE in board_frame
        finally:
            ctx.broker.unsubscribe(queue)
    await ctx.db.close()


async def test_interaction_log_never_contains_message_content(tmp_path) -> None:
    clock = MutableClock(1_700_000_000_000)
    app, ctx, client = await make_client(tmp_path, clock)
    async with app.router.lifespan_context(app):
        resp = await client.post("/api/v1/board/messages", json=board_message_payload())
        assert resp.status_code == 200
        message_id = int(resp.json()["message_id"])

        # 取一张附图也记往来
        media_id = await upload_image(client, png_bytes())
        post2 = await client.post(
            "/api/v1/board/messages",
            json=board_message_payload(
                idempotency_key="demo-board-2",
                to=[BRANCH_GAME],
                materials=[{"kind": "image", "media_id": media_id}],
            ),
        )
        assert post2.status_code == 200
        material_id = await scalar(
            ctx, f"SELECT id FROM board_materials WHERE message_id = {post2.json()['message_id']} AND kind = 'image'"
        )
        assert (await client.get(f"/api/v1/board/materials/{material_id}")).status_code == 200

        # 贴留言的往来要点：只记编号与点名了哪些端，不记内容；归属的端是贴留言的那个端
        assert await ctx.interactions.flush() >= 0
        entries = await ctx.interactions.list_entries(since_ms=0, until_ms=9_999_999_999_999, kinds=["board"], limit=100)
        summaries = [entry.summary for entry in entries]
        assert f"贴留言 #{message_id} · 点名 直播间" in summaries
        assert {entry.branch_id for entry in entries} == {BRANCH_DEMO}

        # 重复提交的在要点里写明返回的是已有的那条
        again = await client.post("/api/v1/board/messages", json=board_message_payload())
        assert again.status_code == 200 and again.json()["deduplicated"] is True
        await ctx.interactions.flush()
        entries = await ctx.interactions.list_entries(since_ms=0, until_ms=9_999_999_999_999, kinds=["board"], limit=100)
        assert f"贴留言 #{message_id} · 点名 直播间 · 重复提交" in [entry.summary for entry in entries]

        # 两个记号（正文记号与链接地址记号）不出现在任何往来记录的任何字段里
        all_entries = await ctx.interactions.list_entries(since_ms=0, until_ms=9_999_999_999_999, limit=1000)
        assert all_entries, "往来记录不应为空"
        for entry in all_entries:
            blob = " ".join(str(value) for value in vars(entry).values()).lower()
            assert SUMMARY_MARKER not in blob, blob
            assert URL_MARKER not in blob, blob
    await ctx.db.close()
