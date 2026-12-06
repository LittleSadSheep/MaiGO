"""留言板的已读与看板读取测试（表结构、图片存储与贴留言接口另有测试）。"""

from __future__ import annotations

from typing import List, Optional, Sequence

import httpx

from maigo.config import MaiGOConfig, MediaConfig, SynthesizerConfig
from maigo.container import MaiGOContext
from maigo.core.models import BoardMessageRow, NewBoardMaterial, NewExperienceEvent
from maigo.server import create_app

# 全部测试用的虚构内容：一条带长数字串的链接地址，用来核对链接不会被脱敏改写
LINK_URL = "https://example.invalid/watch/123456789"
PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"0" * 32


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
        # 两处图片目录都放进临时目录，测试不往仓库根的 data/ 里留文件
        media=MediaConfig(dir=str(tmp_path / "media")),
    )


async def seed_message(
    ctx: MaiGOContext,
    *,
    key: str,
    branch: str,
    targets: Sequence[str],
    summary: str,
    created_ms: int,
    visibility: str = "public",
    reaction: str = "",
    materials: Sequence[NewBoardMaterial] = (),
) -> BoardMessageRow:
    """绕过贴留言接口，直接入库一条原始事件和它对应的留言；这里只测已读与读取那一侧。"""
    res = await ctx.event_ingest.ingest_events(
        [
            NewExperienceEvent(
                idempotency_key=key,
                branch_id=branch,
                occurred_at_ms=created_ms,
                kind="browsed",
                actor_role="self",
                visibility=visibility,
                summary=summary,
                reaction=reaction,
            )
        ]
    )
    assert res.inserted_ids
    return await ctx.db.run(
        lambda conn: ctx.board_repo.create_message(
            conn,
            source_event_id=res.inserted_ids[0],
            source_branch=branch,
            visibility=visibility,
            targets=targets,
            materials=list(materials),
            created_at_ms=created_ms,
        )
    )


async def interaction_entries(ctx: MaiGOContext) -> List[object]:
    """把记录器队列写完再取全部往来记录。"""
    assert await ctx.interactions.flush() >= 0
    return await ctx.interactions.list_entries(since_ms=0, until_ms=9_999_999_999_999, limit=1000)


def make_client(app) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver")


async def test_unread_messages_follow_visibility_and_get_marked_read(tmp_path) -> None:
    app = create_app(make_config(tmp_path))
    ctx: MaiGOContext = app.state.maigo_ctx
    async with app.router.lifespan_context(app):
        public_row = await seed_message(
            ctx,
            key="b-1",
            branch="bilibili_ops",
            targets=["amaidesu", "maibot"],
            summary="刷到了一个简易飞艇教程",
            reaction="做法不难",
            created_ms=1_000,
        )
        private_row = await seed_message(
            ctx,
            key="b-2",
            branch="bilibili_ops",
            targets=["amaidesu"],
            visibility="private",
            summary="私聊里的一句托付",
            created_ms=2_000,
        )
        group_row = await seed_message(
            ctx,
            key="b-3",
            branch="bilibili_ops",
            targets=["maibot"],
            visibility="group",
            summary="群里提过的安排",
            created_ms=3_000,
        )

        async with make_client(app) as client:
            live_params = {"branch_id": "amaidesu", "target_visibility": "public"}
            # 直播端按公开场合拉上下文：只拿到公开的那条，私聊的那条不进公开的端
            first = (await client.get("/api/v1/views/context", params=live_params)).json()
            assert [item["id"] for item in first["board_messages"]] == [public_row.id]
            assert first["board_messages"][0]["source_branch"] == "bilibili_ops"
            assert first["board_messages"][0]["materials"] == []
            assert "提及本端的留言" in first["live_context"]
            assert f"[留言 #{public_row.id} · B站] 刷到了一个简易飞艇教程；想法：做法不难" in first["live_context"]
            assert "私聊里的一句托付" not in first["live_context"]

            # 放进响应就算已读：同一个端再拉一次不再返回它，实时动态里也不再写
            second = (await client.get("/api/v1/views/context", params=live_params)).json()
            assert second["board_messages"] == []
            assert "提及本端的留言" not in second["live_context"]
            # 已经读过的再标记一次不生效
            assert await ctx.board.mark_read(message_ids=[public_row.id], target_branch="amaidesu") == 0

            # 另一个被提及的端（群聊端，按群聊场合）拿得到公开的和群聊的那条
            third = (
                await client.get("/api/v1/views/context", params={"branch_id": "maibot", "target_visibility": "group"})
            ).json()
            assert [item["id"] for item in third["board_messages"]] == [public_row.id, group_row.id]
            # 私聊那条没有提及群聊端，就算按私聊场合拉也轮不到它
            fourth = (
                await client.get("/api/v1/views/context", params={"branch_id": "maibot", "target_visibility": "private"})
            ).json()
            assert fourth["board_messages"] == []

            # 往来要点：直播端两次拉取里，只有第一次写了带回几条留言
            entries = await interaction_entries(ctx)
            live_pulls = [entry for entry in entries if entry.kind == "pull" and entry.branch_id == "amaidesu"]
            assert len(live_pulls) == 2
            assert sum(1 for entry in live_pulls if "留言 1 条" in entry.summary) == 1

            listed = (await client.get("/api/v1/dashboard/board")).json()
            by_id = {item["id"]: item for item in listed["messages"]}
            # 公开那条两个端都读了；群聊那条也被群聊端读了
            assert {item["target_branch"] for item in by_id[public_row.id]["targets"]} == {"amaidesu", "maibot"}
            assert all(item["read_at_ms"] for item in by_id[public_row.id]["targets"])
            assert by_id[group_row.id]["targets"][0]["read_at_ms"] is not None
            # 私聊那条还在等：提及它的直播端按公开场合读不到它
            assert by_id[private_row.id]["targets"] == [
                {"target_branch": "amaidesu", "read_at_ms": None, "checkout_id": ""}
            ]

        # 按去重编号能找回已经贴过的留言，提及记录一起带回
        found = await ctx.db.run(
            lambda conn: ctx.board_repo.find_by_event_key(conn, branch_id="bilibili_ops", idempotency_key="b-1")
        )
        assert found is not None
        assert found.id == public_row.id
        assert [item.target_branch for item in found.targets] == ["amaidesu", "maibot"]


