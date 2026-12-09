"""内容安全三层守门、QQ 留言板准入、立场相似去重与预召回 0.9s 超时降级测试。"""

from __future__ import annotations

import asyncio
from pathlib import Path
import sqlite3
from typing import List, Optional, Sequence

import httpx

from maigo.config import EmbeddingConfig, MaiGOConfig, SynthesizerConfig
from maigo.core.content_guard import check_qq_board_share, check_sighting_content
from maigo.core.digest import ChronicleSynthesizer
from maigo.core.digest_rules import AnchorCandidate, SlotSynthesisDraft
from maigo.core.identity import IdentityService
from maigo.core.models import NewExperienceEvent
from maigo.core.recall import HybridRecallService
from maigo.server import create_app
from maigo.server.mcp import _dispatch_tool
from maigo.storage.db import MaiGODatabase
from maigo.storage.repos import ExperienceEventRepo, PersonaAnchorRepo


class _Clock:
    def __init__(self, initial_ms: int) -> None:
        self.now = initial_ms

    def __call__(self) -> int:
        return self.now


class _HangingEmbeddingClient:
    """模拟远端向量接口卡顿，触发高置信预召回 0.9s 超时降级逻辑。"""

    def __init__(self, blocker: asyncio.Event) -> None:
        self._blocker = blocker

    @property
    def model_name(self) -> str:
        return "test-hanging-embed"

    async def embed_texts(self, texts: Sequence[str]) -> Optional[List[List[float]]]:
        del texts
        await self._blocker.wait()
        return None


def _base_config(tmp_path: Path, name: str = "guard.sqlite3") -> MaiGOConfig:
    return MaiGOConfig(
        db_path=str(tmp_path / name),
        synthesizer=SynthesizerConfig(auto_background=False),
        embedding=EmbeddingConfig(auto_index=False),
    )


def test_content_guard_blocks_sensitive_x_comedy_and_allows_tech(tmp_path: Path, monkeypatch) -> None:
    """验证政治敏感（含拆字与零宽混淆）、地域引战、X 源与纯搞笑混剪拦截，且常规技术安全话题零误伤。"""
    # 1. 建政、拆字混淆、零宽符混淆与地域引战均硬拦截
    assert check_sighting_content(title="键 政 讨论汇总", summary="关于执政党与国会选举的分析").allowed is False
    assert check_sighting_content(title="近期动态", summary="突发外\u200b交\u200b制\u200b裁与关\u200b税\u200b战升级").allowed is False
    assert check_sighting_content(title="群聊争执", summary="不要搞地域黑和地图炮引战").allowed is False
    assert check_sighting_content(title="不良推广", summary="某灰色站点提供裸聊与网络赌博盘口").allowed is False

    # 2. 外挂自定义词表环境变量生效
    blocklist_file = tmp_path / "extra_blocklist.txt"
    blocklist_file.write_text("# 本地自定义屏蔽\n演示违规暗语\n", encoding="utf-8")
    monkeypatch.setenv("MAIGO_EXTRA_BLOCKLIST_PATH", str(blocklist_file))
    verdict_custom = check_sighting_content(title="闲聊记录", summary="这条包含演示违规暗语测试句")
    assert verdict_custom.allowed is False
    assert verdict_custom.category == "custom_blocked"
    monkeypatch.delenv("MAIGO_EXTRA_BLOCKLIST_PATH", raising=False)

    # 3. 悲痛悼念与讣告：sighting 允许低敏存底（tragedy_obituary），QQ 留言板禁止主动搬运
    obit_s = check_sighting_content(title="某作曲家去世", summary="消息称其昨日因病离世，享年51岁")
    assert obit_s.allowed is True
    assert obit_s.category == "tragedy_obituary"
    obit_b = check_qq_board_share(
        source_branch="bilibili_ops",
        summary="刷到某个纪念视频，主角已于昨日去世，享年51岁",
        links=[("https://www.bilibili.com/video/BV1demo0001", "纪念回顾")],
    )
    assert obit_b.allowed is False
    assert obit_b.category == "tragedy_obituary"

    # 4. X/Twitter 风险源与镜像域名严禁经留言板推往 QQ
    x_board_1 = check_qq_board_share(
        source_branch="x_ops",
        summary="看到一个开源项目更新公告",
        links=[("https://example.invalid/post/1", "开源公告")],
    )
    assert x_board_1.allowed is False
    assert x_board_1.category == "high_risk_social_source"

    x_board_2 = check_qq_board_share(
        source_branch="daily_feeder",
        summary="转发一条外网推文",
        links=[("https://fxtwitter.com/demo_acc/status/123456", "外网动态")],
    )
    assert x_board_2.allowed is False
    assert x_board_2.category == "high_risk_social_source"

    # 5. 纯搞笑水视频与方言空耳混剪禁推 QQ 群
    comedy = check_qq_board_share(
        source_branch="bilibili_ops",
        summary="刷到一部抽象短片方言混剪",
        reaction="两分钟建议直接空耳，笑得停不下来",
        links=[("https://www.bilibili.com/video/BV1demo0002", "方言混剪")],
    )
    assert comedy.allowed is False
    assert comedy.category == "low_value_comedy_share"

    # 6. 技术、MC 模组、安全奇闻（含香港/上海/印度等正常地名背景）完全放行，不误杀
    tech = check_qq_board_share(
        source_branch="bilibili_ops",
        summary="某安全事故把私钥截断只剩首字节，256种可能直接能爆破",
        reaction="这脚本写的太草台班子了",
        links=[("https://www.bilibili.com/video/BV1demo0003", "安全事故复盘")],
    )
    assert tech.allowed is True
    mc = check_qq_board_share(
        source_branch="bilibili_ops",
        summary="看到一个格雷科技模组和机械动力联动的多方块自动化产线",
        links=[("https://www.bilibili.com/video/BV1demo0004", "MC自动化")],
    )
    assert mc.allowed is True


