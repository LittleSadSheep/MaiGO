/** MaiGO 看板用到的请求与响应类型（全仓库唯一一份，字段照后端代码的真实形状写）。
 *
 * 来源核对位置：src/maigo/server/routes/dashboard.py、sessions.py、sync.py、
 * src/maigo/server/schemas.py、src/maigo/core/models.py。
 * 时间一律是毫秒级整数时间戳（后端约定 `*_ms`）。
 */

// ---- 通用基础记录 ----

/** 原始经历事件（core.models.ExperienceEventRow）。 */
export interface ExperienceEvent {
  id: number;
  idempotency_key: string;
  branch_id: string;
  occurred_at_ms: number;
  ingested_at_ms: number;
  kind: string;
  actor_role: string;
  visibility: string;
  context_scope: string;
  actors: Array<{ platform: string; external_id: string; display_name: string }>;
  summary: string;
  verbatim: string;
  reaction: string;
  save_id: string | null;
  metadata: Record<string, unknown>;
  synthesized_at_ms: number | null;
}

/** 日内作息时段纪要（core.models.DailyChronicleRow，接口额外补了 slot_label）。 */
export interface ChronicleSlot {
  id: number;
  day_key: string;
  slot_key: string;
  status: string;
  body: string;
  public_body: string;
  group_body: string;
  source_event_ids: number[];
  sealed_at_ms: number | null;
  updated_at_ms: number;
  mood_tag: string;
  unfinished_thread: string;
  draft_source: string;
  slot_label: string;
}

/** 持续主线（core.models.LifeArcRow）。 */
export interface LifeArc {
  id: number;
  title: string;
  summary: string;
  public_summary: string;
  status: string;
  visibility: string;
  save_id: string | null;
  mood_hint: string;
  source_event_ids: number[];
  last_event_at_ms: number;
  created_at_ms: number;
  updated_at_ms: number;
}

/** 观点与约定（core.models.PersonaAnchorRow）。 */
export interface PersonaAnchor {
  id: number;
  anchor_type: string;
  content: string;
  verbatim: string;
  source_event_id: number | null;
  branch_id: string;
  visibility: string;
  save_id: string | null;
  target_person_id: number | null;
  status: string;
  note: string;
  created_at_ms: number;
  updated_at_ms: number;
  superseded_by_id: number | null;
}

/** 待聊话题（core.models.TopicSeedRow）。 */
export interface TopicSeed {
  id: number;
  title: string;
  summary: string;
  reaction: string;
  source_branch: string;
  source_event_id: number | null;
  visibility: string;
  consumed_branches: string[];
  status: string;
  created_at_ms: number;
  updated_at_ms: number;
  expires_at_ms: number;
}

/** 跨端人物主档案（core.models.PersonRow）。 */
export interface Person {
  id: number;
  display_name: string;
  notes: string;
  visibility_tier: string;
  created_at_ms: number;
  updated_at_ms: number;
}

/** 人物绑定的平台账号（core.models.PersonIdentityRow）。 */
export interface PersonIdentity {
  id: number;
  person_id: number;
  platform: string;
  external_id: string;
  external_name: string;
  bind_source: string;
  bound_at_ms: number;
}

/** 疑似同人待审候选（core.models.IdentityCandidateRow）。 */
export interface IdentityCandidate {
  id: number;
  person_id: number;
  platform: string;
  external_id: string;
  external_name: string;
  reason: string;
  status: string;
  created_at_ms: number;
  resolved_at_ms: number | null;
}

/** 场次签出句柄（core.models.CheckoutSessionRow）。 */
export interface CheckoutSession {
  checkout_id: string;
  branch_id: string;
  external_session_id: string;
  kind: string;
  title: string;
  platform: string;
  room_id: string;
  segment_title: string;
  save_id: string | null;
  visibility: string;
  active: boolean;
  started_at_ms: number;
  last_heartbeat_ms: number;
  ended_at_ms: number | null;
  live_status: Record<string, unknown>;
}

/** 各接入分支在线状态（core.models.BranchPresenceRow）。 */
export interface BranchPresence {
  branch_id: string;
  mode: string;
  status: string;
  detail: Record<string, unknown>;
  last_seen_ms: number;
}

/** 场次实时信令（脱敏输出，schemas.SessionSignalOut）。 */
export interface SessionSignal {
  id: number;
  checkout_id: string;
  direction: string;
  kind: string;
  source_branch: string;
  source_scope: string;
  target_branch: string;
  target_scope: string;
  visibility: string;
  requester: string;
  content: string;
  media_id: string;
  reply_back: boolean;
  status: string;
  reply_note: string;
  notified_at_ms: number | null;
  created_at_ms: number;
  updated_at_ms: number;
}

/** 脱敏的在场人物摘要卡片（schemas.ActorCardOut）。 */
export interface ActorCard {
  person_id: number;
  display_name: string;
  hint: string;
  platforms: string[];
}

