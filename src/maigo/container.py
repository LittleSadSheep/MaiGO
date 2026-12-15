"""应用依赖容器、仓储装配与内部变更通知广播器。"""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Optional, Set

from maigo.config import MaiGOConfig
from maigo.core import (
    BackgroundSynthesizer,
    ChronicleSynthesizer,
    EmbeddingClient,
    HybridRecallService,
    IdentityService,
    MaintenanceService,
    ViewProjector,
)
from maigo.core.board import BoardService
from maigo.core.commands import BranchCommandHub
from maigo.core.ingest import EventIngestService
from maigo.core.interactions import InteractionLog
from maigo.core.interests import InterestEngine
from maigo.core.sessions import SessionUseCases
from maigo.core.digest_rules import SynthesisLLMClient
from maigo.runtime import ClockMs, get_logger, now_ms
from maigo.storage import DurableMediaStore, MaiGODatabase, TempMediaStore
from maigo.storage.repos import (
    BoardRepo,
    DailyChronicleRepo,
    EmbeddingRepo,
    EpisodeRepo,
    ExperienceEventRepo,
    InterestProfileRepo,
    KnowledgeGraphRepo,
    LifeArcRepo,
    PersonaAnchorRepo,
    PersonRepo,
    ScheduleRepo,
    SessionRepo,
    SessionSignalRepo,
    TopicSeedRepo,
)

logger = get_logger("container")


class NotificationBroker:
    """轻量 SSE 事件广播中心：向连接中的订阅端实时推送稳定背景或在线状态变更。"""

    def __init__(self) -> None:
        self._subscribers: Set[asyncio.Queue[str]] = set()

    def subscribe(self) -> asyncio.Queue[str]:
        queue: asyncio.Queue[str] = asyncio.Queue(maxsize=64)
        self._subscribers.add(queue)
        return queue

    def unsubscribe(self, queue: asyncio.Queue[str]) -> None:
        self._subscribers.discard(queue)

    def publish(self, event_type: str, data: Dict[str, Any]) -> None:
        """非阻塞向所有在线订阅队列投入 SSE 帧，满队列丢弃最旧帧防堆积。"""
        payload = f"event: {event_type}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"
        for queue in list(self._subscribers):
            if queue.full():
                try:
                    queue.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            try:
                queue.put_nowait(payload)
            except asyncio.QueueFull:
                logger.debug("SSE 订阅端队列已满，已跳过本条通知")


@dataclass
class MaiGOContext:
    """FastAPI 与 MCP 共享的服务依赖容器。"""

    config: MaiGOConfig
    db: MaiGODatabase
    clock_ms: ClockMs
    identity: IdentityService
    retrieval: HybridRecallService
    maintenance: MaintenanceService
    synthesizer: ChronicleSynthesizer
    bg_synthesizer: BackgroundSynthesizer
    projector: ViewProjector
    media_store: TempMediaStore
    durable_media_store: DurableMediaStore
    broker: NotificationBroker = field(default_factory=NotificationBroker)
    # 往来记录器；build_context 会先组装好再传入，直接建上下文时留空则按默认参数补建
    interactions: Optional[InteractionLog] = None
    events_repo: ExperienceEventRepo = field(init=False)
    chronicle_repo: DailyChronicleRepo = field(init=False)
    arcs_repo: LifeArcRepo = field(init=False)
    anchors_repo: PersonaAnchorRepo = field(init=False)
    topics_repo: TopicSeedRepo = field(init=False)
    interests_repo: InterestProfileRepo = field(init=False)
    interest_engine: InterestEngine = field(init=False)
    persons_repo: PersonRepo = field(init=False)
    sessions_repo: SessionRepo = field(init=False)
    signals_repo: SessionSignalRepo = field(init=False)
    embeddings_repo: EmbeddingRepo = field(init=False)
    episodes_repo: EpisodeRepo = field(init=False)
    knowledge_repo: KnowledgeGraphRepo = field(init=False)
    board_repo: BoardRepo = field(init=False)
    schedule_repo: ScheduleRepo = field(init=False)
    event_ingest: EventIngestService = field(init=False)
    session_use_cases: SessionUseCases = field(init=False)
    board: BoardService = field(init=False)
    branch_commands: BranchCommandHub = field(init=False)

    def __post_init__(self) -> None:
        # 往来记录器：注入广播回调后由后台协程节流推送 interaction_logged 给看板；
        # 未显式传入时（如测试直接构造上下文）按默认参数补建
        self.interactions = self.interactions or InteractionLog(
            db=self.db, clock_ms=self.clock_ms, notifier=self.broker.publish
        )
        self.events_repo = ExperienceEventRepo(clock_ms=self.clock_ms)
        self.chronicle_repo = DailyChronicleRepo(clock_ms=self.clock_ms)
        self.arcs_repo = LifeArcRepo(clock_ms=self.clock_ms)
        self.anchors_repo = PersonaAnchorRepo(clock_ms=self.clock_ms)
        self.topics_repo = TopicSeedRepo(clock_ms=self.clock_ms)
        self.interests_repo = InterestProfileRepo(clock_ms=self.clock_ms)
        self.interest_engine = InterestEngine(interests_repo=self.interests_repo, clock_ms=self.clock_ms)
        self.persons_repo = PersonRepo(clock_ms=self.clock_ms)
        self.sessions_repo = SessionRepo(clock_ms=self.clock_ms)
        self.signals_repo = SessionSignalRepo(clock_ms=self.clock_ms)
        self.embeddings_repo = EmbeddingRepo(clock_ms=self.clock_ms)
        self.episodes_repo = EpisodeRepo(clock_ms=self.clock_ms)
        self.knowledge_repo = KnowledgeGraphRepo(clock_ms=self.clock_ms)
        self.board_repo = BoardRepo(clock_ms=self.clock_ms)
        self.schedule_repo = ScheduleRepo(clock_ms=self.clock_ms)
        # 事件上报与实体图谱写入用例：注入广播回调，SSE 帧格式仍由 NotificationBroker 统一拼装
        self.event_ingest = EventIngestService(
            db=self.db,
            clock_ms=self.clock_ms,
            events_repo=self.events_repo,
            sessions_repo=self.sessions_repo,
            persons_repo=self.persons_repo,
            episodes_repo=self.episodes_repo,
            knowledge_repo=self.knowledge_repo,
            topics_repo=self.topics_repo,
            interest_engine=self.interest_engine,
            identity=self.identity,
            retrieval=self.retrieval,
            bg_synthesizer=self.bg_synthesizer,
            notifier=self.broker.publish,
            auto_index_embeddings=self.config.embedding.auto_index,
            default_topic_ttl_ms=self.config.synthesizer.topic_ttl_ms,
        )
        # 会话签出/心跳/信令/签入用例：编排与事务边界收口在 core，路由层只做请求映射
        self.session_use_cases = SessionUseCases(
            db=self.db,
            clock_ms=self.clock_ms,
            sessions_repo=self.sessions_repo,
            signals_repo=self.signals_repo,
            events_repo=self.events_repo,
            anchors_repo=self.anchors_repo,
            topics_repo=self.topics_repo,
            persons_repo=self.persons_repo,
            episodes_repo=self.episodes_repo,
            identity=self.identity,
            ingest=self.event_ingest,
            projector=self.projector,
            notifier=self.broker.publish,
            recap_enabled=self.config.sessions.recap_enabled,
        )
        # 留言板用例：贴留言要走事件上报那套入库流程，所以拿到事件上报用例和两处图片存储
        self.board = BoardService(
            db=self.db,
            clock_ms=self.clock_ms,
            repo=self.board_repo,
            ingest=self.event_ingest,
            temp_store=self.media_store,
            durable_store=self.durable_media_store,
            notifier=self.broker.publish,
        )
        # 跨端瞬时控制指令中枢：供 QQ 端唤醒游戏端等实时协同，经 SSE 推送并支持同步回执
        self.branch_commands = BranchCommandHub(
            clock_ms=self.clock_ms,
            notifier=self.broker.publish,
        )