async def test_http_and_mcp_enforce_guard_and_context_filters_legacy_board(tmp_path: Path) -> None:
    """验证 HTTP/MCP 写入拦截、讣告见闻强制不主动浮起，以及 Context 出口过滤库内历史风险留言。"""
    clock = _Clock(1_796_780_000_000)
    app = create_app(_base_config(tmp_path, "routes_guard.sqlite3"), clock_ms=clock)

    async with app.router.lifespan_context(app):
        ctx = app.state.maigo_ctx
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver"
        ) as client:
            # 1. HTTP sightings 拦截敏感建政与开盒，MCP 同步拦截
            bad_s = await client.post(
                "/api/v1/sightings",
                json={
                    "idempotency_key": "bad-pol-1",
                    "branch_id": "bilibili_ops",
                    "title": "某建政讨论视频",
                    "summary": "讨论执政党外交制裁与关税战升级趋势",
                    "source_platform": "bilibili",
                },
            )
            assert bad_s.status_code == 400

            mcp_text, mcp_err = await _dispatch_tool(
                ctx,
                name="maigo_report_sighting",
                args={
                    "branch_id": "bilibili_ops",
                    "idempotency_key": "bad-mcp-1",
                    "title": "人肉开盒教学",
                    "summary": "教你如何人肉搜索网暴别人",
                },
            )
            assert mcp_err is True
            assert "拦截" in mcp_text

            # 2. HTTP 与 MCP 贴往 maibot 的留言严格拦截 X 源、建政与纯搞笑混剪
            bad_b_x = await client.post(
                "/api/v1/board/messages",
                json={
                    "idempotency_key": "board-x-1",
                    "branch_id": "x_ops",
                    "occurred_at_ms": clock(),
                    "kind": "browsed",
                    "actor_role": "system",
                    "visibility": "public",
                    "summary": "X 上刷到的动态",
                    "to": ["maibot"],
                    "materials": [{"kind": "link", "url": "https://x.com/demo/status/1", "title": "X动态"}],
                },
            )
            assert bad_b_x.status_code == 400

            bad_b_comedy, bad_b_err = await _dispatch_tool(
                ctx,
                name="maigo_post_board",
                args={
                    "branch_id": "bilibili_ops",
                    "idempotency_key": "board-comedy-1",
                    "to": ["maibot"],
                    "summary": "刷到一个方言混剪搞笑短片",
                    "reaction": "建议直接空耳",
                    "links": [{"url": "https://www.bilibili.com/video/BV1demo0009", "title": "搞笑混剪"}],
                },
            )
            assert bad_b_err is True
            assert "禁止推往 QQ 群" in bad_b_comedy

            # 3. 悲痛悼念见闻：即使上报时声明 cross_branch_allowed=True，入库后强制改 False 且不上主动 topics
            obit_res = await client.post(
                "/api/v1/sightings",
                json={
                    "idempotency_key": "obit-1",
                    "branch_id": "bilibili_ops",
                    "title": "某音乐制作人去世",
                    "summary": "12月8日因病离世，享年51岁，代表作多部经典配乐",
                    "source_platform": "bilibili",
                    "source_url": "https://www.bilibili.com/video/BV1demo0010",
                    "cross_branch_allowed": True,
                },
            )
            assert obit_res.status_code == 200
            obit_id = int(obit_res.json()["topic_id"])
            obit_row = await ctx.db.run(lambda conn: ctx.topics_repo.get_by_id(conn, obit_id))
            assert obit_row is not None
            assert obit_row.cross_branch_allowed is False

            # 4. 安全的 X 演唱会见闻依然可正常写入 sightings
            safe_x = await client.post(
                "/api/v1/sightings",
                json={
                    "idempotency_key": "safe-x-1",
                    "branch_id": "x_ops",
                    "title": "星光乐队新专辑预告",
                    "summary": "星光乐队发布春季新专试听片段",
                    "source_platform": "x",
                    "source_url": "https://x.com/example/status/99",
                },
            )
            assert safe_x.status_code == 200

            # 5. 模拟历史直写入库的 X 源残留留言，验证 maibot 上下文投影出口自动拦截
            def _seed_legacy_board(conn: sqlite3.Connection) -> None:
                ing = ctx.events_repo.ingest_batch(
                    conn,
                    [
                        NewExperienceEvent(
                            idempotency_key="legacy-x-board",
                            branch_id="x_ops",
                            occurred_at_ms=clock(),
                            kind="browsed",
                            actor_role="system",
                            visibility="public",
                            summary="历史遗留的X平台推送消息",
                        )
                    ],
                )
                ctx.board_repo.create_message(
                    conn,
                    source_event_id=ing.inserted_ids[0],
                    source_branch="x_ops",
                    visibility="public",
                    targets=["maibot"],
                    materials=[],
                    created_at_ms=clock(),
                )

            await ctx.db.run(_seed_legacy_board)
            view_resp = await client.get(
                "/api/v1/views/context", params={"branch_id": "maibot", "target_visibility": "group"}
            )
            assert view_resp.status_code == 200
            data = view_resp.json()
            assert data["board_messages"] == []
            assert all("去世" not in t["title"] for t in data["fresh_topics"])


