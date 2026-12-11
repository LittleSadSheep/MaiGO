"""SQLite 存储层数据结构（供仓储与业务服务共同复用）。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Sequence, Tuple

if TYPE_CHECKING:
    from maigo.core.context import TopicProjection


@dataclass(frozen=True)
class ActorRef:
    """事件关联的外部参与者标识。"""

    platform: str
    external_id: str
    display_name: str = ""


@dataclass(frozen=True)
class NewExperienceEvent:
    """待写入的原始经历事件。"""

    idempotency_key: str
    branch_id: str
    occurred_at_ms: int
    kind: str
    actor_role: str
    visibility: str
    summary: str
    context_scope: str = ""
    actors: List[ActorRef] = field(default_factory=list)
    verbatim: str = ""
    reaction: str = ""
    save_id: Optional[str] = None
    metadata: Dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ExperienceEventRow:
    """落库后的原始经历事件记录。"""

    id: int
    idempotency_key: str
    branch_id: str
    occurred_at_ms: int
    ingested_at_ms: int
    kind: str
    actor_role: str
    visibility: str
    context_scope: str
    actors: List[ActorRef]
    summary: str
    verbatim: str
    reaction: str
    save_id: Optional[str]
    metadata: Dict[str, Any]
    synthesized_at_ms: Optional[int] = None


@dataclass(frozen=True)
class DailyChronicleRow:
    """日内作息时段纪要行。"""

    id: int
    day_key: str
    slot_key: str
    status: str
    body: str
    public_body: str
    group_body: str
    source_event_ids: List[int]
    sealed_at_ms: Optional[int]
    updated_at_ms: int
    mood_tag: str = ""
    unfinished_thread: str = ""
    draft_source: str = "llm"


@dataclass(frozen=True)
class PersonaAnchorRow:
    """言行立场与跨端承诺锚点记录。"""

    id: int
    anchor_type: str
    content: str
    verbatim: str
    source_event_id: Optional[int]
    branch_id: str
    visibility: str
    save_id: Optional[str]
    target_person_id: Optional[int]
    status: str
    note: str
    created_at_ms: int
    updated_at_ms: int
    superseded_by_id: Optional[int] = None


@dataclass(frozen=True)
class TopicSeedRow:
    """见闻与待聊话题记录（融合多维视角、信源可信度、事件日期与跨端消费轨迹）。

    视角归属（``scope_type``）区分外界资讯（``world``）、身边人近况（``peer``）与本人经历（``self``）；
    信源可信度（``epistemic``）区分官方/已证实（``confirmed``）、当事人口述/待定（``tentative``）
    与小道传闻（``rumor``）；可选 ``event_date`` 构成与个人日程物理隔离的外界关注时间轴。
    """

    id: int
    title: str
    summary: str
    reaction: str
    source_branch: str
    source_event_id: Optional[int]
    visibility: str
    consumed_branches: List[str]
    status: str
    created_at_ms: int
    updated_at_ms: int
    expires_at_ms: int
    scope_type: str = "world"
    epistemic: str = "confirmed"
    event_date: Optional[str] = None
    event_end_date: Optional[str] = None
    event_time_label: str = ""
    origin_scope: str = ""
    source_platform: str = ""
    source_url: str = ""
    source_author: str = ""
    subject_person_id: Optional[int] = None
    tags: List[str] = field(default_factory=list)
    cross_branch_allowed: bool = True


@dataclass(frozen=True)
class PersonRow:
    """跨端人物主档案记录。"""

    id: int
    display_name: str
    notes: str
    visibility_tier: str
    created_at_ms: int
    updated_at_ms: int


@dataclass(frozen=True)
class PersonIdentityRow:
    """人物绑定的外部平台账号记录。"""

    id: int
    person_id: int
    platform: str
    external_id: str
    external_name: str
    bind_source: str
    bound_at_ms: int


@dataclass(frozen=True)
class PersonInteractionRow:
    """跨端人物互动履历行。"""

    id: int
    person_id: int
    branch_id: str
    platform: str
    visibility: str
    summary: str
    occurred_at_ms: int
    source_event_id: Optional[int]


@dataclass(frozen=True)
class BindTokenRow:
    """用户自助跨端绑定口令记录。"""

    token: str
    person_id: int
    platform_hint: str
    created_at_ms: int
    expires_at_ms: int
    used_at_ms: Optional[int]


@dataclass(frozen=True)
class IdentityCandidateRow:
    """待运营人工确认的疑似同人候选记录。"""

    id: int
    person_id: int
    platform: str
    external_id: str
    external_name: str
    reason: str
    status: str
    created_at_ms: int
    resolved_at_ms: Optional[int]


@dataclass(frozen=True)
class CheckoutSessionRow:
    """场次型接入端签出句柄记录。"""

    checkout_id: str
    branch_id: str
    external_session_id: str
    kind: str
    title: str
    platform: str
    room_id: str
    segment_title: str
    save_id: Optional[str]
    visibility: str
    active: bool
    started_at_ms: int
    last_heartbeat_ms: int
    ended_at_ms: Optional[int]
    live_status: Dict[str, Any] = field(default_factory=dict)
    phase: str = "live"
    countdown_ends_at_ms: Optional[int] = None
    stream_url: str = ""


@dataclass(frozen=True)
class SessionSignalRow:
    """场次级双向实时信令记录（常驻端托付事项 / 直播端状态回执与主动群发）。"""

    id: int
    checkout_id: str
    direction: str
    kind: str
    source_branch: str
    source_scope: str
    target_branch: str
    target_scope: str
    visibility: str
    requester: str
    content: str
    reply_back: bool
    status: str
    reply_note: str
    idempotency_key: str
    notified_at_ms: Optional[int]
    created_at_ms: int
    updated_at_ms: int
    media_id: str = ""


@dataclass(frozen=True)
class BranchPresenceRow:
    """各接入分支实时在线与活跃状态。"""

    branch_id: str
    mode: str
    status: str
    detail: Dict[str, Any]
    last_seen_ms: int


@dataclass(frozen=True)
class SaveStateRow:
    """按游戏存档共享的跨宿主最新世界近况。"""

    save_id: str
    last_branch_id: str
    summary: str
    updated_at_ms: int
    metadata: Dict[str, Any]


@dataclass(frozen=True)
class LifeArcRow:
    """近期持续主线（连续多日进行的跨端故事或项目线索）。"""

    id: int
    title: str
    summary: str
    public_summary: str
    status: str
    visibility: str
    save_id: Optional[str]
    mood_hint: str
    source_event_ids: List[int]
    last_event_at_ms: int
    created_at_ms: int
    updated_at_ms: int


@dataclass(frozen=True)
class EmbeddingRow:
    """单条记忆的语义向量持久化记录（BLOB 存小端 float32 数组）。"""

    id: int
    item_type: str
    item_id: int
    model: str
    dims: int
    vector_blob: bytes
    content_hash: str
    updated_at_ms: int


@dataclass(frozen=True)
class EpisodeRow:
    """场次档案目录记录（一场直播、一段游戏或一个归并对话窗口）。"""

    id: int
    branch_id: str
    external_episode_id: str
    kind: str
    title: str
    platform: str
    save_id: Optional[str]
    visibility: str
    started_at_ms: int
    ended_at_ms: Optional[int]
    overview: str
    metadata: Dict[str, Any]
    updated_at_ms: int


@dataclass(frozen=True)
class NewEpisodeRecord:
    """待写入原件书库的细粒度证据记录（不进日内整理，仅供按需检索）。"""

    idempotency_key: str
    branch_id: str
    record_type: str
    actor_role: str
    visibility: str
    occurred_at_ms: int
    content: str
    episode_id: Optional[int] = None
    save_id: Optional[str] = None
    title: str = ""
    verbatim: str = ""
    metadata: Dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class EpisodeRecordRow:
    """落库后的原件书库记录。"""

    id: int
    idempotency_key: str
    episode_id: Optional[int]
    branch_id: str
    record_type: str
    actor_role: str
    visibility: str
    occurred_at_ms: int
    save_id: Optional[str]
    title: str
    content: str
    verbatim: str
    metadata: Dict[str, Any]
    ingested_at_ms: int


@dataclass(frozen=True)
class KnowledgeEntityRow:
    """实体关系图谱中的规范化实体节点（人物、玩家、生物、地点、物品或项目）。"""

    id: int
    entity_type: str
    name: str
    canonical_key: str
    person_id: Optional[int]
    save_id: Optional[str]
    visibility: str
    summary: str
    aliases: List[str]
    attributes: Dict[str, Any]
    first_seen_ms: int
    last_seen_ms: int
    updated_at_ms: int


@dataclass(frozen=True)
class NewKnowledgeRelation:
    """待写入实体关系图谱的事实边（主语-谓语-宾语及可核验事实文本）。"""

    idempotency_key: str
    branch_id: str
    subject_entity_id: int
    predicate: str
    fact_text: str
    visibility: str
    occurred_at_ms: int
    object_entity_id: Optional[int] = None
    object_text: str = ""
    quote: str = ""
    save_id: Optional[str] = None
    episode_id: Optional[int] = None
    source_event_id: Optional[int] = None
    confidence: float = 1.0
    status: str = "active"


@dataclass(frozen=True)
class KnowledgeRelationRow:
    """落库后的实体关系事实边。"""

    id: int
    idempotency_key: str
    branch_id: str
    subject_entity_id: int
    predicate: str
    object_entity_id: Optional[int]
    object_text: str
    fact_text: str
    quote: str
    visibility: str
    save_id: Optional[str]
    episode_id: Optional[int]
    source_event_id: Optional[int]
    confidence: float
    status: str
    occurred_at_ms: int
    updated_at_ms: int
    subject_name: str = ""
    object_name: str = ""


@dataclass(frozen=True)
class KnowledgeEntityDraft:
    """待写入实体图谱的节点草稿（与 HTTP 入站契约字段一一对应）。"""

    entity_type: str = "concept"
    canonical_key: str = ""
    name: str = ""
    platform: str = ""
    external_id: str = ""
    save_id: Optional[str] = None
    visibility: str = "public"
    summary: str = ""
    aliases: List[str] = field(default_factory=list)
    attributes: Dict[str, Any] = field(default_factory=dict)
    seen_at_ms: Optional[int] = None


@dataclass(frozen=True)
class KnowledgeRelationDraft:
    """待写入实体图谱的事实边草稿（含主语/宾语节点草稿）。"""

    idempotency_key: str = ""
    subject: KnowledgeEntityDraft = field(default_factory=KnowledgeEntityDraft)
    predicate: str = "interacted_with"
    object_entity: Optional[KnowledgeEntityDraft] = None
    object_text: str = ""
    fact_text: str = ""
    quote: str = ""
    visibility: str = "public"
    save_id: Optional[str] = None
    external_episode_id: Optional[str] = None
    confidence: float = 0.8
    status: str = "active"
    occurred_at_ms: int = 0


@dataclass(frozen=True)
class KnowledgeIngestStats:
    """实体关系图谱写入结果统计与待向量化条目。"""

    entities_upserted: int = 0
    relations_accepted: int = 0
    relations_deduplicated: int = 0
    skipped_forgotten: int = 0
    to_embed: List[Tuple[str, int, str]] = field(default_factory=list)


@dataclass(frozen=True)
class EventIngestResult:
    """原始事件批量上报结果。"""

    accepted: int = 0
    deduplicated: int = 0
    inserted_ids: List[int] = field(default_factory=list)
    pending_unsynthesized: int = 0


# ---- 往来记录 ----


@dataclass
class InteractionEntry:
    """往来记录表 ``interaction_log`` 的一行（不含任何上报原文等敏感内容）。"""

    occurred_ms: int
    kind: str
    status: str = "ok"
    branch_id: str = ""
    shape: str = ""
    scope: str = ""
    summary: str = ""
    status_code: Optional[int] = None
    duration_ms: int = 0
    detail: str = ""
    id: Optional[int] = None


@dataclass(frozen=True)
class BranchInteractionStats:
    """一段时间里某个端的往来计数概况。"""

    branch_id: str
    total: int
    problems: int
    last_occurred_ms: int
    by_kind: Dict[str, int]


@dataclass(frozen=True)
class InteractionSummary:
    """一段时间里往来记录的整体概况：总数、按种类、按结果、按端与 MaiGO 自身动作计数。"""

    total: int
    by_kind: Dict[str, int]
    by_status: Dict[str, int]
    branches: List[BranchInteractionStats]
    maigo_count: int
    maigo_last_occurred_ms: Optional[int]


# ---- 用例入参 ----


@dataclass(frozen=True)
class CheckoutInput:
    """会话签出请求参数。"""

    branch_id: str
    external_session_id: str
    kind: str = "live"
    visibility: str = "public"
    title: str = ""
    platform: str = "bilibili"
    room_id: str = ""
    segment_title: str = ""
    save_id: Optional[str] = None
    phase: str = "live"
    countdown_ends_at_ms: Optional[int] = None
    stream_url: str = ""


@dataclass(frozen=True)
class LiveActivityInput:
    """场中实时动态快照（覆盖写入，不污染日内时间线）。"""

    current_activity: str = ""
    recent_highlights: List[str] = field(default_factory=list)
    game: str = ""
    updated_at_ms: Optional[int] = None
    speaking: bool = False
    hands_busy: bool = False
    attention_load: str = "medium"
    last_speech_end_ms: Optional[int] = None


@dataclass(frozen=True)
class HeartbeatInput:
    """会话心跳请求参数。"""

    segment_title: Optional[str] = None
    save_id: Optional[str] = None
    title: Optional[str] = None
    consumed_seed_ids: List[int] = field(default_factory=list)
    last_signal_id: int = 0
    live_activity: Optional[LiveActivityInput] = None
    include_fresh_topics: bool = False
    last_topic_id: int = 0
    # 直播阶段与候场倒计时：None 表示本次心跳不改动该字段；阶段切到 live 时服务端自动清空倒计时
    phase: Optional[str] = None
    countdown_ends_at_ms: Optional[int] = None
    # 直播间地址与签出场次标识：候场转正式开播时回写真实场次编号与正式开播时刻
    stream_url: Optional[str] = None
    external_session_id: Optional[str] = None
    started_at_ms: Optional[int] = None


@dataclass(frozen=True)
class SignalRelayInput:
    """场次实时信令投递请求参数（含显式指定场次时的目标场次标识）。"""

    direction: str = "to_live"
    kind: str = "action"
    source_branch: str = ""
    source_scope: str = ""
    target_branch: str = ""
    target_scope: str = ""
    visibility: str = "group"
    requester: str = ""
    content: str = ""
    media_id: str = ""
    reply_back: bool = True
    fallback_to_promise: bool = True
    idempotency_key: str = ""
    explicit_checkout_id: Optional[str] = None


@dataclass(frozen=True)
class SignalPatchInput:
    """信令状态推进请求参数。"""

    status: Optional[str] = None
    reply_note: Optional[str] = None
    media_id: Optional[str] = None
    mark_notified: bool = False


@dataclass(frozen=True)
class CheckinArchiveLine:
    """签入上传的单条场次档案行。"""

    title: str
    verbatim: str = ""
    highlight: bool = False
    save_id: Optional[str] = None


@dataclass(frozen=True)
class CheckinPromise:
    """签入上传的跨端承诺变更。"""

    anchor_id: Optional[int]
    content: str
    verbatim: str = ""
    status: str = "open"
    save_id: Optional[str] = None
    note: str = ""


@dataclass(frozen=True)
class CheckinRecordDraft:
    """签入上传的细粒度原件记录草稿（可见范围与存档归属在用例内按场次回落）。"""

    idempotency_key: str
    record_type: str
    actor_role: str
    visibility: str
    occurred_at_ms: int
    save_id: Optional[str]
    title: str
    content: str
    verbatim: str
    metadata: Dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class CheckinInteraction:
    """签入上传的本场熟人互动摘要（进入实体关系图谱而非原始事件）。"""

    platform: str
    external_id: str
    display_name: str = ""
    summary: str = ""
    kind: str = ""
    fact: str = ""
    visibility: str = "public"


@dataclass(frozen=True)
class CheckinInput:
    """会话签入请求参数。"""

    checkout_id: str
    ended_at_ms: int
    overview: str = ""
    save_id: Optional[str] = None
    save_summary: str = ""
    archive_lines: List[CheckinArchiveLine] = field(default_factory=list)
    archive_records: Sequence[CheckinRecordDraft] = ()
    promises: List[CheckinPromise] = field(default_factory=list)
    interactions: List[CheckinInteraction] = field(default_factory=list)
    social_facts: Sequence[KnowledgeRelationDraft] = ()
    consumed_seed_ids: List[int] = field(default_factory=list)
    discarded: bool = False


# ---- 用例结果 ----


@dataclass(frozen=True)
class HeartbeatResult:
    """会话心跳结果：消费待聊话题数、未送达信令与可选增量跨端话题（均已脱敏）。"""

    checkout_id: str
    consumed_count: int
    pending_signals: List[SessionSignalRow]
    branch_id: str = ""
    session_title: str = ""
    fresh_topics: List["TopicProjection"] = field(default_factory=list)


@dataclass(frozen=True)
class SignalRelayResult:
    """实时信令投递结果（无活跃场次时可自动落为待兑现约定）。"""

    ok: bool
    live: bool
    queued: bool
    reason: str = ""
    message: str = ""
    checkout_id: str = ""
    signal: Optional[SessionSignalRow] = None
    saved_as_promise: bool = False
    promise_id: Optional[int] = None


@dataclass(frozen=True)
class CheckinResult:
    """会话签入结果：写入计数、待向量化条目与下场次分支信息。"""

    checkout_id: str
    branch_id: str
    ignored_rehearsal: bool = False
    session_title: str = ""
    ingested_events: int = 0
    ingested_records: int = 0
    ingested_relations: int = 0
    updated_promises: int = 0
    to_embed: List[Tuple[str, int, str]] = field(default_factory=list)


@dataclass(frozen=True)
class BoardTargetRow:
    """某个被提及的端读没读某条留言；checkout_id 记它是经哪一场签出读到的。"""

    target_branch: str
    read_at_ms: Optional[int]
    checkout_id: str


@dataclass(frozen=True)
class BoardMaterialRow:
    """留言附带的一条材料：链接存地址，图片只记文件名（内容是文件）。"""

    id: int
    message_id: int
    kind: str
    url: str
    title: str
    mime_type: str
    size_bytes: int
    file_id: str
    created_at_ms: int


@dataclass(frozen=True)
class NewBoardMaterial:
    """待写入的一条留言材料。"""

    kind: str
    url: str = ""
    title: str = ""
    mime_type: str = ""
    size_bytes: int = 0
    file_id: str = ""


@dataclass(frozen=True)
class BoardMaterialDraft:
    """端贴留言时送来的一条材料：链接的地址与标题，或一张待收作附图的临时图片编号。"""

    kind: str
    media_id: str = ""
    url: str = ""
    title: str = ""


@dataclass(frozen=True)
class BoardMessageRow:
    """留言板的一条留言；种类与文字取自它作为原始事件入库的那一行。"""

    id: int
    source_event_id: int
    source_branch: str
    visibility: str
    created_at_ms: int
    kind: str
    summary: str
    reaction: str
    verbatim: str
    targets: List[BoardTargetRow] = field(default_factory=list)
    materials: List[BoardMaterialRow] = field(default_factory=list)


@dataclass(frozen=True)
class BoardPostResult:
    """贴留言的结果；重复的去重编号返回已有的那条，不报错。"""

    message: BoardMessageRow
    deduplicated: bool = False


@dataclass(frozen=True)
class ScheduleItemRow:
    """日程安排主记录：承载运营录入的一次性或定期未来规划。"""

    id: int
    title: str
    notes: str
    category: str
    certainty: str
    status: str
    visibility: str
    start_date: str
    time_mode: str
    slot_key: str
    start_time: str
    end_time: str
    recurrence: str
    weekdays: List[int]
    month_day: Optional[int]
    until_date: Optional[str]
    pin_preview: bool
    created_at_ms: int
    updated_at_ms: int


@dataclass(frozen=True)
class ScheduleExceptionRow:
    """定期日程在某一原定日期上的单次例外覆写记录。"""

    id: int
    item_id: int
    occurrence_date: str
    action: str
    override_date: Optional[str]
    override_title: Optional[str]
    override_notes: Optional[str]
    override_time_mode: Optional[str]
    override_slot_key: Optional[str]
    override_start_time: Optional[str]
    override_end_time: Optional[str]
    override_certainty: Optional[str]
    created_at_ms: int
    updated_at_ms: int


@dataclass(frozen=True)
class ScheduleOccurrence:
    """按日期区间展开后的单日具体日程实例（已合并单次例外覆写）。"""

    item_id: int
    date_key: str
    original_date: str
    title: str
    notes: str
    category: str
    certainty: str
    status: str
    visibility: str
    time_mode: str
    slot_key: str
    start_time: str
    end_time: str
    recurrence: str
    is_recurring: bool
    has_exception: bool
    pin_preview: bool
    is_pinned_preview: bool = False


@dataclass(frozen=True)
class InterestProfileRow:
    """兴趣热度与偏好培养记录（记录多端见闻接触与麦麦正向互动积累出的关注方向）。

    状态流转：``emerging``（萌芽） -> ``active``（活跃关注，参与见闻选材加权）
    -> ``promoted``（高阈值稳定偏好，进入稳定背景）；运营也可显式设为 ``pinned``（置顶固定）
    或 ``muted``（屏蔽该方向，永不自动反哺且不主动挑相关见闻去聊）。
    """

    id: int
    tag: str
    display_name: str
    category: str
    heat_score: float
    exposure_count: int
    positive_chat_count: int
    negative_count: int
    status: str
    last_seen_ms: int
    last_chatted_ms: Optional[int]
    evidence_event_ids: List[int]
    notes: str
    created_at_ms: int
    updated_at_ms: int


@dataclass(frozen=True)
class SightingDraft:
    """外部采集端或 MCP 工具上报结构化见闻的领域草稿。"""

    idempotency_key: str
    branch_id: str
    title: str
    summary: str
    reaction: str = ""
    scope_type: str = "world"
    epistemic: str = "confirmed"
    visibility: str = "public"
    event_date: Optional[str] = None
    event_end_date: Optional[str] = None
    event_time_label: str = ""
    origin_scope: str = ""
    source_platform: str = ""
    source_url: str = ""
    source_author: str = ""
    tags: List[str] = field(default_factory=list)
    cross_branch_allowed: Optional[bool] = None
    occurred_at_ms: Optional[int] = None
    ttl_ms: Optional[int] = None
    supersedes_ids: List[int] = field(default_factory=list)


@dataclass(frozen=True)
class SightingIngestResult:
    """结构化见闻入库用例的执行结果（供 HTTP 路由与 MCP 工具复用）。"""

    topic: TopicSeedRow
    deduplicated: bool = False
    effective_visibility: str = "public"
    superseded_ids: List[int] = field(default_factory=list)