/** 自助绑定口令（core.models.BindTokenRow）。 */
export interface BindToken {
  token: string;
  person_id: number;
  platform_hint: string;
  created_at_ms: number;
  expires_at_ms: number;
  used_at_ms: number | null;
}

// ---- 请求体 ----

/** 快捷录入请求（schemas.QuickNoteIn）。 */
export interface QuickNoteRequest {
  content: string;
  reaction: string;
  kind: "browsed" | "note" | "speech" | "game_moment";
  visibility: "public" | "group" | "private";
  branch_id: string;
  save_id: string | null;
  synthesize_now: boolean;
}

/** 创建观点与约定请求（schemas.AnchorCreateIn）。 */
export interface AnchorCreateRequest {
  anchor_type: "stance" | "promise";
  content: string;
  verbatim: string;
  branch_id: string;
  visibility: "public" | "group" | "private";
  save_id: string | null;
  note: string;
}

/** 部分更新观点与约定请求（schemas.AnchorPatchIn）。 */
export interface AnchorPatchRequest {
  content?: string;
  status?: "active" | "open" | "closed" | "void" | "superseded" | "stale";
  note?: string;
}

/** 创建持续主线请求（schemas.LifeArcCreateIn）。 */
export interface LifeArcCreateRequest {
  title: string;
  summary: string;
  public_summary: string;
  visibility: "public" | "group" | "private";
  save_id: string | null;
  mood_hint: string;
}

/** 部分更新持续主线请求（schemas.LifeArcPatchIn）。 */
export interface LifeArcPatchRequest {
  title?: string;
  summary?: string;
  public_summary?: string;
  status?: "active" | "paused" | "completed" | "archived";
  mood_hint?: string;
}

/** 创建待聊话题请求（schemas.TopicCreateIn）。 */
export interface TopicCreateRequest {
  title: string;
  summary: string;
  reaction: string;
  source_branch: string;
  visibility: "public" | "group" | "private";
  ttl_ms: number | null;
}

/** 部分更新待聊话题请求（schemas.TopicPatchIn）。 */
export interface TopicPatchRequest {
  title?: string;
  summary?: string;
  reaction?: string;
  status?: "active" | "archived" | "expired";
}

/** 创建人物档案请求（schemas.PersonCreateIn）。 */
export interface PersonCreateRequest {
  display_name: string;
  notes: string;
  visibility_tier: "public" | "group" | "private";
}

/** 绑定平台账号请求（schemas.IdentityBindIn）。 */
export interface IdentityBindRequest {
  person_id: number;
  platform: string;
  external_id: string;
  external_name: string;
}

/** 解绑平台账号请求（schemas.IdentityUnbindIn）。 */
export interface IdentityUnbindRequest {
  platform: string;
  external_id: string;
}

/** 签发自助绑定口令请求（schemas.BindTokenIssueIn）。 */
export interface BindTokenIssueRequest {
  person_id: number;
  platform_hint: string;
  ttl_ms: number;
}

/** 核销自助绑定口令请求（schemas.BindTokenRedeemIn）。 */
export interface BindTokenRedeemRequest {
  token: string;
  platform: string;
  external_id: string;
  external_name: string;
}

/** 跨端遗忘请求（schemas.ForgetIdentityIn）。 */
export interface ForgetIdentityRequest {
  platform: string;
  external_id: string;
  wipe_person: boolean;
}

/** 投递模拟事件请求（schemas.EventIn）。 */
export interface SimulateEventRequest {
  idempotency_key: string;
  branch_id: string;
  occurred_at_ms: number;
  kind: "speech" | "interaction" | "browsed" | "milestone" | "promise_update" | "forget_request";
  actor_role: "self" | "peer" | "system";
  visibility: "public" | "group" | "private" | null;
  context_scope: string;
  actors: Array<{ platform: string; external_id: string; display_name: string }>;
  summary: string;
  verbatim: string;
  reaction: string;
  save_id: string | null;
  metadata: Record<string, unknown>;
}

// ---- 响应体 ----

/** GET /dashboard/timeline 响应。`events` 在请求带 `events_for_day=true` 时是
 * 目标作息日内的原始事件（从新到旧），否则是最近 N 条；`events_total` 仅前者有值。
 */
export interface TimelineResponse {
  day_key: string;
  current_day: string;
  current_slot: string;
  available_days: string[];
  slots: ChronicleSlot[];
  arcs: LifeArc[];
  events: ExperienceEvent[];
  active_sessions: CheckoutSession[];
  branches: Array<BranchPresence & { label: string }>;
  day_window: { start_ms: number; end_ms: number };
  events_total: number | null;
}

/** 运行状况里各层记录的条数（对应 maintenance.doctor_report 的 db.counts）。 */
export interface StatusDbCounts {
  events: number;
  unsynthesized_events: number;
  chronicles: number;
  arcs: number;
  anchors: number;
  topics: number;
  persons: number;
  episodes: number;
  episode_records: number;
  knowledge_entities: number;
  knowledge_relations: number;
  embeddings: number;
}