async def test_stance_similarity_dedup_and_opposite_polarity_kept(tmp_path: Path) -> None:
    """验证同极性近义立场去重不连铸，同时正反冲突立场仍正常进入裁决流程。"""
    clock = _Clock(1_796_780_000_000)
    db = MaiGODatabase(tmp_path / "stance_dedup.sqlite3", clock_ms=clock)
    await db.initialize()
    event_repo = ExperienceEventRepo(clock_ms=clock)
    anchors_repo = PersonaAnchorRepo(clock_ms=clock)
    identity = IdentityService(db, clock_ms=clock)

    def _seed(conn: sqlite3.Connection) -> tuple[int, int, int, int]:
        ing = event_repo.ingest_batch(
            conn,
            [
                NewExperienceEvent(
                    idempotency_key="s1",
                    branch_id="maibot",
                    occurred_at_ms=clock() - 3_600_000,
                    kind="speech",
                    actor_role="self",
                    visibility="group",
                    summary="表态不喜欢乱起外号",
                    verbatim="正牌称呼挺好，我反对大家瞎起外号和玩谐音梗",
                ),
                NewExperienceEvent(
                    idempotency_key="s2",
                    branch_id="maibot",
                    occurred_at_ms=clock() - 600_000,
                    kind="speech",
                    actor_role="self",
                    visibility="group",
                    summary="再次表态别乱起外号",
                    verbatim="别给同伴瞎起外号和玩谐音梗了",
                ),
                NewExperienceEvent(
                    idempotency_key="s3",
                    branch_id="maibot",
                    occurred_at_ms=clock() - 300_000,
                    kind="speech",
                    actor_role="self",
                    visibility="group",
                    summary="喜欢红石自动化视频",
                    verbatim="我很喜欢看红石自动化产线教学视频",
                ),
                NewExperienceEvent(
                    idempotency_key="s4",
                    branch_id="maibot",
                    occurred_at_ms=clock() - 120_000,
                    kind="speech",
                    actor_role="self",
                    visibility="group",
                    summary="后来改变态度不喜欢了",
                    verbatim="我不喜欢纯红石自动化产线教程视频",
                ),
            ],
        )
        return ing.inserted_ids[0], ing.inserted_ids[1], ing.inserted_ids[2], ing.inserted_ids[3]

    e1, e2, e3, e4 = await db.run(_seed)

    class _DupStanceLLM:
        async def summarize_slot_with_context(
            self, *, day_key, slot_key, events, existing_stances=(), existing_arcs=(), persona_name="麦麦"
        ):
            del day_key, slot_key, events, existing_stances, existing_arcs, persona_name
            return SlotSynthesisDraft(
                body="群里聊了称呼习惯和红石视频。",
                public_body="群里聊了称呼习惯和红石视频。",
                group_body="群里聊了称呼习惯和红石视频。",
                anchors=[
                    AnchorCandidate(
                        anchor_type="stance",
                        content="认为‘示例羊’这个昵称挺好，反对大家瞎起外号和玩谐音梗。",
                        source_event_id=e1,
                        status="active",
                    ),
                    AnchorCandidate(
                        anchor_type="stance",
                        content="反对大家给示例羊瞎起外号和玩谐音梗（如‘大号羊’）。",
                        source_event_id=e2,
                        status="active",
                    ),
                    AnchorCandidate(
                        anchor_type="stance",
                        content="喜欢红石自动化产线教程视频。",
                        source_event_id=e3,
                        status="active",
                    ),
                    AnchorCandidate(
                        anchor_type="stance",
                        content="不喜欢纯红石自动化产线教程视频。",
                        source_event_id=e4,
                        status="active",
                    ),
                ],
            )

    synth = ChronicleSynthesizer(
        db,
        identity=identity,
        config=SynthesizerConfig(auto_background=False),
        clock_ms=clock,
        llm_client=_DupStanceLLM(),
    )
    await synth.synthesize_pending(force_seal=True)

    stances = await db.run(lambda c: anchors_repo.list_anchors(c, anchor_type="stance", statuses=["active"]))
    contents = [s.content for s in stances]
    # 近义重复的两条反对起外号只保留第一条；极性相反的新立场不被 find_similar 误吞
    assert sum("外号" in c for c in contents) == 1
    assert any(c.startswith("喜欢红石") for c in contents)
    assert any(c.startswith("不喜欢") for c in contents)
    await db.close()


