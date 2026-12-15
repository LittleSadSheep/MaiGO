"""MaiGO HTTP REST API 与看板管理接口 Pydantic 契约定义。"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Dict, List, Literal, Optional, Union
import re

from pydantic import BaseModel, ConfigDict, Field, ValidationInfo, field_validator, model_validator

from maigo.core.models import ActorRef, NewExperienceEvent
from maigo.core.schedule import parse_iso_date

if TYPE_CHECKING:
    from maigo.core.board import BoardMessageProjection
    from maigo.core.context import ScheduleProjection, TopicProjection

_HHMM_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


class ActorRefIn(BaseModel):
    """外部参与者引用。"""

    model_config = ConfigDict(extra="forbid")

    platform: str = Field(..., min_length=1, max_length=64)
    external_id: str = Field(..., min_length=1, max_length=128)
    display_name: str = Field(default="", max_length=128)


class EventIn(BaseModel):
    """统一经历事件入站信封（对应 ``protocol.md`` 第 2 节）。"""

    model_config = ConfigDict(extra="forbid")

    idempotency_key: str = Field(..., min_length=1, max_length=256)
    branch_id: str = Field(..., min_length=1, max_length=64)
    occurred_at_ms: int = Field(..., ge=0)
    kind: Literal["speech", "interaction", "browsed", "milestone", "promise_update", "forget_request"]
    actor_role: Literal["self", "peer", "system"]
    visibility: Optional[Literal["public", "group", "private"]] = None
    context_scope: str = Field(default="", max_length=256)
    actors: List[ActorRefIn] = Field(default_factory=list)
    summary: str = Field(..., min_length=1, max_length=4000)
    verbatim: str = Field(default="", max_length=4000)
    reaction: str = Field(default="", max_length=2000)
    save_id: Optional[str] = Field(default=None, max_length=128)
    metadata: Dict[str, Any] = Field(default_factory=dict)


class EventsBatchIn(BaseModel):
    """批量事件入站包裹体。"""

    model_config = ConfigDict(extra="forbid")

    events: List[EventIn] = Field(default_factory=list)


EventsPayloadIn = Union[EventsBatchIn, EventIn]


class EventsIngestOut(BaseModel):
    """事件入站结果。"""

    ok: bool = True
    accepted: int
    deduplicated: int
    inserted_ids: List[int]


class ActorCardOut(BaseModel):
    """脱敏的在场人物摘要。"""

    person_id: int
    display_name: str
    hint: str
    platforms: List[str]


SightingScopeType = Literal["world", "peer", "self"]
SightingEpistemic = Literal["confirmed", "tentative", "rumor"]
InterestStatus = Literal["emerging", "active", "promoted", "pinned", "muted"]
InterestCategory = Literal["music", "game", "anime", "tech", "vtuber", "life", "general"]


class TopicProjectionOut(BaseModel):
    """投影见闻与待聊话题条目（含视角归属、信源可信度、事件日期与防串视角边界提示）。"""

    id: int
    title: str
    summary: str
    reaction: str
    source_branch: str
    consumed_branches: List[str]
    transition_hint: str
    scope_type: str = "world"
    epistemic: str = "confirmed"
    event_date: Optional[str] = None
    event_end_date: Optional[str] = None
    event_time_label: str = ""
    origin_scope: str = ""
    source_platform: str = ""
    source_url: str = ""
    source_author: str = ""
    tags: List[str] = Field(default_factory=list)
    cross_branch_allowed: bool = True
    perspective_hint: str = ""


def to_topic_projection_out(item: "TopicProjection") -> TopicProjectionOut:
    """把 core 层见闻投影转换为 HTTP 响应模型（供流式视图、签出视图与主动供材接口共用）。"""
    return TopicProjectionOut(
        id=item.id,
        title=item.title,
        summary=item.summary,
        reaction=item.reaction,
        source_branch=item.source_branch,
        consumed_branches=list(item.consumed_branches),
        transition_hint=item.transition_hint,
        scope_type=item.scope_type,
        epistemic=item.epistemic,
        event_date=item.event_date,
        event_end_date=item.event_end_date,
        event_time_label=item.event_time_label,
        origin_scope=item.origin_scope,
        source_platform=item.source_platform,
        source_url=item.source_url,
        source_author=item.source_author,
        tags=list(item.tags),
        cross_branch_allowed=item.cross_branch_allowed,
        perspective_hint=item.perspective_hint,
    )


class AnchorProjectionOut(BaseModel):
    """投影观点或约定条目。"""

    id: int
    anchor_type: str
    content: str
    status: str
    source_branch: str
    save_id: Optional[str] = None
    target_person_id: Optional[int] = None
    target_person_name: str = ""


class ActiveSessionOut(BaseModel):
    """跨端活跃场次状态。"""

    checkout_id: str
    branch_id: str
    external_session_id: str
    title: str
    platform: str
    room_id: str
    segment_title: str
    save_id: Optional[str] = None
    started_at_ms: int
    last_heartbeat_ms: int
    live_status: Dict[str, Any] = Field(default_factory=dict)
    phase: str = "live"
    countdown_ends_at_ms: Optional[int] = None
    stream_url: str = ""


class LiveActivityIn(BaseModel):
    """直播/游戏场次播中实时动态快照（覆盖写入，不污染日内时间线）。"""

    model_config = ConfigDict(extra="forbid")

    current_activity: str = Field(default="", max_length=240)
    recent_highlights: List[str] = Field(default_factory=list, max_length=10)
    game: str = Field(default="", max_length=64)
    updated_at_ms: Optional[int] = Field(default=None, ge=0)
    speaking: bool = False
    hands_busy: bool = False
    attention_load: Literal["low", "medium", "high"] = "medium"
    last_speech_end_ms: Optional[int] = Field(default=None, ge=0)


class MediaUploadIn(BaseModel):
    """上传跨端临时中转图片请求体（Base64 编码 JPEG/PNG）。"""

    model_config = ConfigDict(extra="forbid")

    image_base64: str = Field(..., min_length=16, max_length=6_000_000)


class MediaUploadOut(BaseModel):
    """临时中转图片上传响应。"""

    ok: bool = True
    media_id: str
    mime_type: str
    size_bytes: int


class SessionSignalIn(BaseModel):
    """投递一条场次级双向实时信令（常驻端行动请求/轻想法或直播端主动群发/晒图）。"""

    model_config = ConfigDict(extra="forbid")

    direction: Literal["to_live", "from_live"] = "to_live"
    kind: Literal["action", "idea", "note", "post"] = "action"
    source_branch: str = Field(..., min_length=1, max_length=64)
    source_scope: str = Field(default="", max_length=256)
    target_branch: str = Field(default="", max_length=64)
    target_scope: str = Field(default="", max_length=256)
    visibility: Literal["public", "group", "private"] = "group"
    requester: str = Field(default="", max_length=128)
    content: str = Field(..., min_length=1, max_length=1000)
    media_id: str = Field(default="", max_length=128)
    reply_back: bool = True
    fallback_to_promise: bool = True
    idempotency_key: str = Field(default="", max_length=256)


class SessionSignalOut(BaseModel):
    """脱敏后的场次实时信令输出。"""

    id: int
    checkout_id: str
    direction: str
    kind: str
    source_branch: str
    source_scope: str = ""
    target_branch: str = ""
    target_scope: str = ""
    visibility: str = "group"
    requester: str = ""
    content: str
    media_id: str = ""
    reply_back: bool = True
    status: str
    reply_note: str = ""
    notified_at_ms: Optional[int] = None
    created_at_ms: int
    updated_at_ms: int


class RelaySignalResponse(BaseModel):
    """投递实时信令结果（无活跃场次时可自动落为待兑现约定）。"""

    ok: bool = True
    live: bool = False
    queued: bool = False
    reason: str = ""
    message: str = ""
    checkout_id: str = ""
    signal: Optional[SessionSignalOut] = None
    saved_as_promise: bool = False
    promise_id: Optional[int] = None


class SessionSignalPatchIn(BaseModel):
    """更新场次实时信令状态、回执内容与附带凭证图或外发确认标记。"""

    model_config = ConfigDict(extra="forbid")

    status: Optional[Literal["delivered", "accepted", "done", "deferred", "expired"]] = None
    reply_note: Optional[str] = Field(default=None, max_length=600)
    media_id: Optional[str] = Field(default=None, max_length=128)
    mark_notified: bool = False


class SessionSignalsListOut(BaseModel):
    """场次实时信令增量列表响应。"""

    ok: bool = True
    checkout_id: str
    signals: List[SessionSignalOut] = Field(default_factory=list)


class BranchCommandIn(BaseModel):
    """跨端瞬时控制指令请求（如 QQ 端决定上号后唤醒常驻游戏端）。"""

    model_config = ConfigDict(extra="forbid")

    source_branch: str = Field(..., min_length=1, max_length=64)
    action: Literal["wake", "sleep", "status"] = "wake"
    reason: str = Field(default="", max_length=400)
    requester: str = Field(default="", max_length=128)
    source_scope: str = Field(default="", max_length=256)
    visibility: Literal["public", "group", "private"] = "group"
    wait_ms: int = Field(default=6_000, ge=0, le=15_000)
    ttl_ms: int = Field(default=30_000, ge=1_000, le=120_000)


class BranchCommandAckIn(BaseModel):
    """目标端回执跨端控制指令的执行结果。"""

    model_config = ConfigDict(extra="forbid")

    status: Literal["completed", "rejected"] = "completed"
    outcome: str = Field(default="", max_length=64)
    message: str = Field(default="", max_length=400)


class BranchCommandOut(BaseModel):
    """跨端控制指令响应对象。"""

    ok: bool = True
    command_id: str
    target_branch: str
    source_branch: str
    action: str
    reason: str = ""
    requester: str = ""
    status: str
    outcome: str = ""
    message: str = ""
    created_at_ms: int
    resolved_at_ms: Optional[int] = None


class BranchCommandsPendingOut(BaseModel):
    """目标端拉取待处理跨端控制指令列表响应。"""

    ok: bool = True
    target_branch: str
    commands: List[BranchCommandOut] = Field(default_factory=list)


class BoardMaterialIn(BaseModel):
    """留言附带的一条材料：链接，或先用临时图片接口上传得到的图片。"""

    model_config = ConfigDict(extra="forbid")

    kind: Literal["image", "link"]
    media_id: str = Field(default="", max_length=128)
    url: str = Field(default="", max_length=2048)
    title: str = Field(default="", max_length=200)


class BoardMessageIn(EventIn):
    """贴留言的请求体：一条原始事件，加提及对象和带了什么材料。"""

    to: List[str] = Field(..., min_length=1, max_length=8)
    materials: List[BoardMaterialIn] = Field(default_factory=list, max_length=8)

    @field_validator("to")
    @classmethod
    def _check_targets(cls, value: List[str], info: ValidationInfo) -> List[str]:
        """端标识统一去空白、转小写；空的、重复的、提及自己的都不收。"""
        cleaned: List[str] = []
        for item in value:
            text = item.strip().lower()
            if not text:
                raise ValueError("提及的端不能是空串")
            if text in cleaned:
                raise ValueError("同一个端提及了两次")
            cleaned.append(text)
        own = str(info.data.get("branch_id") or "").strip().lower()
        if own in cleaned:
            raise ValueError("不能提及自己")
        return cleaned

    @field_validator("materials")
    @classmethod
    def _check_materials(cls, value: List[BoardMaterialIn]) -> List[BoardMaterialIn]:
        """图片必须带 media_id，链接必须是网页地址；一条留言最多附 3 张图片。"""
        image_count = 0
        for item in value:
            if item.kind == "image":
                if not item.media_id.strip():
                    raise ValueError("图片材料必须带 media_id")
                image_count += 1
            else:
                url = item.url.strip().lower()
                if not url:
                    raise ValueError("链接材料必须带 url")
                # 只收网页地址：别的协议（比如 javascript:）在看板上一点就会被执行
                if not url.startswith(("http://", "https://")):
                    raise ValueError("链接材料只支持 http 或 https 地址")
        if image_count > 3:
            raise ValueError("一条留言最多附 3 张图片")
        return value


class BoardMaterialOut(BaseModel):
    """给接入端或看板的一条留言材料。"""

    kind: str
    url: str = ""
    title: str = ""
    material_id: Optional[int] = None
    mime_type: str = ""


class BoardMessageOut(BaseModel):
    """给接入端的一条留言（文字已脱敏）。"""

    id: int
    source_branch: str
    kind: str
    summary: str
    reaction: str = ""
    created_at_ms: int
    materials: List[BoardMaterialOut] = Field(default_factory=list)


class BoardPostOut(BaseModel):
    """贴留言的响应；重复的去重编号返回已有的那条，不报错。"""

    ok: bool = True
    message_id: int
    event_id: int
    deduplicated: bool = False


class BoardTargetOut(BaseModel):
    """某个被提及的端读没读这条留言。"""

    target_branch: str
    read_at_ms: Optional[int] = None
    checkout_id: str = ""


class BoardMessageDetailOut(BoardMessageOut):
    """给看板的一条留言：比给接入端的多可见范围、原话和每个端读没读。"""

    visibility: str = "public"
    verbatim: str = ""
    event_id: int
    targets: List[BoardTargetOut] = Field(default_factory=list)


class BoardListOut(BaseModel):
    """看板读留言板的响应，留言新的在前。"""

    messages: List[BoardMessageDetailOut] = Field(default_factory=list)
    now_ms: int


def to_board_message_out(item: BoardMessageProjection) -> BoardMessageOut:
    """把投影给接入端的留言条目转成响应字段；签出快照和拉取上下文共用，两处给端的样子才一致。"""
    return BoardMessageOut(
        id=item.id,
        source_branch=item.source_branch,
        kind=item.kind,
        summary=item.summary,
        reaction=item.reaction,
        created_at_ms=item.created_at_ms,
        materials=[
            BoardMaterialOut(
                kind=material.kind,
                url=material.url,
                title=material.title,
                material_id=material.material_id,
                mime_type=material.mime_type,
            )
            for material in item.materials
        ],
    )


class ScheduleProjectionOut(BaseModel):
    """投影给接入端的脱敏日程安排条目。"""

    item_id: int
    date_key: str
    date_label: str
    time_label: str
    category: str
    certainty: str
    title: str
    notes: str = ""
    is_pinned_preview: bool = False


def to_schedule_projection_out(item: ScheduleProjection) -> ScheduleProjectionOut:
    """将日程投影对象转换为 HTTP 响应模型，供流式上下文与会话签出共用。"""
    return ScheduleProjectionOut(
        item_id=item.item_id,
        date_key=item.date_key,
        date_label=item.date_label,
        time_label=item.time_label,
        category=item.category,
        certainty=item.certainty,
        title=item.title,
        notes=item.notes,
        is_pinned_preview=item.is_pinned_preview,
    )


class ContextViewOut(BaseModel):
    """流式端拉取的上下文视图，含稳定背景与实时动态。"""

    brief_etag: str
    stable_unchanged: bool = False
    stable_brief: Optional[str] = None
    live_context: str = ""
    actor_cards: List[ActorCardOut] = Field(default_factory=list)
    fresh_topics: List[TopicProjectionOut] = Field(default_factory=list)
    open_promises: List[AnchorProjectionOut] = Field(default_factory=list)
    active_sessions: List[ActiveSessionOut] = Field(default_factory=list)
    active_game_sessions: List[ActiveSessionOut] = Field(default_factory=list)
    save_brief: str = ""
    pending_outbound_signals: List[SessionSignalOut] = Field(default_factory=list)
    board_messages: List[BoardMessageOut] = Field(default_factory=list)
    upcoming_schedule: List[ScheduleProjectionOut] = Field(default_factory=list)
    schedule_window_start: str = ""
    schedule_window_end: str = ""


class TopicConsumeIn(BaseModel):
    """标记待聊话题消费请求。"""

    model_config = ConfigDict(extra="forbid")

    branch_id: str = Field(..., min_length=1, max_length=64)


class CheckoutRequest(BaseModel):
    """场次型端开播/启动签出请求。"""

    model_config = ConfigDict(extra="forbid")

    branch_id: str = Field(..., min_length=1, max_length=64)
    external_session_id: str = Field(..., min_length=1, max_length=128)
    kind: Literal["live", "rehearsal"] = "live"
    visibility: Literal["public", "group", "private"] = "public"
    title: str = Field(default="", max_length=256)
    platform: str = Field(default="bilibili", max_length=64)
    room_id: str = Field(default="", max_length=128)
    segment_title: str = Field(default="", max_length=256)
    save_id: Optional[str] = Field(default=None, max_length=128)
    phase: Literal["prelive", "live", "maintenance"] = "live"
    countdown_ends_at_ms: Optional[int] = Field(default=None, ge=0)
    stream_url: str = Field(default="", max_length=512)


class PersonDirectoryEntryOut(BaseModel):
    """签出下发的本地人物映射（外层键仅作宿主索引，hint 脱敏）。"""

    person_id: int
    platform: str
    external_id: str
    display_name: str
    prompt_hint: str


class CheckoutResponse(BaseModel):
    """开播签出打包快照。"""

    checkout_id: str
    brief_etag: str
    stable_brief: str
    live_context: str = ""
    open_promises: List[AnchorProjectionOut] = Field(default_factory=list)
    topic_cards: List[TopicProjectionOut] = Field(default_factory=list)
    person_directory: List[PersonDirectoryEntryOut] = Field(default_factory=list)
    save_brief: str = ""
    board_messages: List[BoardMessageOut] = Field(default_factory=list)
    upcoming_schedule: List[ScheduleProjectionOut] = Field(default_factory=list)
    schedule_window_start: str = ""
    schedule_window_end: str = ""


class HeartbeatRequest(BaseModel):
    """场中心跳、实时近况上报与待聊话题消费回执。"""

    model_config = ConfigDict(extra="forbid")

    segment_title: Optional[str] = Field(default=None, max_length=256)
    save_id: Optional[str] = Field(default=None, max_length=128)
    title: Optional[str] = Field(default=None, max_length=256)
    consumed_seed_ids: List[int] = Field(default_factory=list)
    last_signal_id: int = Field(default=0, ge=0)
    live_activity: Optional[LiveActivityIn] = None
    include_fresh_topics: bool = False
    last_topic_id: int = Field(default=0, ge=0)
    phase: Optional[Literal["prelive", "live", "maintenance"]] = None
    countdown_ends_at_ms: Optional[int] = Field(default=None, ge=0)
    stream_url: Optional[str] = Field(default=None, max_length=512)
    external_session_id: Optional[str] = Field(default=None, min_length=1, max_length=128)
    started_at_ms: Optional[int] = Field(default=None, ge=0)


class HeartbeatResponse(BaseModel):
    """心跳响应（含自上次游标以来的未送达跨端实时信令与增量公共话题）。"""

    ok: bool = True
    checkout_id: str
    consumed_count: int = 0
    pending_signals: List[SessionSignalOut] = Field(default_factory=list)
    fresh_topics: List[TopicProjectionOut] = Field(default_factory=list)


class CheckinArchiveLineIn(BaseModel):
    """签入上传的单条场次档案行。"""

    model_config = ConfigDict(extra="forbid")

    title: str = Field(..., min_length=1, max_length=200)
    verbatim: str = Field(default="", max_length=2000)
    highlight: bool = False
    save_id: Optional[str] = Field(default=None, max_length=128)


class CheckinPromiseIn(BaseModel):
    """签入上传的跨端约定变更。"""

    model_config = ConfigDict(extra="forbid")

    anchor_id: Optional[int] = None
    content: str = Field(..., min_length=1, max_length=400)
    verbatim: str = Field(default="", max_length=2000)
    status: Literal["open", "closed", "void"] = "open"
    save_id: Optional[str] = Field(default=None, max_length=128)
    note: str = Field(default="", max_length=400)


class EpisodeIn(BaseModel):
    """L0 场次目录入站契约（对应一场直播、长对话窗口或专题游戏段）。"""

    model_config = ConfigDict(extra="forbid")

    branch_id: str = Field(default="", max_length=64)
    external_episode_id: str = Field(..., min_length=1, max_length=128)
    kind: Literal["live", "chat_window", "game", "browse"] = "live"
    title: str = Field(default="", max_length=256)
    platform: str = Field(default="", max_length=64)
    save_id: Optional[str] = Field(default=None, max_length=128)
    visibility: Literal["public", "group", "private"] = "public"
    started_at_ms: int = Field(..., ge=0)
    ended_at_ms: Optional[int] = Field(default=None, ge=0)
    overview: str = Field(default="", max_length=4000)
    metadata: Dict[str, Any] = Field(default_factory=dict)


class EpisodeRecordIn(BaseModel):
    """L0 原件书库单条细粒度证据（不进入日内摘要，仅供按需全文与语义召回）。"""

    model_config = ConfigDict(extra="forbid")

    idempotency_key: str = Field(..., min_length=1, max_length=256)
    record_type: Literal[
        "game_event",
        "speech",
        "timeline_chunk",
        "work_doc",
        "creature",
        "archive_line",
        "interaction_fact",
    ]
    actor_role: Literal["self", "peer", "system"] = "self"
    visibility: Literal["public", "group", "private"] = "public"
    occurred_at_ms: int = Field(..., ge=0)
    save_id: Optional[str] = Field(default=None, max_length=128)
    title: str = Field(default="", max_length=256)
    content: str = Field(..., min_length=1, max_length=6000)
    verbatim: str = Field(default="", max_length=4000)
    external_episode_id: Optional[str] = Field(default=None, max_length=128)
    metadata: Dict[str, Any] = Field(default_factory=dict)


class ArchiveIngestIn(BaseModel):
    """批量写入 L0 原件书库请求体。"""

    model_config = ConfigDict(extra="forbid")

    branch_id: str = Field(..., min_length=1, max_length=64)
    episode: Optional[EpisodeIn] = None
    external_episode_id: Optional[str] = Field(default=None, max_length=128)
    records: List[EpisodeRecordIn] = Field(default_factory=list)


class ArchiveIngestOut(BaseModel):
    """原件书库写入结果。"""

    ok: bool = True
    episode_id: Optional[int] = None
    accepted: int = 0
    deduplicated: int = 0
    inserted_ids: List[int] = Field(default_factory=list)


class KnowledgeEntityIn(BaseModel):
    """L2 实体图谱节点入站契约。"""

    model_config = ConfigDict(extra="forbid")

    entity_type: Literal["person", "player", "creature", "place", "item", "project", "concept"] = "concept"
    canonical_key: str = Field(..., min_length=1, max_length=160)
    name: str = Field(..., min_length=1, max_length=160)
    platform: str = Field(default="", max_length=64)
    external_id: str = Field(default="", max_length=128)
    save_id: Optional[str] = Field(default=None, max_length=128)
    visibility: Literal["public", "group", "private"] = "public"
    summary: str = Field(default="", max_length=1000)
    aliases: List[str] = Field(default_factory=list)
    attributes: Dict[str, Any] = Field(default_factory=dict)
    seen_at_ms: Optional[int] = Field(default=None, ge=0)


class KnowledgeRelationIn(BaseModel):
    """L2 实体关系事实边入站契约。"""

    model_config = ConfigDict(extra="forbid")

    idempotency_key: str = Field(..., min_length=1, max_length=256)
    subject: KnowledgeEntityIn
    predicate: str = Field(..., min_length=1, max_length=80)
    object_entity: Optional[KnowledgeEntityIn] = None
    object_text: str = Field(default="", max_length=500)
    fact_text: str = Field(..., min_length=1, max_length=2000)
    quote: str = Field(default="", max_length=1000)
    visibility: Literal["public", "group", "private"] = "public"
    save_id: Optional[str] = Field(default=None, max_length=128)
    external_episode_id: Optional[str] = Field(default=None, max_length=128)
    confidence: float = Field(default=0.8, ge=0.0, le=1.0)
    status: Literal["active", "superseded"] = "active"
    occurred_at_ms: int = Field(..., ge=0)


class KnowledgeIngestIn(BaseModel):
    """批量写入 L2 实体与关系事实请求体。"""

    model_config = ConfigDict(extra="forbid")

    branch_id: str = Field(..., min_length=1, max_length=64)
    entities: List[KnowledgeEntityIn] = Field(default_factory=list)
    relations: List[KnowledgeRelationIn] = Field(default_factory=list)


class KnowledgeIngestOut(BaseModel):
    """实体关系写入结果。"""

    ok: bool = True
    entities_upserted: int = 0
    relations_accepted: int = 0
    relations_deduplicated: int = 0
    skipped_forgotten: int = 0


class CheckinInteractionIn(BaseModel):
    """签入上传的本场人物互动摘要。"""

    model_config = ConfigDict(extra="forbid")

    platform: str = Field(..., min_length=1, max_length=64)
    external_id: str = Field(..., min_length=1, max_length=128)
    display_name: str = Field(default="", max_length=128)
    summary: str = Field(..., min_length=1, max_length=1000)
    kind: str = Field(default="", max_length=64)
    fact: str = Field(default="", max_length=1000)
    visibility: Literal["public", "group", "private"] = "public"


class CheckinRequest(BaseModel):
    """场次下播签入大推送请求体。"""

    model_config = ConfigDict(extra="forbid")

    ended_at_ms: int = Field(..., ge=0)
    overview: str = Field(default="", max_length=4000)
    save_id: Optional[str] = Field(default=None, max_length=128)
    save_summary: str = Field(default="", max_length=2000)
    archive_lines: List[CheckinArchiveLineIn] = Field(default_factory=list)
    archive_records: List[EpisodeRecordIn] = Field(default_factory=list)
    promises: List[CheckinPromiseIn] = Field(default_factory=list)
    interactions: List[CheckinInteractionIn] = Field(default_factory=list)
    social_facts: List[KnowledgeRelationIn] = Field(default_factory=list)
    consumed_seed_ids: List[int] = Field(default_factory=list)
    discarded: bool = False


class CheckinResponse(BaseModel):
    """下播签入处理结果。"""

    ok: bool = True
    checkout_id: str
    ignored_rehearsal: bool = False
    ingested_events: int = 0
    ingested_records: int = 0
    ingested_relations: int = 0
    updated_promises: int = 0
    sealed_slots: int = 0
    synthesis_queued: bool = False


class PromiseResolveRequest(BaseModel):
    """独立跨端约定结案/作废请求体。"""

    model_config = ConfigDict(extra="forbid")

    status: Literal["closed", "void"] = "closed"
    note: str = Field(default="", max_length=400)
    branch_id: str = Field(default="", max_length=64)


class PromiseResolveResponse(BaseModel):
    """独立跨端约定结案/作废响应体。"""

    ok: bool = True
    anchor_id: int
    status: str
    note: str = ""
    updated: bool = True


# ---- 看板管理接口模型 ----


class AnchorCreateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    anchor_type: Literal["stance", "promise"]
    content: str = Field(..., min_length=1, max_length=500)
    verbatim: str = Field(..., min_length=1, max_length=2000)
    branch_id: str = Field(default="operator", max_length=64)
    visibility: Literal["public", "group", "private"] = "public"
    save_id: Optional[str] = Field(default=None, max_length=128)
    note: str = Field(default="", max_length=400)


class AnchorPatchIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    content: Optional[str] = Field(default=None, min_length=1, max_length=500)
    status: Optional[Literal["active", "open", "closed", "void", "superseded", "stale"]] = None
    note: Optional[str] = Field(default=None, max_length=400)


class QuickNoteIn(BaseModel):
    """运营日常快捷录入事件请求。"""

    model_config = ConfigDict(extra="forbid")

    content: str = Field(..., min_length=1, max_length=2000)
    reaction: str = Field(default="", max_length=1000)
    kind: Literal["browsed", "note", "speech", "game_moment"] = "browsed"
    visibility: Literal["public", "group", "private"] = "public"
    branch_id: str = Field(default="operator", min_length=1, max_length=64)
    save_id: Optional[str] = Field(default=None, max_length=128)
    synthesize_now: bool = False


class LifeArcCreateIn(BaseModel):
    """创建或延续近期持续主线请求。"""

    model_config = ConfigDict(extra="forbid")

    title: str = Field(..., min_length=1, max_length=120)
    summary: str = Field(..., min_length=1, max_length=1000)
    public_summary: str = Field(default="", max_length=1000)
    visibility: Literal["public", "group", "private"] = "public"
    save_id: Optional[str] = Field(default=None, max_length=128)
    mood_hint: str = Field(default="", max_length=80)


class LifeArcPatchIn(BaseModel):
    """部分更新近期主线状态或内容请求。"""

    model_config = ConfigDict(extra="forbid")

    title: Optional[str] = Field(default=None, min_length=1, max_length=120)
    summary: Optional[str] = Field(default=None, min_length=1, max_length=1000)
    public_summary: Optional[str] = Field(default=None, max_length=1000)
    status: Optional[Literal["active", "paused", "completed", "archived"]] = None
    mood_hint: Optional[str] = Field(default=None, max_length=80)


class TopicCreateIn(BaseModel):
    """新建见闻或待聊话题请求体（兼容旧话题表单并支持视角、信源、事件日期与标签）。"""

    model_config = ConfigDict(extra="forbid")

    title: str = Field(..., min_length=1, max_length=120)
    summary: str = Field(..., min_length=1, max_length=1000)
    reaction: str = Field(default="", max_length=1000)
    source_branch: str = Field(default="operator", max_length=64)
    visibility: Literal["public", "group", "private"] = "public"
    ttl_ms: Optional[int] = Field(default=None, ge=60_000)
    scope_type: SightingScopeType = "world"
    epistemic: SightingEpistemic = "confirmed"
    event_date: Optional[str] = Field(default=None, max_length=10)
    event_end_date: Optional[str] = Field(default=None, max_length=10)
    event_time_label: str = Field(default="", max_length=64)
    origin_scope: str = Field(default="", max_length=256)
    source_platform: str = Field(default="", max_length=32)
    source_url: str = Field(default="", max_length=1024)
    source_author: str = Field(default="", max_length=120)
    tags: List[str] = Field(default_factory=list, max_length=8)
    cross_branch_allowed: Optional[bool] = None

    @field_validator("event_date")
    @classmethod
    def _check_event_date(cls, value: Optional[str]) -> Optional[str]:
        return _validate_iso_date_str(value, "event_date")

    @field_validator("event_end_date")
    @classmethod
    def _check_event_end_date(cls, value: Optional[str]) -> Optional[str]:
        return _validate_iso_date_str(value, "event_end_date")

    @field_validator("source_url")
    @classmethod
    def _check_source_url(cls, value: str) -> str:
        clean = (value or "").strip()
        if clean and not clean.lower().startswith(("http://", "https://")):
            raise ValueError("source_url 仅支持 http 或 https 链接")
        return clean


class TopicPatchIn(BaseModel):
    """部分更新见闻与待聊话题（支持改状态、视角、信源、事件日期与标签）。"""

    model_config = ConfigDict(extra="forbid")

    title: Optional[str] = Field(default=None, min_length=1, max_length=120)
    summary: Optional[str] = Field(default=None, min_length=1, max_length=1000)
    reaction: Optional[str] = Field(default=None, max_length=1000)
    status: Optional[Literal["active", "archived", "expired"]] = None
    visibility: Optional[Literal["public", "group", "private"]] = None
    scope_type: Optional[SightingScopeType] = None
    epistemic: Optional[SightingEpistemic] = None
    event_date: Optional[str] = Field(default=None, max_length=10)
    event_end_date: Optional[str] = Field(default=None, max_length=10)
    event_time_label: Optional[str] = Field(default=None, max_length=64)
    origin_scope: Optional[str] = Field(default=None, max_length=256)
    source_platform: Optional[str] = Field(default=None, max_length=32)
    source_url: Optional[str] = Field(default=None, max_length=1024)
    source_author: Optional[str] = Field(default=None, max_length=120)
    tags: Optional[List[str]] = Field(default=None, max_length=8)
    cross_branch_allowed: Optional[bool] = None

    @field_validator("event_date")
    @classmethod
    def _check_patch_event_date(cls, value: Optional[str]) -> Optional[str]:
        return _validate_iso_date_str(value, "event_date")

    @field_validator("event_end_date")
    @classmethod
    def _check_patch_event_end_date(cls, value: Optional[str]) -> Optional[str]:
        return _validate_iso_date_str(value, "event_end_date")

    @field_validator("source_url")
    @classmethod
    def _check_patch_source_url(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        clean = value.strip()
        if clean and not clean.lower().startswith(("http://", "https://")):
            raise ValueError("source_url 仅支持 http 或 https 链接")
        return clean


class SightingIngestIn(BaseModel):
    """外部采集端（B站/X/RSS/群聊）直接上报结构化见闻的入站契约。"""

    model_config = ConfigDict(extra="forbid")

    idempotency_key: str = Field(..., min_length=1, max_length=256)
    branch_id: str = Field(..., min_length=1, max_length=64)
    title: str = Field(..., min_length=1, max_length=120)
    summary: str = Field(..., min_length=1, max_length=1000)
    reaction: str = Field(default="", max_length=1000)
    scope_type: SightingScopeType = "world"
    epistemic: SightingEpistemic = "confirmed"
    visibility: Literal["public", "group", "private"] = "public"
    event_date: Optional[str] = Field(default=None, max_length=10)
    event_end_date: Optional[str] = Field(default=None, max_length=10)
    event_time_label: str = Field(default="", max_length=64)
    origin_scope: str = Field(default="", max_length=256)
    source_platform: str = Field(default="", max_length=32)
    source_url: str = Field(default="", max_length=1024)
    source_author: str = Field(default="", max_length=120)
    tags: List[str] = Field(default_factory=list, max_length=8)
    cross_branch_allowed: Optional[bool] = None
    occurred_at_ms: Optional[int] = Field(default=None, ge=0)
    ttl_ms: Optional[int] = Field(default=None, ge=60_000)
    supersedes_ids: List[int] = Field(default_factory=list, max_length=10)

    @field_validator("event_date")
    @classmethod
    def _check_ingest_event_date(cls, value: Optional[str]) -> Optional[str]:
        return _validate_iso_date_str(value, "event_date")

    @field_validator("event_end_date")
    @classmethod
    def _check_ingest_event_end_date(cls, value: Optional[str]) -> Optional[str]:
        return _validate_iso_date_str(value, "event_end_date")

    @field_validator("source_url")
    @classmethod
    def _check_ingest_source_url(cls, value: str) -> str:
        clean = (value or "").strip()
        if clean and not clean.lower().startswith(("http://", "https://")):
            raise ValueError("source_url 仅支持 http 或 https 链接")
        return clean


class SightingsViewOut(BaseModel):
    """面向主动杂谈与跨端起话题的见闻供材响应。"""

    ok: bool = True
    mode: str = "fresh"
    items: List[TopicProjectionOut] = Field(default_factory=list)


class InterestCreateIn(BaseModel):
    """运营手动新增关注方向或屏蔽方向请求体。"""

    model_config = ConfigDict(extra="forbid")

    display_name: str = Field(..., min_length=1, max_length=64)
    tag: str = Field(default="", max_length=64)
    category: InterestCategory = "general"
    status: InterestStatus = "pinned"
    notes: str = Field(default="", max_length=300)


class InterestPatchIn(BaseModel):
    """部分更新兴趣画像（运营一键置顶、屏蔽、恢复活跃或修改分类与备注）。"""

    model_config = ConfigDict(extra="forbid")

    display_name: Optional[str] = Field(default=None, min_length=1, max_length=64)
    category: Optional[InterestCategory] = None
    status: Optional[InterestStatus] = None
    heat_score: Optional[float] = Field(default=None, ge=0.0, le=10.0)
    notes: Optional[str] = Field(default=None, max_length=300)


class PersonCreateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    display_name: str = Field(..., min_length=1, max_length=100)
    notes: str = Field(default="", max_length=500)
    visibility_tier: Literal["public", "group", "private"] = "public"


class IdentityBindIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    person_id: int
    platform: str = Field(..., min_length=1, max_length=64)
    external_id: str = Field(..., min_length=1, max_length=128)
    external_name: str = Field(default="", max_length=128)


class IdentityUnbindIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    platform: str = Field(..., min_length=1, max_length=64)
    external_id: str = Field(..., min_length=1, max_length=128)


class BindTokenIssueIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    person_id: int
    platform_hint: str = Field(default="", max_length=64)
    ttl_ms: int = Field(default=24 * 3600 * 1000, ge=60_000)


class BindTokenRedeemIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    token: str = Field(..., min_length=1, max_length=64)
    platform: str = Field(..., min_length=1, max_length=64)
    external_id: str = Field(..., min_length=1, max_length=128)
    external_name: str = Field(default="", max_length=128)


class ForgetIdentityIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    platform: str = Field(..., min_length=1, max_length=64)
    external_id: str = Field(..., min_length=1, max_length=128)
    wipe_person: bool = False


ScheduleCategory = Literal["live", "event", "task", "rest"]
ScheduleCertainty = Literal["confirmed", "tentative"]
ScheduleStatus = Literal["planned", "done", "cancelled"]
ScheduleTimeMode = Literal["all_day", "slot", "exact"]
ScheduleSlotKey = Literal["", "morning", "afternoon", "evening", "late_night"]
ScheduleRecurrence = Literal["none", "daily", "weekly", "monthly"]


def _validate_iso_date_str(val: Optional[str], field_label: str) -> Optional[str]:
    if val is None:
        return None
    cleaned = val.strip()
    if not cleaned:
        return None
    try:
        parse_iso_date(cleaned)
    except ValueError as exc:
        raise ValueError(f"{field_label} 需为合法的 YYYY-MM-DD 日期") from exc
    return cleaned


def _validate_hhmm_str(val: str, field_label: str) -> str:
    cleaned = (val or "").strip()
    if not cleaned:
        return ""
    if not _HHMM_RE.match(cleaned):
        raise ValueError(f"{field_label} 需为 HH:MM（24 小时制）")
    return cleaned


class ScheduleItemCreateIn(BaseModel):
    """新建一条一次性或定期日程规划请求体。"""

    model_config = ConfigDict(extra="forbid")

    title: str = Field(..., min_length=1, max_length=120)
    notes: str = Field(default="", max_length=600)
    category: ScheduleCategory = "task"
    certainty: ScheduleCertainty = "confirmed"
    status: ScheduleStatus = "planned"
    visibility: Literal["public", "group", "private"] = "public"
    start_date: str = Field(..., min_length=10, max_length=10)
    time_mode: ScheduleTimeMode = "slot"
    slot_key: ScheduleSlotKey = "evening"
    start_time: str = Field(default="", max_length=5)
    end_time: str = Field(default="", max_length=5)
    recurrence: ScheduleRecurrence = "none"
    weekdays: List[int] = Field(default_factory=list, max_length=7)
    month_day: Optional[int] = Field(default=None, ge=1, le=31)
    until_date: Optional[str] = Field(default=None, max_length=10)
    pin_preview: bool = False

    @field_validator("start_date")
    @classmethod
    def _check_start_date(cls, value: str) -> str:
        checked = _validate_iso_date_str(value, "start_date")
        if not checked:
            raise ValueError("start_date 不能为空")
        return checked

    @field_validator("until_date")
    @classmethod
    def _check_until_date(cls, value: Optional[str]) -> Optional[str]:
        return _validate_iso_date_str(value, "until_date")

    @field_validator("start_time")
    @classmethod
    def _check_start_time(cls, value: str) -> str:
        return _validate_hhmm_str(value, "start_time")

    @field_validator("end_time")
    @classmethod
    def _check_end_time(cls, value: str) -> str:
        return _validate_hhmm_str(value, "end_time")

    @field_validator("weekdays")
    @classmethod
    def _check_weekdays(cls, value: List[int]) -> List[int]:
        for d in value:
            if d < 1 or d > 7:
                raise ValueError("weekdays 只能包含 1（周一）到 7（周日）")
        return sorted(set(value))

    @model_validator(mode="after")
    def _check_cross_fields(self) -> "ScheduleItemCreateIn":
        if not self.title.strip():
            raise ValueError("标题不能为空")
        if self.time_mode == "exact" and not self.start_time:
            raise ValueError("选择具体时刻时必须填写 start_time（HH:MM）")
        if self.time_mode == "slot" and not self.slot_key:
            self.slot_key = "evening"
        if self.until_date and self.until_date < self.start_date:
            raise ValueError("重复截止日期不能早于开始日期")
        return self


class ScheduleItemPatchIn(BaseModel):
    """修改一条日程规划（仅更新传入字段）。"""

    model_config = ConfigDict(extra="forbid")

    title: Optional[str] = Field(default=None, min_length=1, max_length=120)
    notes: Optional[str] = Field(default=None, max_length=600)
    category: Optional[ScheduleCategory] = None
    certainty: Optional[ScheduleCertainty] = None
    status: Optional[ScheduleStatus] = None
    visibility: Optional[Literal["public", "group", "private"]] = None
    start_date: Optional[str] = Field(default=None, min_length=10, max_length=10)
    time_mode: Optional[ScheduleTimeMode] = None
    slot_key: Optional[ScheduleSlotKey] = None
    start_time: Optional[str] = Field(default=None, max_length=5)
    end_time: Optional[str] = Field(default=None, max_length=5)
    recurrence: Optional[ScheduleRecurrence] = None
    weekdays: Optional[List[int]] = Field(default=None, max_length=7)
    month_day: Optional[int] = Field(default=None, ge=1, le=31)
    until_date: Optional[str] = Field(default=None, max_length=10)
    pin_preview: Optional[bool] = None

    @field_validator("start_date")
    @classmethod
    def _check_start_date(cls, value: Optional[str]) -> Optional[str]:
        return _validate_iso_date_str(value, "start_date")

    @field_validator("until_date")
    @classmethod
    def _check_until_date(cls, value: Optional[str]) -> Optional[str]:
        return _validate_iso_date_str(value, "until_date")

    @field_validator("start_time")
    @classmethod
    def _check_start_time(cls, value: Optional[str]) -> Optional[str]:
        return None if value is None else _validate_hhmm_str(value, "start_time")

    @field_validator("end_time")
    @classmethod
    def _check_end_time(cls, value: Optional[str]) -> Optional[str]:
        return None if value is None else _validate_hhmm_str(value, "end_time")

    @field_validator("weekdays")
    @classmethod
    def _check_weekdays(cls, value: Optional[List[int]]) -> Optional[List[int]]:
        if value is None:
            return None
        for d in value:
            if d < 1 or d > 7:
                raise ValueError("weekdays 只能包含 1（周一）到 7（周日）")
        return sorted(set(value))


class ScheduleExceptionPutIn(BaseModel):
    """定期日程单次例外覆写请求体（临时改期、改内容/时间、标记完成或单次取消）。"""

    model_config = ConfigDict(extra="forbid")

    action: Literal["override", "cancelled", "done"] = "override"
    override_date: Optional[str] = Field(default=None, max_length=10)
    override_title: Optional[str] = Field(default=None, max_length=120)
    override_notes: Optional[str] = Field(default=None, max_length=600)
    override_time_mode: Optional[ScheduleTimeMode] = None
    override_slot_key: Optional[ScheduleSlotKey] = None
    override_start_time: Optional[str] = Field(default=None, max_length=5)
    override_end_time: Optional[str] = Field(default=None, max_length=5)
    override_certainty: Optional[ScheduleCertainty] = None

    @field_validator("override_date")
    @classmethod
    def _check_override_date(cls, value: Optional[str]) -> Optional[str]:
        return _validate_iso_date_str(value, "override_date")

    @field_validator("override_start_time")
    @classmethod
    def _check_override_start_time(cls, value: Optional[str]) -> Optional[str]:
        return None if value is None else _validate_hhmm_str(value, "override_start_time")

    @field_validator("override_end_time")
    @classmethod
    def _check_override_end_time(cls, value: Optional[str]) -> Optional[str]:
        return None if value is None else _validate_hhmm_str(value, "override_end_time")

    @model_validator(mode="after")
    def _check_exact(self) -> "ScheduleExceptionPutIn":
        if self.override_time_mode == "exact" and not (self.override_start_time or "").strip():
            raise ValueError("单次改时间为具体时刻时必须填写 override_start_time")
        return self


def to_new_event(ev: EventIn) -> "NewExperienceEvent":
    """把统一事件入站契约转换为 core 层待写入事件模型（含可见范围安全回落）。"""
    return NewExperienceEvent(
        idempotency_key=ev.idempotency_key,
        branch_id=ev.branch_id,
        occurred_at_ms=ev.occurred_at_ms,
        kind=ev.kind,
        actor_role=ev.actor_role,
        visibility=_default_visibility(ev),
        context_scope=ev.context_scope,
        actors=[
            ActorRef(
                platform=a.platform,
                external_id=a.external_id,
                display_name=a.display_name,
            )
            for a in ev.actors
        ],
        summary=ev.summary,
        verbatim=ev.verbatim,
        reaction=ev.reaction,
        save_id=ev.save_id,
        metadata=ev.metadata,
    )


def _default_visibility(ev: EventIn) -> str:
    """按事件场合对未标注可见范围的事件安全回落（私聊默认 private，公开默认 public）。"""
    if ev.visibility is not None:
        return ev.visibility
    scope = ev.context_scope.lower()
    if "private" in scope or "dm" in scope:
        return "private"
    if "group" in scope:
        return "group"
    return "public"