def build_context(
    config: MaiGOConfig,
    *,
    clock_ms: ClockMs = now_ms,
    llm_client: Optional[SynthesisLLMClient] = None,
    embedding_client: Optional[EmbeddingClient] = None,
) -> MaiGOContext:
    """组装核心依赖容器、混合召回、运维工具与后台整理调度器。"""
    db = MaiGODatabase(config.db_path, clock_ms=clock_ms)
    identity = IdentityService(db, identity_salt=config.identity_salt, clock_ms=clock_ms)
    retrieval = HybridRecallService(
        db,
        identity=identity,
        embedding_config=config.embedding,
        embedding_client=embedding_client,
        timezone_offset_hours=config.timezone_offset_hours,
        day_rollover_hour=config.day_rollover_hour,
        clock_ms=clock_ms,
    )
    maintenance = MaintenanceService(db, config=config, clock_ms=clock_ms)
    media_store = TempMediaStore(
        config.media.dir,
        max_bytes=config.media.max_bytes,
        ttl_hours=config.media.ttl_hours,
        clock_ms=clock_ms,
    )
    # 留言板附图不过期，放在临时图片目录旁边；体积上限沿用同一份配置
    durable_media_store = DurableMediaStore(
        Path(config.media.dir).parent / "board_media",
        max_bytes=config.media.max_bytes,
        clock_ms=clock_ms,
    )
    synthesizer = ChronicleSynthesizer(
        db,
        identity=identity,
        config=config.synthesizer,
        day_rollover_hour=config.day_rollover_hour,
        timezone_offset_hours=config.timezone_offset_hours,
        clock_ms=clock_ms,
        llm_client=llm_client,
        retrieval=retrieval,
        maintenance=maintenance,
        media_store=media_store,
        auto_daily_backup=config.backup.auto_daily,
        auto_index_embeddings=config.embedding.auto_index,
    )
    broker = NotificationBroker()
    # 往来记录器先于整理引擎组装：整理引擎每一轮的触发来源与处理数量要经它落库
    interactions = InteractionLog(db=db, clock_ms=clock_ms, notifier=broker.publish)

    def _on_brief_updated() -> None:
        broker.publish("brief_updated", {"ts_ms": int(clock_ms())})

    bg_synthesizer = BackgroundSynthesizer(
        db,
        synthesizer,
        config.synthesizer,
        clock_ms=clock_ms,
        on_brief_updated=_on_brief_updated,
        interaction_log=interactions,
    )
    projector = ViewProjector(
        db,
        identity=identity,
        day_rollover_hour=config.day_rollover_hour,
        timezone_offset_hours=config.timezone_offset_hours,
        recent_window_ms=config.synthesizer.recent_window_ms,
        clock_ms=clock_ms,
        retrieval=retrieval,
        wake_hint_enabled=config.synthesizer.wake_hint_enabled,
    )
    return MaiGOContext(
        config=config,
        db=db,
        clock_ms=clock_ms,
        identity=identity,
        retrieval=retrieval,
        maintenance=maintenance,
        synthesizer=synthesizer,
        bg_synthesizer=bg_synthesizer,
        projector=projector,
        media_store=media_store,
        durable_media_store=durable_media_store,
        broker=broker,
        interactions=interactions,
    )
