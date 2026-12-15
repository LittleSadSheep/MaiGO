"""回归与端到端测试：绝对时间存储换算、稳定背景客观场次事实与双通路（主题+时间表）检索。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import sqlite3
from typing import List, Optional, Sequence

import httpx
import pytest

from maigo.config import EmbeddingConfig, MaiGOConfig, SynthesizerConfig
from maigo.core.digest import ChronicleSynthesizer
from maigo.core.digest_rules import AnchorCandidate, ArcCandidate, SlotSynthesisDraft, TopicCandidate, compress_yesterday
from maigo.core.identity import IdentityService
from maigo.core.models import DailyChronicleRow, NewEpisodeRecord, NewExperienceEvent
from maigo.core.time_semantics import (
    anchor_relative_time,
    extract_time_window_from_query,
    format_episode_time_span,
    resolve_source_filter,
    resolve_time_window,
)
from maigo.server.app import create_app
from maigo.server.mcp import _dispatch_tool
from maigo.storage.db import MaiGODatabase
from maigo.storage.repos import DailyChronicleRepo, EpisodeRepo, ExperienceEventRepo, PersonaAnchorRepo, TopicSeedRepo

_TZ8 = timezone(timedelta(hours=8))


def _ms(year: int, month: int, day: int, hour: int, minute: int = 0) -> int:
    return int(datetime(year, month, day, hour, minute, tzinfo=_TZ8).timestamp() * 1000)


class _MutableClock:
    def __init__(self, current_ms: int) -> None:
        self.current_ms = current_ms

    def __call__(self) -> int:
        return self.current_ms

    def set(self, ts_ms: int) -> None:
        self.current_ms = ts_ms


class _RelativeLeakingLLM:
    """模拟整理模型仍偶尔写出裸相对时间词的场景，验证存储层确定性换算兜底。"""

    async def summarize_slot(
        self,
        *,
        day_key: str,
        slot_key: str,
        events: Sequence[object],
    ) -> Optional[SlotSynthesisDraft]:
        first_id = getattr(events[0], "id", 1) if events else 1
        return SlotSynthesisDraft(
            body="今天上午醒来想起昨晚播了四个多小时，群友原话「昨晚太精彩了」，明天继续修灯塔。",
            public_body="今天上午回顾昨晚四小时直播，明天计划继续修灯塔。",
            group_body="今天上午回顾昨晚四小时直播，明天继续修灯塔。",
            mood_tag="干劲十足",
            unfinished_thread="明天还要把灯塔顶补完",
            anchors=[
                AnchorCandidate(
                    anchor_type="promise",
                    content="明早开播先把灯塔顶补完",
                    source_event_id=first_id,
                    status="open",
                )
            ],
            topics=[
                TopicCandidate(
                    title="昨晚灯塔趣事",
                    summary="昨晚在游戏里修灯塔时遇到暴风雨",
                    reaction="今晚再去看看进展",
                    source_event_id=first_id,
                )
            ],
            arcs=[
                ArcCandidate(
                    title="海边灯塔建设",
                    summary="今天上午梳理了昨晚修灯塔的进度",
                    public_summary="今天上午整理了昨晚灯塔施工进度",
                    status="active",
                    source_event_id=first_id,
                )
            ],
        )


class _FakeEmbeddingClient:
    """离线确定性向量客户端：相同主题词落在同一基向量，验证向量路也严守时间上下界与来源筛选。"""

    model_name = "fake-time-embed"

    async def embed_texts(self, texts: Sequence[str]) -> Optional[List[List[float]]]:
        vecs: List[List[float]] = []
        for txt in texts:
            if "星砂" in txt:
                vecs.append([1.0, 0.0, 0.0, 0.0])
            elif "风车" in txt:
                vecs.append([0.0, 1.0, 0.0, 0.0])
            else:
                vecs.append([0.0, 0.0, 1.0, 0.0])
        return vecs


def test_anchor_relative_time_and_resolve_time_window() -> None:
    """验证存储侧相对词绝对化（保护引号内原话）与查询侧相对/绝对时间窗解析。"""
    anchored = anchor_relative_time(
        "今天上午觉得昨晚播太晚了，原话「昨晚挺开心」，明早继续修桥，2026年12月5日昨晚已备料。",
        anchor_day="2026-12-06",
    )
    assert "12月6日上午" in anchored
    assert "12月5日晚播太晚了" in anchored
    # 引号内原话保持字面原样不篡改
    assert "「昨晚挺开心」" in anchored
    assert "12月7日早上继续修桥" in anchored
    # 已带绝对日期前缀时不产生“12月5日12月5日晚”叠字
    assert "2026年12月5日晚已备料" in anchored
    assert "12月5日12月5日" not in anchored

    # 查询侧：2026-12-07 13:50 为基准解析“昨晚” -> [2026-12-06 18:00, 2026-12-07 04:00)
    ref = _ms(2026, 12, 7, 13, 50)
    w_last_night = resolve_time_window("昨晚", reference_ms=ref)
    assert w_last_night is not None
    assert w_last_night.day_keys == ("2026-12-06",)
    assert w_last_night.slot_keys == ("evening", "late_night")
    assert w_last_night.start_ms == _ms(2026, 12, 6, 18, 0)
    assert w_last_night.end_ms == _ms(2026, 12, 7, 4, 0)
    assert w_last_night.includes_past is True
    assert w_last_night.includes_future is False

    # 自然语言自动抽取时间窗并剥离时间词
    w_ext, rem = extract_time_window_from_query("？你昨晚从几点播到几点", reference_ms=ref)
    assert w_ext is not None
    assert w_ext.canonical == "last_night"
    assert "昨晚" not in rem

    # 未来窗口与绝对日期区间
    w_tmr = resolve_time_window("tomorrow", reference_ms=ref)
    assert w_tmr is not None
    assert w_tmr.day_keys == ("2026-12-08",)
    assert w_tmr.includes_future is True
    assert w_tmr.includes_past is False

    w_span = resolve_time_window("2026-12-05..2026-12-06", reference_ms=ref)
    assert w_span is not None
    assert w_span.day_keys == ("2026-12-05", "2026-12-06")

    # 跨零点场次时长格式化
    span_txt = format_episode_time_span(_ms(2026, 12, 6, 22, 41), _ms(2026, 12, 7, 0, 8))
    assert "2026-12-06 22:41～次日 00:08" in span_txt
    assert "1 小时 27 分钟" in span_txt

    # 来源/平台别名解析
    assert resolve_source_filter("直播间").canonical == "live"  # type: ignore[union-attr]
    assert resolve_source_filter("QQ群").canonical == "qq"  # type: ignore[union-attr]
    assert resolve_source_filter("minecraft").game_only is True  # type: ignore[union-attr]
    assert resolve_source_filter("规划").schedule_only is True  # type: ignore[union-attr]


@pytest.mark.asyncio
async def test_synthesis_persists_absolute_dates_and_prevents_rollover_drift(tmp_path) -> None:
    """验证整理落库的纪要/约定/话题/主线与跨日摘要全部换算为绝对日期，不再发生跨日套娃漂移。"""
    clock = _MutableClock(_ms(2026, 12, 6, 10, 30))
    db = MaiGODatabase(tmp_path / "abs_storage.sqlite3", clock_ms=clock)
    await db.initialize()
    identity = IdentityService(db, clock_ms=clock)
    event_repo = ExperienceEventRepo(clock_ms=clock)
    chronicle_repo = DailyChronicleRepo(clock_ms=clock)
    anchors_repo = PersonaAnchorRepo(clock_ms=clock)
    topics_repo = TopicSeedRepo(clock_ms=clock)

    synth = ChronicleSynthesizer(
        db,
        identity=identity,
        config=SynthesizerConfig(auto_background=False),
        clock_ms=clock,
        llm_client=_RelativeLeakingLLM(),
    )
    await db.run(
        lambda c: event_repo.ingest_batch(
            c,
            [
                NewExperienceEvent(
                    idempotency_key="abs-1",
                    branch_id="maibot",
                    occurred_at_ms=_ms(2026, 12, 6, 10, 0),
                    kind="speech",
                    actor_role="self",
                    visibility="group",
                    summary="讨论修灯塔计划",
                    verbatim="明早开播先把灯塔顶补完",
                )
            ],
        )
    )
    await synth.synthesize_pending(force_seal=True)

    # 校验 12-06 落库的全部派生表均无裸相对词（引号内原话除外）
    slot_row = await db.run(lambda c: chronicle_repo.get_slot(c, day_key="2026-12-06", slot_key="morning"))
    assert slot_row is not None
    assert "12月6日上午" in slot_row.body
    assert "12月5日晚播了四个多小时" in slot_row.body
    assert "「昨晚太精彩了」" in slot_row.body
    assert "12月7日继续修灯塔" in slot_row.body
    assert "12月7日还要把灯塔顶补完" in slot_row.unfinished_thread

    anchors = await db.run(lambda c: anchors_repo.list_anchors(c, anchor_type="promise", statuses=["open"]))
    assert anchors and "12月7日早上开播先把灯塔顶补完" in anchors[0].content

    topics = await db.run(lambda c: topics_repo.list_all(c, status="active"))
    assert topics
    assert "12月5日晚" in topics[0].title
    assert "12月5日晚" in topics[0].summary
    assert "12月6日晚" in topics[0].reaction

    # 切到次日 12-07 下午：跨日摘要直接采用“12月6日上午...”绝对日期，不再把昨晚变成 12-06 晚
    clock.set(_ms(2026, 12, 7, 13, 50))
    await synth.synthesize_pending(force_seal=False)
    carry = await db.run(lambda c: chronicle_repo.get_slot(c, day_key="2026-12-07", slot_key="yesterday_carry"))
    assert carry is not None
    assert "12月6日上午" in carry.group_body
    assert "12月5日晚四小时直播" in carry.group_body
    assert "昨天上午感觉昨晚" not in carry.group_body

    # 单独验证 compress_yesterday 输出绝对日期前缀
    sample = DailyChronicleRow(
        id=99,
        day_key="2026-12-06",
        slot_key="evening",
        status="sealed",
        body="今天晚上在河边钓鱼。",
        public_body="今天晚上在河边钓鱼。",
        group_body="今天晚上在河边钓鱼。",
        source_event_ids=[1],
        sealed_at_ms=1000,
        updated_at_ms=1000,
    )
    assert compress_yesterday([sample], "public_body") == "12月6日晚上在河边钓鱼。"
    await db.close()


@pytest.mark.asyncio
async def test_dual_path_recall_reproduces_and_fixes_last_night_live_incident(tmp_path) -> None:
    """完整复现 12-07 13:48 线上场景：验证时间表直查、精准起止时长、预召回防漂移与平台筛选。"""
    clock = _MutableClock(_ms(2026, 12, 7, 13, 50))
    cfg = MaiGOConfig(
        db_path=str(tmp_path / "incident_fix.sqlite3"),
        auth_token="test-token-time",
        synthesizer=SynthesizerConfig(auto_background=False),
        embedding=EmbeddingConfig(base_url="", model="", auto_index=False),
    )
    app = create_app(cfg, clock_ms=clock, embedding_client=_FakeEmbeddingClient())
    headers = {"Authorization": "Bearer test-token-time"}

    async with app.router.lifespan_context(app):
        ctx = app.state.maigo_ctx

        def _seed(conn: sqlite3.Connection) -> None:
            ep_repo = EpisodeRepo(clock_ms=clock)
            ev_repo = ExperienceEventRepo(clock_ms=clock)
            ch_repo = DailyChronicleRepo(clock_ms=clock)

            # 1. 上个月（11-14）带“昨晚”的干扰原话（此前被自动预召回误拉出来）
            ep_old = ep_repo.upsert_episode(
                conn,
                branch_id="amaidesu",
                external_episode_id="70",
                kind="live",
                title="2026-11-14 周六 21:42",
                platform="bilibili",
                save_id="save-main",
                visibility="public",
                started_at_ms=_ms(2026, 11, 14, 21, 42),
                ended_at_ms=_ms(2026, 11, 14, 23, 30),
                overview="在村庄附近铺路和挖矿。",
            )
            ep_repo.ingest_records(
                conn,
                [
                    NewEpisodeRecord(
                        idempotency_key="old-speech-1",
                        episode_id=ep_old.id,
                        branch_id="amaidesu",
                        record_type="speech",
                        actor_role="self",
                        visibility="public",
                        occurred_at_ms=_ms(2026, 11, 14, 21, 45),
                        save_id="save-main",
                        title="主播原话",
                        content="早啊各位，昨晚睡得香吗？",
                        verbatim="早啊各位，昨晚睡得香吗？",
                    )
                ],
            )

            # 2. 12-05 的 4 小时直播场次
            ep_05 = ep_repo.upsert_episode(
                conn,
                branch_id="amaidesu",
                external_episode_id="87",
                kind="live",
                title="搭建紫水晶拱门与灯柱",
                platform="bilibili",
                save_id="save-main",
                visibility="public",
                started_at_ms=_ms(2026, 12, 5, 18, 41),
                ended_at_ms=_ms(2026, 12, 5, 22, 46),
                overview="在游戏里挖紫水晶并在小窝门口建起拱门和灯柱。",
            )
            ep_repo.ingest_records(
                conn,
                [
                    NewEpisodeRecord(
                        idempotency_key="rec-05-star",
                        episode_id=ep_05.id,
                        branch_id="amaidesu",
                        record_type="work_doc",
                        actor_role="self",
                        visibility="public",
                        occurred_at_ms=_ms(2026, 12, 5, 21, 0),
                        save_id="save-main",
                        title="星砂采集笔记",
                        content="12月5日晚收集了 64 份星砂放进北仓库。",
                    )
                ],
            )

            # 3. 12-06 昨晚真实直播（跨零点：22:41 ~ 00:08，约 1 小时 27 分钟）与 1 分钟测试闪断（88）
            ep_repo.upsert_episode(
                conn,
                branch_id="amaidesu",
                external_episode_id="88",
                kind="live",
                title="2026-12-06 周日 22:33",
                platform="bilibili",
                save_id=None,
                visibility="public",
                started_at_ms=_ms(2026, 12, 6, 22, 33),
                ended_at_ms=_ms(2026, 12, 6, 22, 34),
                overview="",
            )
            ep_06 = ep_repo.upsert_episode(
                conn,
                branch_id="amaidesu",
                external_episode_id="89",
                kind="live",
                title="2026-12-06 周日 22:41",
                platform="bilibili",
                save_id="save-main",
                visibility="public",
                started_at_ms=_ms(2026, 12, 6, 22, 41),
                ended_at_ms=_ms(2026, 12, 7, 0, 8),
                overview="先搭好灌注机自动喂料，后半场在向日葵平原开垦番茄与小麦田。",
            )
            ep_repo.ingest_records(
                conn,
                [
                    NewEpisodeRecord(
                        idempotency_key="rec-06-star",
                        episode_id=ep_06.id,
                        branch_id="amaidesu",
                        record_type="work_doc",
                        actor_role="self",
                        visibility="public",
                        occurred_at_ms=_ms(2026, 12, 6, 23, 30),
                        save_id="save-main",
                        title="星砂农田记录",
                        content="12月6日深夜用星砂换了 16 根围栏。",
                    )
                ],
            )

            # 4. 12-06 下午群聊噪音与 12-06 深夜纪要
            ev_repo.ingest_batch(
                conn,
                [
                    NewExperienceEvent(
                        idempotency_key="qq-aft-06",
                        branch_id="maibot",
                        occurred_at_ms=_ms(2026, 12, 6, 15, 20),
                        kind="speech",
                        actor_role="self",
                        visibility="group",
                        summary="在群里聊了新模型文件，顺口说今晚直播来搬砖",
                        verbatim="那你今晚直播来给我搬砖",
                    ),
                    NewExperienceEvent(
                        idempotency_key="qq-aft-06-star",
                        branch_id="maibot",
                        occurred_at_ms=_ms(2026, 12, 6, 16, 10),
                        kind="speech",
                        actor_role="self",
                        visibility="group",
                        summary="在群里问星砂要怎么合风车",
                        verbatim="星砂在群里讨论过风车配方",
                    ),
                ],
            )
            ch_repo.upsert_slot(
                conn,
                day_key="2026-12-06",
                slot_key="afternoon",
                status="sealed",
                body="12月6日下午在群里聊了模型文件和风车配方。",
                public_body="12月6日下午在社群聊了新模型。",
                group_body="12月6日下午在群里聊了模型文件和风车配方。",
                source_event_ids=[],
                mood_tag="轻松",
            )
            ch_repo.upsert_slot(
                conn,
                day_key="2026-12-06",
                slot_key="late_night",
                status="sealed",
                body="12月6日深夜在游戏里搭了灌注机自动喂料，并去向日葵平原种地。",
                public_body="12月6日深夜搭好灌注机喂料系统并开垦了新田。",
                group_body="12月6日深夜搭好灌注机喂料系统并开垦了新田。",
                source_event_ids=[],
                mood_tag="充实",
            )

        await ctx.db.run(_seed)

        # 建立模拟向量，确认向量路同样遵守时间上下界与来源过滤
        all_records = await ctx.db.run(
            lambda c: c.execute("SELECT id, title, content FROM episode_records").fetchall()
        )
        await ctx.retrieval.index_items([("record", int(r["id"]), f"{r['title']} {r['content']}") for r in all_records])

        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            # 1. stable_brief 顶部给出日期基准，并直接列出昨晚客观直播起止时刻与时长
            ctx_resp = await client.get(
                "/api/v1/views/context",
                params={"branch_id": "maibot", "target_visibility": "group"},
                headers=headers,
            )
            assert ctx_resp.status_code == 200
            brief = ctx_resp.json()["stable_brief"] or ""
            assert "【当前日期基准】2026-12-07（周一）" in brief
            assert "2026-12-06 22:41～次日 00:08（约 1 小时 27 分钟）" in brief
            assert "2026-12-06 周日 22:33" not in brief  # 跳过无概览短闪断

            # 2. 原事故查询 1：query="昨晚直播", days=1 -> 精准命中昨晚跨零点场次 22:41~00:08，不混入下午群聊
            r_ln = await client.get(
                "/api/v1/views/recall",
                params={
                    "query": "昨晚直播",
                    "days": 1,
                    "limit": 3,
                    "target_visibility": "group",
                    "branch_id": "maibot",
                    "include_structured": "true",
                },
                headers=headers,
            )
            assert r_ln.status_code == 200
            j_ln = r_ln.json()
            assert j_ln["strong_hit"] is True
            assert "2026-12-06 22:41～次日 00:08（约 1 小时 27 分钟）" in j_ln["text"]
            assert "搬砖" not in j_ln["text"]
            assert "搭建紫水晶拱门" not in j_ln["text"]

            # 3. 原事故查询 2：自动预召回 query="？你昨晚从几点播到几点", high_confidence_only=true
            #    必须精准命中昨晚场次，绝不能召回 11-14 的“昨晚睡得香吗”
            r_pre = await client.get(
                "/api/v1/views/recall",
                params={
                    "query": "？你昨晚从几点播到几点",
                    "days": 0,
                    "limit": 4,
                    "target_visibility": "group",
                    "branch_id": "maibot",
                    "high_confidence_only": "true",
                    "include_structured": "true",
                },
                headers=headers,
            )
            assert r_pre.status_code == 200
            j_pre = r_pre.json()
            assert j_pre["strong_hit"] is True
            assert "2026-12-06 22:41～次日 00:08" in j_pre["text"]
            assert "2026-11-14" not in j_pre["text"]
            assert "睡得香吗" not in j_pre["text"]

            # 4. 自动预召回防灌水：普通闲聊含“今天”但无回忆/日程询问意图 -> 必须返回空
            r_chitchat = await client.get(
                "/api/v1/views/recall",
                params={
                    "query": "今天天气真冷啊哈哈",
                    "days": 0,
                    "target_visibility": "group",
                    "branch_id": "maibot",
                    "high_confidence_only": "true",
                    "include_structured": "true",
                },
                headers=headers,
            )
            assert r_chitchat.status_code == 200
            assert r_chitchat.json()["text"] == ""
            assert r_chitchat.json()["strong_hit"] is False

            # 5. 显式按日期翻看时间表（query 留空）：明天无排期显式声明未定档
            r_tmr = await client.get(
                "/api/v1/views/recall",
                params={"time_range": "tomorrow", "target_visibility": "group"},
                headers=headers,
            )
            assert r_tmr.status_code == 200
            assert "暂未排定具体日程或开播时间" in r_tmr.json()["text"]

            # 6. 显式按时间表 + 平台筛选：昨天下午 + QQ群（不含直播场次与深夜纪要）
            r_qq = await client.get(
                "/api/v1/views/recall",
                params={"time_range": "昨天下午", "source": "qq", "target_visibility": "group"},
                headers=headers,
            )
            assert r_qq.status_code == 200
            qq_txt = r_qq.json()["text"]
            assert "来源：QQ群" in qq_txt
            assert "风车配方" in qq_txt
            assert "22:41" not in qq_txt

            # 7. 主题 + 绝对时间窗 + 平台筛选（同时验证向量路严格遵守上下界）
            r_topic_05 = await client.get(
                "/api/v1/views/recall",
                params={
                    "query": "星砂",
                    "time_range": "2026-12-05",
                    "source": "minecraft",
                    "target_visibility": "group",
                },
                headers=headers,
            )
            assert r_topic_05.status_code == 200
            txt_05 = r_topic_05.json()["text"]
            assert "64 份星砂" in txt_05
            assert "16 根围栏" not in txt_05
            assert "在群里讨论过风车配方" not in txt_05

            # 8. 主题检索覆盖日内纪要（daily_chronicles）
            r_ch = await client.get(
                "/api/v1/views/recall",
                params={"query": "模型文件", "days": 7, "target_visibility": "group"},
                headers=headers,
            )
            assert r_ch.status_code == 200
            assert "12月6日下午" in r_ch.json()["text"]

            # 9. MCP maigo_recall_life 支持仅传 time_range="最近一场直播" 且不泄露参数原串到往来日志
            mcp_txt, is_err = await _dispatch_tool(
                ctx,
                name="maigo_recall_life",
                args={"time_range": "最近一场直播", "target_visibility": "group", "branch_id": "maibot"},
            )
            assert is_err is False
            assert "2026-12-06 22:41～次日 00:08" in mcp_txt

            # 10. 往来日志隐私核验：敏感标记作为 time_range/source 绝不落入 interaction_log
            secret_marker = "SECRET-TIME-TOKEN-991"
            await client.get(
                "/api/v1/views/recall",
                params={"query": "星砂", "time_range": secret_marker, "source": secret_marker},
                headers=headers,
            )
            await ctx.interactions.flush()
            entries = await ctx.db.run(
                lambda c: c.execute("SELECT summary, detail FROM interaction_log ORDER BY id DESC LIMIT 20").fetchall()
            )
            assert len(entries) >= 1
            for entry in entries:
                assert secret_marker not in str(entry["summary"])
                assert secret_marker not in str(entry["detail"])
