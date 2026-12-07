"""召回管线快照测试：冻结混合召回的排序、门控与文案行为，作为候选管线重构的行为基线。

覆盖场景：稀疏六路命中文案、语义向量稠密命中（含稠密路时间窗）、可见性隔离、空壳互动过滤、
同端回声抑制（普通召回降权 / 高置信预召回丢弃）、遗忘名单过滤、超长原件按词摘录与空结果文案。
断言粒度：文案逐字节一致、命中顺序一致、分数为精确浮点值（打分公式完全确定，可逐位复现）。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sqlite3
from typing import Dict, List, Optional, Sequence, Tuple

import pytest

from maigo.config import EmbeddingConfig
from maigo.core import HybridRecallService, IdentityService
from maigo.core.models import EpisodeRecordRow, ExperienceEventRow, NewEpisodeRecord, NewKnowledgeRelation, PersonaAnchorRow
from maigo.core.recall import (
    _CandidateItem,
    RecallResult,
    compute_candidate_score,
    is_strong_candidate,
    should_exclude_recall_item,
)
from maigo.storage import ActorRef, MaiGODatabase, NewExperienceEvent
from maigo.storage.repos import (
    EpisodeRepo,
    ExperienceEventRepo,
    KnowledgeGraphRepo,
    LifeArcRepo,
    PersonaAnchorRepo,
    PersonRepo,
)

_DAY_MS = 24 * 3600 * 1000


def _ms(year: int, month: int, day: int, hour: int, minute: int = 0) -> int:
    tz = timezone(timedelta(hours=8))
    return int(datetime(year, month, day, hour, minute, tzinfo=tz).timestamp() * 1000)


class _MutableClock:
    def __init__(self, initial_ms: int) -> None:
        self.now_ms = initial_ms

    def __call__(self) -> int:
        return self.now_ms


# 主题化确定性向量桩：按声明顺序命中第一个主题词表并映射到对应正交单位向量；
# 无主题词的文本映射到零向量（余弦恒为 0，永不参与稠密命中），从而把稠密召回控制成可预测的单主题命中
_THEME_VECTORS: tuple[tuple[tuple[str, ...], List[float]], ...] = (
    (("萨卡班", "甲鱼", "粘土", "史前", "小鱼"), [1.0, 0.0, 0.0, 0.0, 0.0]),
    (("寄养", "柯基", "托管"), [0.0, 1.0, 0.0, 0.0, 0.0]),
    (("蒲公英", "小狗", "汪星人"), [0.0, 0.0, 1.0, 0.0, 0.0]),
    (("琥珀", "温室", "暖棚", "花房"), [0.0, 0.0, 0.0, 1.0, 0.0]),
    (("灯塔", "海岸"), [0.0, 0.0, 0.0, 0.0, 1.0]),
)


class _ThemeEmbeddingClient:
    """快照专用向量客户端：同主题文本余弦恒为 1.0，跨主题恒为 0.0，保证稠密路结果确定。"""

    @property
    def model_name(self) -> str:
        return "theme-emb-snap"

    async def embed_texts(self, texts: Sequence[str]) -> Optional[List[List[float]]]:
        vecs: List[List[float]] = []
        for text in texts:
            vec = [0.0] * 5
            for keywords, theme_vec in _THEME_VECTORS:
                if any(k in text for k in keywords):
                    vec = list(theme_vec)
                    break
            vecs.append(vec)
        return vecs


@dataclass
class _Env:
    """单个测试专属的召回环境（独立临时库，互不影响）。"""

    db: MaiGODatabase
    clock: _MutableClock
    svc: HybridRecallService
    identity: IdentityService
    event_repo: ExperienceEventRepo
    ids: Dict[str, int]


async def _build_env(tmp_path: Path) -> _Env:
    clock = _MutableClock(_ms(2026, 11, 24, 19, 0))
    db = MaiGODatabase(tmp_path / "snapshot.sqlite3", clock_ms=clock)
    await db.initialize()
    identity = IdentityService(db, identity_salt="snapshot-salt", clock_ms=clock)
    event_repo = ExperienceEventRepo(clock_ms=clock)
    person_repo = PersonRepo(clock_ms=clock)
    arc_repo = LifeArcRepo(clock_ms=clock)
    anchor_repo = PersonaAnchorRepo(clock_ms=clock)
    episode_repo = EpisodeRepo(clock_ms=clock)
    knowledge_repo = KnowledgeGraphRepo(clock_ms=clock)

    now = clock.now_ms

    def _seed(conn: sqlite3.Connection) -> Dict[str, int]:
        ids: Dict[str, int] = {}
        # 绑定一个虚构外部账号，让脱敏名单非空（所有标识均为测试占位）
        p = person_repo.create_person(conn, display_name="老熟人甲")
        person_repo.bind_identity(conn, person_id=p.id, platform="bilibili", external_id="20002")

        ing = event_repo.ingest_batch(
            conn,
            [
                NewExperienceEvent(
                    idempotency_key="ev-clay-fish",
                    branch_id="bilibili_ops",
                    occurred_at_ms=_ms(2026, 11, 24, 15, 0),
                    kind="browsed",
                    actor_role="self",
                    visibility="public",
                    actors=[ActorRef(platform="bilibili", external_id="20002", display_name="甲B站")],
                    summary="下午刷到用粘土捏萨卡班甲鱼的视频",
                    verbatim="呆呆的太像了",
                ),
                NewExperienceEvent(
                    idempotency_key="ev-secret-checkup",
                    branch_id="maibot",
                    occurred_at_ms=_ms(2026, 11, 24, 16, 0),
                    kind="interaction",
                    actor_role="peer",
                    visibility="private",
                    actors=[ActorRef(platform="qq", external_id="10001")],
                    summary="私聊悄悄说起周末去体检的保密安排",
                ),
                NewExperienceEvent(
                    idempotency_key="ev-hollow-greet",
                    branch_id="amaidesu",
                    occurred_at_ms=_ms(2026, 11, 24, 17, 0),
                    kind="interaction",
                    actor_role="peer",
                    visibility="public",
                    actors=[],
                    summary="发生游戏互动（greet）",
                ),
                NewExperienceEvent(
                    idempotency_key="ev-party-game",
                    branch_id="amaidesu",
                    occurred_at_ms=_ms(2026, 11, 24, 17, 30),
                    kind="speech",
                    actor_role="self",
                    visibility="public",
                    actors=[],
                    summary="直播里玩完了画图游戏互动环节",
                ),
                NewExperienceEvent(
                    idempotency_key="ev-echo-replay",
                    branch_id="maibot",
                    occurred_at_ms=_ms(2026, 11, 24, 18, 0),
                    kind="speech",
                    actor_role="self",
                    visibility="group",
                    actors=[],
                    summary="在群里回应蒲公英小狗我好像有点印象",
                    verbatim="蒲公英小狗我好像有点印象但记不清了",
                ),
                NewExperienceEvent(
                    idempotency_key="ev-forgotten-friend",
                    branch_id="amaidesu",
                    occurred_at_ms=_ms(2026, 11, 24, 14, 0),
                    kind="interaction",
                    actor_role="self",
                    visibility="public",
                    actors=[ActorRef(platform="qq", external_id="10086", display_name="搭档丙")],
                    summary="和搭档丙一起照顾蒲公英小狗",
                ),
                NewExperienceEvent(
                    idempotency_key="ev-old-basalt",
                    branch_id="bilibili_ops",
                    occurred_at_ms=now - 100 * _DAY_MS,
                    kind="browsed",
                    actor_role="self",
                    visibility="public",
                    actors=[],
                    summary="翻出了玄武岩砖块的建造视频",
                ),
            ],
        )
        ids["ev_fish"] = ing.inserted_ids[0]
        ids["ev_private"] = ing.inserted_ids[1]
        ids["ev_hollow"] = ing.inserted_ids[2]
        ids["ev_game_ref"] = ing.inserted_ids[3]
        ids["ev_echo"] = ing.inserted_ids[4]
        ids["ev_forgotten"] = ing.inserted_ids[5]
        ids["ev_old"] = ing.inserted_ids[6]

        arc = arc_repo.upsert_or_create(
            conn,
            title="海岸灯塔工程",
            summary="连续两天都在海岸边修灯塔",
            public_summary="连续两天都在海岸边修灯塔",
            source_event_ids=[],
            last_event_at_ms=now - 3 * _DAY_MS,
        )
        ids["arc1"] = arc.id

        # 第二条主线专用于冻结稠密路时间窗：稀疏路对主线不设时间窗，稠密路对“仅由向量命中”的主线设窗
        arc2 = arc_repo.upsert_or_create(
            conn,
            title="汪星人寄养日志",
            summary="帮邻居临时照看两只柯基",
            public_summary="帮邻居临时照看两只柯基",
            source_event_ids=[],
            last_event_at_ms=now - 3 * _DAY_MS,
        )
        ids["arc2"] = arc2.id

        anc_active = anchor_repo.create(
            conn,
            anchor_type="promise",
            content="下次直播要点亮海岸灯塔",
            verbatim="下次直播一定点亮灯塔",
            source_event_id=None,
            branch_id="amaidesu",
            visibility="public",
        )
        ids["anc_active"] = anc_active.id
        anc_void = anchor_repo.create(
            conn,
            anchor_type="promise",
            content="约定把火漆印章工坊挪到周六下午",
            verbatim="那就这么定了",
            source_event_id=None,
            branch_id="maibot",
            visibility="public",
            status="void",
        )
        ids["anc_void"] = anc_void.id

        ep1 = episode_repo.upsert_episode(
            conn,
            branch_id="amaidesu",
            external_episode_id="ep-ruins-001",
            kind="live",
            title="远古遗迹巡礼场",
            platform="bilibili",
            visibility="public",
            started_at_ms=_ms(2026, 11, 20, 20, 0),
            ended_at_ms=_ms(2026, 11, 20, 23, 0),
            overview="那晚一起探索了远古遗迹巡礼的洞窟",
        )
        ids["ep1"] = ep1.id

        rec_ing = episode_repo.ingest_records(
            conn,
            [
                NewEpisodeRecord(
                    idempotency_key="rec-dog-speech",
                    episode_id=ep1.id,
                    branch_id="amaidesu",
                    record_type="speech",
                    actor_role="self",
                    visibility="public",
                    occurred_at_ms=_ms(2026, 11, 20, 21, 0),
                    title="主播原话",
                    content="这只蒲公英小狗是直播间观众起的名",
                    verbatim="就叫它蒲公英小狗吧",
                ),
                NewEpisodeRecord(
                    idempotency_key="rec-noisy-sign",
                    episode_id=ep1.id,
                    branch_id="amaidesu",
                    record_type="game_event",
                    actor_role="self",
                    visibility="public",
                    occurred_at_ms=_ms(2026, 11, 20, 21, 30),
                    title="minecraft:place_near",
                    content="在营地门口放置了橡木指示牌",
                ),
                NewEpisodeRecord(
                    idempotency_key="rec-long-workdoc",
                    episode_id=None,
                    branch_id="amaidesu",
                    record_type="work_doc",
                    actor_role="self",
                    visibility="public",
                    occurred_at_ms=_ms(2026, 11, 23, 22, 0),
                    title="存档工作笔记（测试档）",
                    content=(
                        ("前置红石产线与采矿坐标记录。" * 40)
                        + "营地东边新建的琥珀温室由女仆协助看护。"
                        + ("后续储备清单与备忘条目。" * 40)
                    ),
                ),
            ],
        )
        ids["rec_speech"] = rec_ing.inserted_ids[0]
        ids["rec_noisy"] = rec_ing.inserted_ids[1]
        ids["rec_doc"] = rec_ing.inserted_ids[2]

        subject = knowledge_repo.upsert_entity(
            conn, entity_type="creature", canonical_key="creature:xiaobai-001", name="小白", visibility="public"
        )
        rel_id, _created = knowledge_repo.upsert_relation(
            conn,
            NewKnowledgeRelation(
                idempotency_key="rel-dog-fact",
                branch_id="amaidesu",
                subject_entity_id=subject.id,
                predicate="adopts",
                fact_text="小白在营地收养了一只名叫蒲公英的小狗",
                visibility="public",
                occurred_at_ms=_ms(2026, 11, 20, 22, 0),
                episode_id=ep1.id,
                quote="蒲公英小狗最听话了",
            ),
        )
        ids["rel1"] = rel_id
        return ids

    ids = await db.run(_seed)

    svc = HybridRecallService(
        db,
        identity=identity,
        embedding_config=EmbeddingConfig(model="theme-emb-snap"),
        embedding_client=_ThemeEmbeddingClient(),
        clock_ms=clock,
    )
    saved = await svc.index_items(
        [
            ("event", ids["ev_fish"], "下午刷到用粘土捏萨卡班甲鱼的视频"),
            ("event", ids["ev_private"], "私聊悄悄说起周末去体检的保密安排"),
            ("event", ids["ev_game_ref"], "直播里玩完了画图游戏互动环节"),
            ("event", ids["ev_old"], "翻出了玄武岩砖块的建造视频"),
            ("record", ids["rec_speech"], "主播原话：这只蒲公英小狗是直播间观众起的名"),
            ("record", ids["rec_doc"], "存档工作笔记（测试档） 前置红石产线与采矿坐标记录。营地东边新建的琥珀温室由女仆协助看护"),
            ("anchor", ids["anc_active"], "下次直播要点亮海岸灯塔"),
            ("arc", ids["arc1"], "海岸灯塔工程 连续两天都在海岸边修灯塔"),
            ("arc", ids["arc2"], "汪星人寄养日志"),
        ]
    )
    assert saved == 9
    return _Env(db=db, clock=clock, svc=svc, identity=identity, event_repo=event_repo, ids=ids)


def _hit_signatures(result: RecallResult) -> List[Tuple[str, int, float, int, bool]]:
    """把命中列表压成可全等比较的元组序列（类型、主键、精确分值、发生时间、强命中标记）。"""
    return [(h.item_type, h.item_id, h.score, h.occurred_at_ms, h.strong_hit) for h in result.hits]


def _assert_hits(result: RecallResult, expected: List[Tuple[str, int, float, int, bool]]) -> None:
    assert _hit_signatures(result) == expected


# 超长存档笔记的期望摘录：期望值按当前实现冻结——摘录窗口取首个命中词“琥珀温室”前后共 320 字，
# 重复片段用乘法书写以便阅读，但拼接结果与真实输出逐字节全等
_DOC_HEAD_UNIT = "前置红石产线与采矿坐标记录。"
_DOC_TAIL_UNIT = "后续储备清单与备忘条目。"
_EXPECTED_DOC_TEXT = (
    "[2026-11-23 22:00 · 直播间 · 存档笔记] 存档工作笔记（测试档）："
    "…。"
    + _DOC_HEAD_UNIT * 7
    + "营地东边新建的琥珀温室由女仆协助看护。"
    + _DOC_TAIL_UNIT * 16
    + "后续储备清单与备…"
)


async def test_snapshot_sparse_hits_texts_and_time_window(tmp_path: Path) -> None:
    """稀疏路命中文案逐字节冻结，并冻结事件时间窗（days 参数）行为。"""
    env = await _build_env(tmp_path)
    svc = env.svc
    ids = env.ids

    # 1. L1 事件稀疏命中：带绝对日期时刻与 B 站来源锚点 + 原话引用
    r_fish = await svc.recall_structured("萨卡班", days=0, limit=5)
    assert r_fish.text == "[2026-11-24 15:00 · B站] 下午刷到用粘土捏萨卡班甲鱼的视频 原话：「呆呆的太像了」"
    _assert_hits(
        r_fish,
        [("event", ids["ev_fish"], 0.037600472276463376, _ms(2026, 11, 24, 15, 0), True)],
    )
    assert r_fish.strong_hit is True

    # 2. L0 场次概览命中：带精确起止时刻与时长
    r_ep = await svc.recall_structured("远古遗迹巡礼", days=0, limit=5)
    assert r_ep.text == "[2026-11-20 20:00～23:00（约 3 小时） · 场次《远古遗迹巡礼场》] 那晚一起探索了远古遗迹巡礼的洞窟"
    _assert_hits(r_ep, [("episode", ids["ep1"], 0.02773616402003167, _ms(2026, 11, 20, 23, 0), True)])

    # 3. 低价值游戏位置移动日志（minecraft:place_near 噪音类型降权至 0.75）
    r_sign = await svc.recall_structured("指示牌", days=0, limit=5)
    assert (
        r_sign.text
        == "[2026-11-20 21:30 · 直播《远古遗迹巡礼场》 · 游戏记录] minecraft:place_near：在营地门口放置了橡木指示牌"
    )
    _assert_hits(r_sign, [("record", ids["rec_noisy"], 0.01154543073543325, _ms(2026, 11, 20, 21, 30), True)])

    # 4. 锚点与持续主线同时命中：锚点在前（双路命加分），主线分数含 3 天温和时间衰减
    r_lighthouse0 = await svc.recall_structured("灯塔", days=0, limit=5)
    assert r_lighthouse0.text == (
        f"[锚点#{ids['anc_active']}·进行中·2026-11-24] 下次直播要点亮海岸灯塔（出自直播间）\n"
        "[持续主线·海岸灯塔工程] 连续两天都在海岸边修灯塔"
    )
    expected_lighthouse = [
        ("anchor", ids["anc_active"], 0.03577472236911688, _ms(2026, 11, 24, 19, 0), True),
        ("arc", ids["arc1"], 0.035619853441112036, _ms(2026, 11, 24, 19, 0) - 3 * _DAY_MS, True),
    ]
    _assert_hits(r_lighthouse0, expected_lighthouse)

    # days=1 时主线已超出事件时间窗，但它经由稀疏路入池、稠密路只做并池不二次过滤 → 结果必须与 days=0 完全一致
    r_lighthouse1 = await svc.recall_structured("灯塔", days=1, limit=5)
    assert r_lighthouse1.text == r_lighthouse0.text
    _assert_hits(r_lighthouse1, expected_lighthouse)

    # 5. 事件时间窗：100 天前的记录在 days=7 下不可召回，days=0 下可召回
    r_old7 = await svc.recall_structured("玄武岩砖块", days=7, limit=5)
    assert r_old7.text == ""
    assert r_old7.hits == []
    assert r_old7.strong_hit is False
    r_old0 = await svc.recall_structured("玄武岩砖块", days=0, limit=5)
    assert r_old0.text == "[2026-08-16 19:00 · B站] 翻出了玄武岩砖块的建造视频"
    _assert_hits(
        r_old0,
        [("event", ids["ev_old"], 0.010604508196721308, _ms(2026, 11, 24, 19, 0) - 100 * _DAY_MS, True)],
    )
    await env.db.close()


async def test_snapshot_dense_semantic_hits_and_window(tmp_path: Path) -> None:
    """纯语义向量命中（稀疏零命中）与稠密路时间窗行为冻结。"""
    env = await _build_env(tmp_path)
    svc = env.svc
    ids = env.ids

    # 1. 措辞完全不同（史前小鱼）→ 稀疏 0 命中，仅靠语义向量捞回事件：分数只含稠密秩贡献
    r_fish = await svc.recall_structured("那个史前小鱼是啥", days=0, limit=5)
    assert r_fish.text == "[2026-11-24 15:00 · B站] 下午刷到用粘土捏萨卡班甲鱼的视频 原话：「呆呆的太像了」"
    _assert_hits(
        r_fish,
        [("event", ids["ev_fish"], 0.018800236138231688, _ms(2026, 11, 24, 15, 0), True)],
    )
    assert r_fish.strong_hit is True

    # 2. 稠密路按主键重新取数的原件（记录）：稀疏 0 命中、仅向量命中
    r_dog = await svc.recall_structured("汪星人是谁呀", days=0, limit=5)
    assert (
        r_dog.text
        == "[2026-11-20 21:00 · 直播《远古遗迹巡礼场》 · 原话] 主播原话：这只蒲公英小狗是直播间观众起的名 原话：「就叫它蒲公英小狗吧」"
    )
    _assert_hits(r_dog, [("record", ids["rec_speech"], 0.014619445572488085, _ms(2026, 11, 20, 21, 0), True)])

    # 3. 仅由向量命中的主线（托管措辞与主线文本无稀疏重合）：days=0 可召回
    r_arc0 = await svc.recall_structured("托管", days=0, limit=5)
    assert r_arc0.text == "[持续主线·汪星人寄养日志] 帮邻居临时照看两只柯基"
    _assert_hits(
        r_arc0,
        [("arc", ids["arc2"], 0.01795472287275566, _ms(2026, 11, 24, 19, 0) - 3 * _DAY_MS, True)],
    )

    # 4. days=1 时该主线超出稠密路时间窗 → 稠密独有条目被过滤，整条召回为空（冻结稀疏/稠密时间窗差异）
    r_arc1 = await svc.recall_structured("托管", days=1, limit=5)
    assert r_arc1.text == ""
    assert r_arc1.hits == []
    assert r_arc1.strong_hit is False

    # 5. 与任何向量主题都正交的闲聊在 high_confidence_only 下必须空手而回
    r_noise = await svc.recall_structured("今天晚饭吃啥呀", days=0, limit=5, high_confidence_only=True)
    assert r_noise.text == ""
    assert r_noise.hits == []
    assert r_noise.strong_hit is False
    await env.db.close()


async def test_snapshot_visibility_isolation(tmp_path: Path) -> None:
    """private 记录绝不进入 public 视图；private 视角可召回且文案带私聊出处。"""
    env = await _build_env(tmp_path)
    svc = env.svc
    ids = env.ids

    r_pub = await svc.recall_structured("体检秘密如何", days=0, limit=5, target_visibility="public")
    assert r_pub.text == ""
    assert r_pub.hits == []
    assert r_pub.strong_hit is False
    # 空结果时 recall() 的兜底文案（days=0 分支）逐字节冻结
    assert await svc.recall("体检秘密如何", days=0, target_visibility="public") == "没有找到与「体检秘密如何」相关的跨端记录。"

    r_priv = await svc.recall_structured("体检秘密如何", days=0, limit=5, target_visibility="private")
    assert r_priv.text == "[2026-11-24 16:00 · 私聊] 私聊悄悄说起周末去体检的保密安排"
    # 冻结一个“非强命中”样本：实词仅擦边命中 1 个且不满足短查询强命中条件
    _assert_hits(
        r_priv,
        [("event", ids["ev_private"], 0.016359360621655702, _ms(2026, 11, 24, 16, 0), False)],
    )
    assert r_priv.strong_hit is False
    await env.db.close()


async def test_snapshot_hollow_echo_and_forgotten_filters(tmp_path: Path) -> None:
    """空壳互动过滤、同端回声抑制（降权与高置信丢弃）与遗忘名单过滤逐项冻结。"""
    env = await _build_env(tmp_path)
    svc = env.svc
    ids = env.ids

    # 1. 空壳 greet 互动被过滤：同查询只留下有实际内容的发言
    r_game = await svc.recall_structured("游戏互动", days=0, limit=5)
    assert r_game.text == "[2026-11-24 17:30 · 直播间] 直播里玩完了画图游戏互动环节"
    _assert_hits(r_game, [("event", ids["ev_game_ref"], 0.028249262209788302, _ms(2026, 11, 24, 17, 30), True)])
    assert "发生游戏互动" not in r_game.text

    # 2. 普通召回 + 同端（maibot）回声发言：保留但大幅降权（0.30 系数反映在精确分值上）
    r_echo = await svc.recall_structured("蒲公英", days=0, limit=5, exclude_branch="maibot")
    assert r_echo.text == (
        "[2026-11-20 21:00 · 直播《远古遗迹巡礼场》 · 原话] 主播原话：这只蒲公英小狗是直播间观众起的名 原话：「就叫它蒲公英小狗吧」\n"
        "[关系·2026-11-20 · 《远古遗迹巡礼场》] 小白在营地收养了一只名叫蒲公英的小狗\n"
        "[2026-11-24 14:00 · 直播间] 和搭档丙一起照顾蒲公英小狗\n"
        "[2026-11-24 18:00 · 群聊] 在群里回应蒲公英小狗我好像有点印象 原话：「蒲公英小狗我好像有点印象但记不清了」"
    )
    _assert_hits(
        r_echo,
        [
            ("record", ids["rec_speech"], 0.02923889114497617, _ms(2026, 11, 20, 21, 0), True),
            ("relation", ids["rel1"], 0.02045325421374913, _ms(2026, 11, 20, 22, 0), True),
            ("event", ids["ev_forgotten"], 0.017906574394463665, _ms(2026, 11, 24, 14, 0), True),
            # 回声发言排在最末且分值被 0.30 系数压低（未降权的同量级条目约为 0.0182）
            ("event", ids["ev_echo"], 0.0054723902052146315, _ms(2026, 11, 24, 18, 0), True),
        ],
    )

    # 3. 高置信预召回：同端发言被整条丢弃，其余强命中保留；被丢弃条目不再占用稀疏秩（后续条目分值随之变化）
    r_high = await svc.recall_structured("蒲公英", days=0, limit=5, exclude_branch="maibot", high_confidence_only=True)
    assert r_high.text == (
        "[2026-11-20 21:00 · 直播《远古遗迹巡礼场》 · 原话] 主播原话：这只蒲公英小狗是直播间观众起的名 原话：「就叫它蒲公英小狗吧」\n"
        "[关系·2026-11-20 · 《远古遗迹巡礼场》] 小白在营地收养了一只名叫蒲公英的小狗\n"
        "[2026-11-24 14:00 · 直播间] 和搭档丙一起照顾蒲公英小狗"
    )
    assert "我好像有点印象" not in r_high.text
    _assert_hits(
        r_high,
        [
            ("record", ids["rec_speech"], 0.02923889114497617, _ms(2026, 11, 20, 21, 0), True),
            ("relation", ids["rel1"], 0.02045325421374913, _ms(2026, 11, 20, 22, 0), True),
            ("event", ids["ev_forgotten"], 0.018190805734058325, _ms(2026, 11, 24, 14, 0), True),
        ],
    )
    assert r_high.strong_hit is True

    # 4. 遗忘名单：执行遗忘后新上报的同账号事件必须被过滤；旧事件因账号已被抹名脱敏而保留原文案
    await env.identity.forget_identity(platform="qq", external_id="10086")
    ing = await env.db.run(
        lambda conn: env.event_repo.ingest_batch(
            conn,
            [
                NewExperienceEvent(
                    idempotency_key="ev-after-forget",
                    branch_id="amaidesu",
                    occurred_at_ms=env.clock.now_ms - _DAY_MS,
                    kind="interaction",
                    actor_role="self",
                    visibility="public",
                    actors=[ActorRef(platform="qq", external_id="10086", display_name="搭档丙")],
                    summary="和搭档丙再次约好带蒲公英小狗出门散步",
                ),
            ],
        )
    )
    new_event_id = ing.inserted_ids[0]
    r_after = await svc.recall_structured("蒲公英", days=0, limit=5, exclude_branch="maibot")
    assert r_after.text == r_echo.text
    _assert_hits(r_after, _hit_signatures(r_echo))
    assert all(h.item_id != new_event_id for h in r_after.hits)
    await env.db.close()


async def test_snapshot_long_excerpt_and_void_anchor(tmp_path: Path) -> None:
    """超长原件按首个命中词窗口摘录（逐字节冻结），已作废锚点不可召回。"""
    env = await _build_env(tmp_path)
    svc = env.svc
    ids = env.ids

    r_doc = await svc.recall_structured("琥珀温室", days=0, limit=2)
    assert r_doc.text == _EXPECTED_DOC_TEXT
    assert len(r_doc.text) < 420
    _assert_hits(r_doc, [("record", ids["rec_doc"], 0.0702864644696536, _ms(2026, 11, 23, 22, 0), True)])
    assert r_doc.strong_hit is True

    # 已作废（void）锚点被过滤：唯一候选被剔除后整条为空，recall() 走 days=0 兜底文案
    r_void = await svc.recall_structured("火漆印章工坊", days=0, limit=5)
    assert r_void.text == ""
    assert r_void.hits == []
    assert await svc.recall("火漆印章工坊", days=0) == "没有找到与「火漆印章工坊」相关的跨端记录。"

    # 无限天数下的无结果兜底文案
    assert await svc.recall("今天晚饭吃啥呀", days=0) == "没有找到与「今天晚饭吃啥呀」相关的跨端记录。"
    assert await svc.recall("玄武岩砖块", days=7) == "最近 7 天里没有找到与「玄武岩砖块」相关的跨端记录。"
    await env.db.close()


def _make_event_row(**overrides: object) -> ExperienceEventRow:
    """构造未落库的事件行对象，供共用排除函数的规则级单测直接传参。"""
    fields: dict = dict(
        id=1,
        idempotency_key="row-event-x",
        branch_id="maibot",
        occurred_at_ms=_ms(2026, 11, 24, 12, 0),
        ingested_at_ms=_ms(2026, 11, 24, 12, 0),
        kind="speech",
        actor_role="self",
        visibility="group",
        context_scope="",
        actors=[],
        summary="普通发言内容",
        verbatim="",
        reaction="",
        save_id=None,
        metadata={},
    )
    fields.update(overrides)
    return ExperienceEventRow(**fields)


def _make_record_row(**overrides: object) -> EpisodeRecordRow:
    """构造未落库的原件行对象，供共用排除函数的规则级单测直接传参。"""
    fields: dict = dict(
        id=1,
        idempotency_key="row-record-x",
        episode_id=None,
        branch_id="amaidesu",
        record_type="speech",
        actor_role="self",
        visibility="public",
        occurred_at_ms=_ms(2026, 11, 20, 21, 0),
        save_id=None,
        title="标题",
        content="内容",
        verbatim="",
        metadata={},
        ingested_at_ms=_ms(2026, 11, 20, 21, 0),
    )
    fields.update(overrides)
    return EpisodeRecordRow(**fields)


def _make_anchor_row(**overrides: object) -> PersonaAnchorRow:
    """构造未落库的锚点行对象，供共用排除函数的规则级单测直接传参。"""
    fields: dict = dict(
        id=1,
        anchor_type="promise",
        content="内容",
        verbatim="原话",
        source_event_id=None,
        branch_id="maibot",
        visibility="public",
        save_id=None,
        target_person_id=None,
        status="open",
        note="",
        created_at_ms=_ms(2026, 11, 24, 12, 0),
        updated_at_ms=_ms(2026, 11, 24, 12, 0),
    )
    fields.update(overrides)
    return PersonaAnchorRow(**fields)


async def test_should_exclude_recall_item_rules(tmp_path: Path) -> None:
    """共用排除函数逐条规则单测：两路召回共用的排除判断不再依赖端到端行为间接验证。"""
    env = await _build_env(tmp_path)
    echo_maibot = dict(echo_branch="maibot", high_confidence_only=False)
    echo_maibot_high = dict(echo_branch="maibot", high_confidence_only=True)

    # 1. 遗忘请求事件：无论回声参数如何都整条排除
    forget_ev = _make_event_row(kind="forget_request", summary="要求忘记某段经历")
    assert await env.db.run(lambda conn: should_exclude_recall_item(conn, env.identity, forget_ev, item_type="event", **echo_maibot)) == (True, False)

    # 2. 空壳互动（无原话无感想、摘要为纯互动模板）排除；补上原话后不再空壳
    hollow_ev = _make_event_row(kind="interaction", actor_role="peer", summary="发生游戏互动（greet）")
    assert await env.db.run(lambda conn: should_exclude_recall_item(conn, env.identity, hollow_ev, item_type="event", **echo_maibot)) == (True, False)
    verbal_ev = _make_event_row(kind="interaction", actor_role="peer", summary="发生游戏互动（greet）", verbatim="你好呀")
    assert await env.db.run(lambda conn: should_exclude_recall_item(conn, env.identity, verbal_ev, item_type="event", **echo_maibot)) == (False, False)

    # 3. 命中遗忘名单账号的事件排除（遗忘后新上报的场景）
    await env.identity.forget_identity(platform="qq", external_id="10099")
    forgotten_ev = _make_event_row(kind="interaction", actors=[ActorRef(platform="qq", external_id="10099")])
    assert await env.db.run(lambda conn: should_exclude_recall_item(conn, env.identity, forgotten_ev, item_type="event", **echo_maibot)) == (True, False)

    # 4. 已作废锚点排除；生效中锚点不排除
    assert await env.db.run(lambda conn: should_exclude_recall_item(conn, env.identity, _make_anchor_row(status="void"), item_type="anchor", **echo_maibot)) == (True, False)
    assert await env.db.run(lambda conn: should_exclude_recall_item(conn, env.identity, _make_anchor_row(status="open"), item_type="anchor", **echo_maibot)) == (False, False)

    # 5. 同端历史发言：普通召回不排除但返回回声标记（供降权），高置信预召回整条排除
    echo_ev = _make_event_row(kind="speech", branch_id="maibot")
    assert await env.db.run(lambda conn: should_exclude_recall_item(conn, env.identity, echo_ev, item_type="event", **echo_maibot)) == (False, True)
    assert await env.db.run(lambda conn: should_exclude_recall_item(conn, env.identity, echo_ev, item_type="event", **echo_maibot_high)) == (True, True)
    other_ev = _make_event_row(kind="speech", branch_id="amaidesu")
    assert await env.db.run(lambda conn: should_exclude_recall_item(conn, env.identity, other_ev, item_type="event", **echo_maibot_high)) == (False, False)

    # 6. 同端“原话”记录只在高置信预召回下排除；普通召回不排除也不降权（原件记录无回声降权规则）
    echo_rec = _make_record_row(record_type="speech", branch_id="maibot")
    assert await env.db.run(lambda conn: should_exclude_recall_item(conn, env.identity, echo_rec, item_type="record", **echo_maibot)) == (False, True)
    assert await env.db.run(lambda conn: should_exclude_recall_item(conn, env.identity, echo_rec, item_type="record", **echo_maibot_high)) == (True, True)
    game_rec = _make_record_row(record_type="game_event", branch_id="maibot")
    assert await env.db.run(lambda conn: should_exclude_recall_item(conn, env.identity, game_rec, item_type="record", **echo_maibot_high)) == (False, False)
    await env.db.close()


def _make_candidate(**overrides: object) -> _CandidateItem:
    """构造候选对象，供强命中门控与打分公式的纯函数单测直接传参。"""
    fields: dict = dict(
        key=("event", 1),
        text="文案",
        raw_text="原文",
        occurred_at_ms=0,
        weight=1.0,
        sparse_rank=None,
        dense_rank=None,
        cosine_score=0.0,
        term_hits=0,
    )
    fields.update(overrides)
    return _CandidateItem(**fields)  # type: ignore[arg-type]


def test_is_strong_candidate_thresholds() -> None:
    """强命中门控逐条路径单测：阈值 0.56/0.68 与实词重合、短查询规则的边界行为冻结。"""
    # 纯语义跨词命中：余弦达到 0.68 即强命中（含边界值）
    assert is_strong_candidate(_make_candidate(cosine_score=0.68), query_term_count=9) is True
    assert is_strong_candidate(_make_candidate(cosine_score=0.67), query_term_count=9) is False
    # 有实词重合的语义命中：0.56 门槛 + 至少 1 个实词
    assert is_strong_candidate(_make_candidate(cosine_score=0.56, term_hits=1), query_term_count=9) is True
    assert is_strong_candidate(_make_candidate(cosine_score=0.56, term_hits=0), query_term_count=9) is False
    assert is_strong_candidate(_make_candidate(cosine_score=0.55, term_hits=1), query_term_count=9) is False
    # 与向量无关：实词重合达到 2 个即强命中
    assert is_strong_candidate(_make_candidate(cosine_score=0.0, term_hits=2), query_term_count=9) is True
    assert is_strong_candidate(_make_candidate(cosine_score=0.0, term_hits=1), query_term_count=9) is False
    # 短查询（不超过 2 个检索词）下稀疏命中 + 1 个实词也算强命中；长查询不适用该规则
    assert is_strong_candidate(_make_candidate(sparse_rank=0, term_hits=1), query_term_count=2) is True
    assert is_strong_candidate(_make_candidate(sparse_rank=0, term_hits=1), query_term_count=3) is False


def test_compute_candidate_score_formula() -> None:
    """打分公式单测：RRF 融合、实词重合加成与时间衰减的闭式期望值逐项核对。"""
    now = 1_795_518_000_000
    day_ms = 24 * 3600 * 1000
    rrf_first = 1.0 / (60.0 + 1.0)

    # 仅稀疏第 0 名：RRF = 1/(60+0+1)，发生时刻等于当前时刻时无衰减
    assert compute_candidate_score(_make_candidate(sparse_rank=0, occurred_at_ms=now), now_ms=now) == pytest.approx(rrf_first)
    # 仅稠密第 4 名：RRF = 1/(60+4+1)
    assert compute_candidate_score(_make_candidate(dense_rank=4, occurred_at_ms=now), now_ms=now) == pytest.approx(1.0 / 65.0)
    # 双路同时命中：两个秩的贡献相加
    assert compute_candidate_score(_make_candidate(sparse_rank=0, dense_rank=0, occurred_at_ms=now), now_ms=now) == pytest.approx(2.0 * rrf_first)
    # 实词重合达到 2 个起加成：0.12*5 与上限 0.5 取小 → 乘 1.5
    assert (
        compute_candidate_score(_make_candidate(sparse_rank=0, dense_rank=0, term_hits=5, occurred_at_ms=now), now_ms=now)
        == pytest.approx(2.0 * rrf_first * 1.5)
    )
    # 时间衰减：60 天前发生（半衰期 60 天）→ 衰减为一半
    assert (
        compute_candidate_score(_make_candidate(sparse_rank=0, occurred_at_ms=now - 60 * day_ms), now_ms=now)
        == pytest.approx(rrf_first * 0.5)
    )
    # 权重与衰减同时生效；未来时刻的年龄被截断为 0（不产生增益）
    assert (
        compute_candidate_score(_make_candidate(sparse_rank=0, occurred_at_ms=now - 60 * day_ms, weight=1.35), now_ms=now)
        == pytest.approx(rrf_first * 0.5 * 1.35)
    )
    assert (
        compute_candidate_score(_make_candidate(sparse_rank=0, occurred_at_ms=now + day_ms), now_ms=now)
        == pytest.approx(rrf_first)
    )