/** 运行状况里最近入库的场次摘要（对应 maintenance.doctor_report 的 db.recent_episodes）。 */
export interface StatusRecentEpisode {
  id: number;
  branch_id: string;
  external_episode_id: string;
  kind: string;
  title: string;
  started_at_ms: number;
  ended_at_ms: number | null;
  record_count: number;
}

/** GET /dashboard/status 响应（对应 maintenance.doctor_report，看板用到的字段）。 */
export interface SystemStatusResponse {
  ok: boolean;
  service: string;
  synthesizer_mode: string;
  retrieval_mode: string;
  backup_count: number;
  dashboard_ready: boolean;
  db?: {
    schema_version?: number;
    counts?: StatusDbCounts;
    record_type_counts?: Record<string, number>;
    recent_episodes?: StatusRecentEpisode[];
  };
}

/** POST /dashboard/backup 响应。 */
export interface BackupResponse {
  ok: boolean;
  filename: string;
  size_bytes: number;
  backups: Array<Record<string, unknown>>;
}

/** GET /dashboard/diary/export 响应。 */
export interface DiaryExportResponse {
  ok: boolean;
  day_key: string;
  days: number;
  target_visibility: string;
  markdown: string;
}

/** POST /dashboard/quick-note 响应。 */
export interface QuickNoteResponse {
  ok: boolean;
  event_id: number | null;
  synthesis: Record<string, unknown> | null;
}

/** POST /dashboard/synthesize 响应（整理报告结构较松散，按需取字段）。 */
export interface SynthesizeResponse {
  ok: boolean;
  report: Record<string, unknown>;
}

/** GET /dashboard/arcs 响应。 */
export interface ArcsResponse {
  items: LifeArc[];
}

/** 创建或更新后的单条持续主线。 */
export interface ArcItemResponse {
  item: LifeArc;
}

/** GET /dashboard/anchors 响应。 */
export interface AnchorsResponse {
  items: PersonaAnchor[];
}

/** 创建或更新后的单条观点与约定。 */
export interface AnchorItemResponse {
  item: PersonaAnchor;
}

/** GET /dashboard/topics 响应。 */
export interface TopicsResponse {
  items: TopicSeed[];
}

/** 创建或更新后的单条待聊话题。 */
export interface TopicItemResponse {
  item: TopicSeed;
}

/** GET /dashboard/persons 响应。 */
export interface PersonsResponse {
  persons: Array<Person & { identities: PersonIdentity[] }>;
  candidates: IdentityCandidate[];
}

/** 创建后的单条人物档案。 */
export interface PersonItemResponse {
  person: Person;
}

/** 绑定账号或核销口令后的单条账号记录。 */
export interface IdentityItemResponse {
  identity: PersonIdentity;
}

/** 签发口令响应。 */
export interface BindTokenIssueResponse {
  token: BindToken;
}

/** GET /dashboard/persons/{id}/preview 响应。 */
export interface PersonPreviewResponse {
  card: ActorCard;
}

/** POST /dashboard/persons/forget 响应。 */
export interface ForgetResponse {
  ok: boolean;
  [key: string]: unknown;
}

/** GET /dashboard/branches 响应。`label` 是接入端中文名（后端给不出中文名时原样是分支标识）；
 * `recent_sessions` 是最近的签出场次（含已结束的），直播与游戏场次都在内。
 */
export interface BranchesResponse {
  branches: Array<BranchPresence & { label: string }>;
  recent_sessions: CheckoutSession[];
  known_branches: Array<{ branch_id: string; label: string }>;
}

/** POST /dashboard/simulate-event 响应。 */
export interface SimulateEventResponse {
  ingest: {
    ok: boolean;
    accepted: number;
    deduplicated: number;
    inserted_ids: number[];
  };
  synthesis: Record<string, unknown> | null;
}

/** GET /dashboard/preview-view 响应。 */
export interface PreviewViewResponse {
  brief_etag: string;
  stable_brief: string;
  live_context: string;
  actor_cards: ActorCard[];
  fresh_topics: Array<{
    id: number;
    title: string;
    summary: string;
    reaction: string;
    source_branch: string;
    consumed_branches: string[];
    transition_hint: string;
  }>;
  open_promises: Array<{
    id: number;
    anchor_type: string;
    content: string;
    status: string;
    source_branch: string;
    save_id: string | null;
  }>;
  save_brief: string;
}

/** GET /api/v1/sessions/{checkout_id}/signals 响应（schemas.SessionSignalsListOut）。 */
export interface SessionSignalsResponse {
  ok: boolean;
  checkout_id: string;
  signals: SessionSignal[];
}

/** 常见的 `{ ok: true }` 型响应。 */
export interface OkResponse {
  ok: boolean;
}