async def test_checkout_reads_messages_and_records_the_session(tmp_path) -> None:
    app = create_app(make_config(tmp_path))
    ctx: MaiGOContext = app.state.maigo_ctx
    async with app.router.lifespan_context(app):
        row = await seed_message(
            ctx, key="c-1", branch="bilibili_ops", targets=["amaidesu"], summary="下次开播可以试试", created_ms=1_000
        )
        async with make_client(app) as client:
            checkout = (
                await client.post(
                    "/api/v1/sessions/checkout",
                    json={
                        "branch_id": "amaidesu",
                        "external_session_id": "board-checkout-1",
                        "kind": "live",
                        "title": "试播一场",
                        "platform": "bilibili",
                    },
                )
            ).json()
            # 签出快照里带上了提及直播端的留言，实时动态的文字里也写了
            assert [item["id"] for item in checkout["board_messages"]] == [row.id]
            assert "提及本端的留言" in checkout["live_context"]

            listed = (await client.get("/api/v1/dashboard/board")).json()
            target = listed["messages"][0]["targets"][0]
            # 读的时候记下了是哪一场读的
            assert target["read_at_ms"] is not None
            assert target["checkout_id"] == checkout["checkout_id"]

            # 往来：签出那条的要点后面补了几条留言
            entries = await interaction_entries(ctx)
            checkout_entries = [entry for entry in entries if entry.kind == "checkout"]
            assert len(checkout_entries) == 1
            assert "直播 · 试播一场" in checkout_entries[0].summary
            assert "留言 1 条" in checkout_entries[0].summary


async def test_link_is_passed_intact_but_not_written_into_live_context(tmp_path) -> None:
    app = create_app(make_config(tmp_path))
    ctx: MaiGOContext = app.state.maigo_ctx
    async with app.router.lifespan_context(app):
        await seed_message(
            ctx,
            key="l-1",
            branch="bilibili_ops",
            targets=["amaidesu"],
            summary="看到一个教程",
            created_ms=1_000,
            materials=[NewBoardMaterial(kind="link", url=LINK_URL, title="简易飞艇教程")],
        )
        async with make_client(app) as client:
            body = (
                await client.get(
                    "/api/v1/views/context", params={"branch_id": "amaidesu", "target_visibility": "public"}
                )
            ).json()
            # 结构化字段里的链接原样给出：脱敏会把网址里的长数字串当成账号抹掉
            assert body["board_messages"][0]["materials"] == [
                {"kind": "link", "url": LINK_URL, "title": "简易飞艇教程", "material_id": None, "mime_type": ""}
            ]
            # 实时动态的文字会进模型提示词，所以只写链接标题，不写地址
            assert "附链接：简易飞艇教程" in body["live_context"]
            assert LINK_URL not in body["live_context"]
            assert "123456789" not in body["live_context"]