async def test_high_confidence_recall_degrades_on_slow_embedding_timeout(tmp_path: Path) -> None:
    """验证高置信预召回在远端向量化卡顿时于 0.9s 超时预算内自动降级返回 FTS5 稀疏强命中。"""
    clock = _Clock(1_796_780_000_000)
    db = MaiGODatabase(tmp_path / "recall_timeout.sqlite3", clock_ms=clock)
    await db.initialize()
    event_repo = ExperienceEventRepo(clock_ms=clock)
    identity = IdentityService(db, clock_ms=clock)

    await db.run(
        lambda conn: event_repo.ingest_batch(
            conn,
            [
                NewExperienceEvent(
                    idempotency_key="sparse-hit-1",
                    branch_id="amaidesu",
                    occurred_at_ms=clock() - 3_600_000,
                    kind="speech",
                    actor_role="self",
                    visibility="public",
                    summary="昨天直播里在向日葵平原建了紫水晶拱门",
                    verbatim="紫水晶拱门两边挂了灯笼",
                )
            ],
        )
    )

    blocker = asyncio.Event()
    recall = HybridRecallService(
        db,
        identity=identity,
        embedding_config=EmbeddingConfig(auto_index=False),
        embedding_client=_HangingEmbeddingClient(blocker),
        clock_ms=clock,
    )
    try:
        res = await asyncio.wait_for(
            recall.recall_structured("紫水晶拱门", target_visibility="group", high_confidence_only=True),
            timeout=2.5,
        )
        assert res.text
        assert "紫水晶拱门" in res.text
    finally:
        blocker.set()
        await db.close()