async def test_dashboard_board_filters_by_time(tmp_path) -> None:
    app = create_app(make_config(tmp_path))
    ctx: MaiGOContext = app.state.maigo_ctx
    async with app.router.lifespan_context(app):
        await seed_message(ctx, key="t-1", branch="bilibili_ops", targets=["amaidesu"], summary="早的", created_ms=1_000)
        middle = await seed_message(ctx, key="t-2", branch="amaidesu", targets=["maibot"], summary="中间的", created_ms=2_000)
        late = await seed_message(ctx, key="t-3", branch="bilibili_ops", targets=["amaidesu"], summary="晚的", created_ms=3_000)
        async with make_client(app) as client:
            # 起止之间（含头、不含尾）：只有中间那条
            body = (await client.get("/api/v1/dashboard/board", params={"since_ms": 1_500, "until_ms": 2_500})).json()
            assert [item["id"] for item in body["messages"]] == [middle.id]
            # 只给起点：等于时间戳的那条在内，新的在前
            body = (await client.get("/api/v1/dashboard/board", params={"since_ms": 2_000})).json()
            assert [item["id"] for item in body["messages"]] == [late.id, middle.id]
            # 时间段和按端筛叠加
            body = (
                await client.get("/api/v1/dashboard/board", params={"since_ms": 1_500, "source_branch": "bilibili_ops"})
            ).json()
            assert [item["id"] for item in body["messages"]] == [late.id]
            # 时间段和翻页叠加：只取窗口里编号更小的
            body = (
                await client.get("/api/v1/dashboard/board", params={"since_ms": 1_500, "before_id": late.id})
            ).json()
            assert [item["id"] for item in body["messages"]] == [middle.id]


async def test_dashboard_list_filters_and_material_download(tmp_path) -> None:
    app = create_app(make_config(tmp_path))
    ctx: MaiGOContext = app.state.maigo_ctx
    async with app.router.lifespan_context(app):
        # 先按各端现在的办法上传一张临时图片，再把它收作留言的附图
        stored = ctx.media_store.save_bytes(PNG_BYTES)
        adopted = ctx.durable_media_store.adopt_from(ctx.media_store, stored.media_id)
        assert adopted is not None
        image_row = await seed_message(
            ctx,
            key="i-1",
            branch="amaidesu",
            targets=["maibot"],
            summary="紫水晶今天还是没整完",
            created_ms=1_000,
            materials=[
                NewBoardMaterial(
                    kind="image", mime_type=adopted.mime_type, size_bytes=adopted.size_bytes, file_id=adopted.media_id
                )
            ],
        )
        other_row = await seed_message(
            ctx, key="i-2", branch="bilibili_ops", targets=["mc_runner"], summary="另一个端的留言", created_ms=2_000
        )

        async with make_client(app) as client:
            everything = (await client.get("/api/v1/dashboard/board")).json()
            # 新的在前；看板给运营看全部内容，带原话和对应的原始事件编号
            assert [item["id"] for item in everything["messages"]] == [other_row.id, image_row.id]
            detail = everything["messages"][1]
            assert detail["event_id"] == image_row.source_event_id
            assert detail["verbatim"] == ""
            material_id: Optional[int] = detail["materials"][0]["material_id"]
            assert material_id is not None

            # 按贴的端、被提及的端筛
            by_source = (await client.get("/api/v1/dashboard/board", params={"source_branch": "amaidesu"})).json()
            assert [item["id"] for item in by_source["messages"]] == [image_row.id]
            by_target = (await client.get("/api/v1/dashboard/board", params={"target_branch": "mc_runner"})).json()
            assert [item["id"] for item in by_target["messages"]] == [other_row.id]

            # 分页：只取编号比上一页最后一条小的
            first_page = (await client.get("/api/v1/dashboard/board", params={"limit": 1})).json()["messages"]
            assert [item["id"] for item in first_page] == [other_row.id]
            second_page = (
                await client.get("/api/v1/dashboard/board", params={"limit": 1, "before_id": other_row.id})
            ).json()["messages"]
            assert [item["id"] for item in second_page] == [image_row.id]

            # 群聊端读了带图的那条之后，只看“还有端没读的”只剩另一条
            await client.get("/api/v1/views/context", params={"branch_id": "maibot", "target_visibility": "public"})
            unread = (await client.get("/api/v1/dashboard/board", params={"unread_only": "true"})).json()["messages"]
            assert [item["id"] for item in unread] == [other_row.id]

            # 看板和端各有一条取附图的路径，取回的都是原来的字节和类型
            for path in (f"/api/v1/dashboard/board/materials/{material_id}", f"/api/v1/board/materials/{material_id}"):
                resp = await client.get(path)
                assert resp.status_code == 200
                assert resp.content == PNG_BYTES
                assert resp.headers["content-type"].startswith("image/png")
            assert (await client.get("/api/v1/board/materials/999999")).status_code == 404
            assert (await client.get("/api/v1/dashboard/board/materials/999999")).status_code == 404

            # 端取附图在往来里记一条；取不到的那次也记，标成被拒并写明原因。看板的读请求照旧不记。
            # 往来记录新的在前，所以被拒的那次排在前面
            entries = await interaction_entries(ctx)
            assert [(entry.summary, entry.status, entry.detail) for entry in entries if entry.kind == "media"] == [
                ("", "rejected", "留言附图不存在或已不是图片"),
                ("取留言附图", "ok", ""),
            ]
            assert not any(entry.kind == "other" for entry in entries)
