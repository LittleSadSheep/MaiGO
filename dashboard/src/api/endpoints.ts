/** 看板后端接口的薄封装：每个路由一个类型化函数，内部统一走 apiRequest。
 * 路由清单对应 src/maigo/server/routes/dashboard.py 与 sessions.py 的信令查询。
 */
import { apiRequest, getStoredToken, notifyAuthRequired } from "./client";
import type {
  AnchorCreateRequest,
  AnchorItemResponse,
  AnchorPatchRequest,
  AnchorsResponse,
  ArcItemResponse,
  ArcsResponse,
  BackupResponse,
  BindTokenIssueRequest,
  BindTokenIssueResponse,
  BindTokenRedeemRequest,
  BoardListQuery,
  BoardListResponse,
  BranchesResponse,
  DiaryExportResponse,
  ForgetIdentityRequest,
  ForgetResponse,
  IdentityBindRequest,
  IdentityItemResponse,
  IdentityUnbindRequest,
  InterestCreateRequest,
  InterestItemResponse,
  InterestPatchRequest,
  InterestsResponse,
  InteractionsQuery,
  InteractionsSummaryRange,
  InteractionsTimeRange,
  InteractionsResponse,
  InteractionsSummaryResponse,
  LifeArcCreateRequest,
  LifeArcPatchRequest,
  OkResponse,
  PersonCreateRequest,
  PersonItemResponse,
  PersonPreviewResponse,
  PersonsResponse,
  PreviewViewResponse,
  QuickNoteRequest,
  QuickNoteResponse,
  ScheduleExceptionPutRequest,
  ScheduleExceptionResponse,
  ScheduleItemCreateRequest,
  ScheduleItemPatchRequest,
  ScheduleItemResponse,
  ScheduleResponse,
  SessionSignalsResponse,
  SimulateEventRequest,
  SimulateEventResponse,
  SynthesizeResponse,
  SystemStatusResponse,
  TimelineResponse,
  TopicCreateRequest,
  TopicItemResponse,
  TopicPatchRequest,
  TopicsResponse,
} from "./types";

const BASE = "/api/v1/dashboard";

// ---- 今天 / 系统 ----

export function getTimeline(params: { day_key?: string; limit_events?: number; events_for_day?: boolean } = {}): Promise<TimelineResponse> {
  const q = new URLSearchParams();
  if (params.day_key) q.set("day_key", params.day_key);
  if (params.limit_events !== undefined) q.set("limit_events", String(params.limit_events));
  if (params.events_for_day !== undefined) q.set("events_for_day", String(params.events_for_day));
  const qs = q.toString();
  return apiRequest<TimelineResponse>(`${BASE}/timeline${qs ? `?${qs}` : ""}`);
}

export function getSystemStatus(): Promise<SystemStatusResponse> {
  return apiRequest<SystemStatusResponse>(`${BASE}/status`);
}

export function triggerBackup(): Promise<BackupResponse> {
  return apiRequest<BackupResponse>(`${BASE}/backup`, { method: "POST" });
}

export function exportDiary(params: { day_key?: string; days: number; target_visibility: string }): Promise<DiaryExportResponse> {
  const q = new URLSearchParams({
    days: String(params.days),
    target_visibility: params.target_visibility,
  });
  if (params.day_key) q.set("day_key", params.day_key);
  return apiRequest<DiaryExportResponse>(`${BASE}/diary/export?${q.toString()}`);
}

export function submitQuickNote(payload: QuickNoteRequest): Promise<QuickNoteResponse> {
  return apiRequest<QuickNoteResponse>(`${BASE}/quick-note`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function triggerSynthesize(forceSeal: boolean): Promise<SynthesizeResponse> {
  return apiRequest<SynthesizeResponse>(`${BASE}/synthesize?force_seal=${forceSeal}`, { method: "POST" });
}

// ---- 持续主线 ----

export function listArcs(status?: string): Promise<ArcsResponse> {
  const qs = status ? `?status=${encodeURIComponent(status)}` : "";
  return apiRequest<ArcsResponse>(`${BASE}/arcs${qs}`);
}

export function createArc(payload: LifeArcCreateRequest): Promise<ArcItemResponse> {
  return apiRequest<ArcItemResponse>(`${BASE}/arcs`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function patchArc(arcId: number, payload: LifeArcPatchRequest): Promise<ArcItemResponse> {
  return apiRequest<ArcItemResponse>(`${BASE}/arcs/${arcId}`, {
    method: "PATCH",
    body: JSON.stringify(payload),
  });
}

export function deleteArc(arcId: number): Promise<OkResponse> {
  return apiRequest<OkResponse>(`${BASE}/arcs/${arcId}`, { method: "DELETE" });
}

// ---- 观点与约定 ----

export function listAnchors(params: { anchor_type?: string; status?: string } = {}): Promise<AnchorsResponse> {
  const q = new URLSearchParams();
  if (params.anchor_type) q.set("anchor_type", params.anchor_type);
  if (params.status) q.set("status", params.status);
  const qs = q.toString();
  return apiRequest<AnchorsResponse>(`${BASE}/anchors${qs ? `?${qs}` : ""}`);
}

export function createAnchor(payload: AnchorCreateRequest): Promise<AnchorItemResponse> {
  return apiRequest<AnchorItemResponse>(`${BASE}/anchors`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function patchAnchor(anchorId: number, payload: AnchorPatchRequest): Promise<AnchorItemResponse> {
  return apiRequest<AnchorItemResponse>(`${BASE}/anchors/${anchorId}`, {
    method: "PATCH",
    body: JSON.stringify(payload),
  });
}

export function deleteAnchor(anchorId: number): Promise<OkResponse> {
  return apiRequest<OkResponse>(`${BASE}/anchors/${anchorId}`, { method: "DELETE" });
}

// ---- 见闻与待聊话题 ----

export function listTopics(
  params?: string | { status?: string; scope_type?: string; epistemic?: string; has_event_date?: boolean },
): Promise<TopicsResponse> {
  if (typeof params === "string") {
    const qs = params ? `?status=${encodeURIComponent(params)}` : "";
    return apiRequest<TopicsResponse>(`${BASE}/topics${qs}`);
  }
  const q = new URLSearchParams();
  if (params?.status) q.set("status", params.status);
  if (params?.scope_type) q.set("scope_type", params.scope_type);
  if (params?.epistemic) q.set("epistemic", params.epistemic);
  if (params?.has_event_date !== undefined) q.set("has_event_date", String(params.has_event_date));
  const qs = q.toString();
  return apiRequest<TopicsResponse>(`${BASE}/topics${qs ? `?${qs}` : ""}`);
}

export function createTopic(payload: TopicCreateRequest): Promise<TopicItemResponse> {
  return apiRequest<TopicItemResponse>(`${BASE}/topics`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function patchTopic(topicId: number, payload: TopicPatchRequest): Promise<TopicItemResponse> {
  return apiRequest<TopicItemResponse>(`${BASE}/topics/${topicId}`, {
    method: "PATCH",
    body: JSON.stringify(payload),
  });
}

export function deleteTopic(topicId: number): Promise<OkResponse> {
  return apiRequest<OkResponse>(`${BASE}/topics/${topicId}`, { method: "DELETE" });
}

// ---- 兴趣热度与偏好培养 ----

export function listInterests(status?: string): Promise<InterestsResponse> {
  const qs = status ? `?status=${encodeURIComponent(status)}` : "";
  return apiRequest<InterestsResponse>(`${BASE}/interests${qs}`);
}

export function createInterest(payload: InterestCreateRequest): Promise<InterestItemResponse> {
  return apiRequest<InterestItemResponse>(`${BASE}/interests`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function patchInterest(interestId: number, payload: InterestPatchRequest): Promise<InterestItemResponse> {
  return apiRequest<InterestItemResponse>(`${BASE}/interests/${interestId}`, {
    method: "PATCH",
    body: JSON.stringify(payload),
  });
}

export function deleteInterest(interestId: number): Promise<OkResponse> {
  return apiRequest<OkResponse>(`${BASE}/interests/${interestId}`, { method: "DELETE" });
}

// ---- 跨端人物档案 ----

export function listPersons(): Promise<PersonsResponse> {
  return apiRequest<PersonsResponse>(`${BASE}/persons`);
}

export function createPerson(payload: PersonCreateRequest): Promise<PersonItemResponse> {
  return apiRequest<PersonItemResponse>(`${BASE}/persons`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function deletePerson(personId: number): Promise<OkResponse> {
  return apiRequest<OkResponse>(`${BASE}/persons/${personId}`, { method: "DELETE" });
}

export function bindPersonIdentity(payload: IdentityBindRequest): Promise<IdentityItemResponse> {
  return apiRequest<IdentityItemResponse>(`${BASE}/persons/bind`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function unbindPersonIdentity(payload: IdentityUnbindRequest): Promise<OkResponse> {
  return apiRequest<OkResponse>(`${BASE}/persons/unbind`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function issueBindToken(payload: BindTokenIssueRequest): Promise<BindTokenIssueResponse> {
  return apiRequest<BindTokenIssueResponse>(`${BASE}/persons/bind-tokens`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function redeemBindToken(payload: BindTokenRedeemRequest): Promise<IdentityItemResponse> {
  return apiRequest<IdentityItemResponse>(`${BASE}/persons/bind-tokens/redeem`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function approveCandidate(candidateId: number): Promise<{ candidate: Record<string, unknown> }> {
  return apiRequest<{ candidate: Record<string, unknown> }>(
    `${BASE}/persons/candidates/${candidateId}/approve`,
    { method: "POST" },
  );
}

export function rejectCandidate(candidateId: number): Promise<{ candidate: Record<string, unknown> }> {
  return apiRequest<{ candidate: Record<string, unknown> }>(
    `${BASE}/persons/candidates/${candidateId}/reject`,
    { method: "POST" },
  );
}

export function previewPerson(personId: number, targetVisibility: string): Promise<PersonPreviewResponse> {
  return apiRequest<PersonPreviewResponse>(
    `${BASE}/persons/${personId}/preview?target_visibility=${encodeURIComponent(targetVisibility)}`,
  );
}

export function forgetIdentity(payload: ForgetIdentityRequest): Promise<ForgetResponse> {
  return apiRequest<ForgetResponse>(`${BASE}/persons/forget`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

// ---- 接入监控与调试 ----

export function listBranches(): Promise<BranchesResponse> {
  return apiRequest<BranchesResponse>(`${BASE}/branches`);
}

export function simulateEvent(
  payload: SimulateEventRequest,
  params: { synthesize_now?: boolean; force_seal?: boolean } = {},
): Promise<SimulateEventResponse> {
  const q = new URLSearchParams();
  if (params.synthesize_now !== undefined) q.set("synthesize_now", String(params.synthesize_now));
  if (params.force_seal !== undefined) q.set("force_seal", String(params.force_seal));
  const qs = q.toString();
  return apiRequest<SimulateEventResponse>(`${BASE}/simulate-event${qs ? `?${qs}` : ""}`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function previewView(
  params: { branch_id?: string; target_visibility?: string; save_id?: string; active_actors?: string } = {},
): Promise<PreviewViewResponse> {
  const q = new URLSearchParams();
  if (params.branch_id) q.set("branch_id", params.branch_id);
  if (params.target_visibility) q.set("target_visibility", params.target_visibility);
  if (params.save_id) q.set("save_id", params.save_id);
  if (params.active_actors) q.set("active_actors", params.active_actors);
  const qs = q.toString();
  return apiRequest<PreviewViewResponse>(`${BASE}/preview-view${qs ? `?${qs}` : ""}`);
}

// ---- 场次信令 ----

export function listSessionSignals(checkoutId: string): Promise<SessionSignalsResponse> {
  return apiRequest<SessionSignalsResponse>(`/api/v1/sessions/${encodeURIComponent(checkoutId)}/signals`);
}

// ---- 往来记录 ----

export function listInteractions(query: InteractionsQuery = {}): Promise<InteractionsResponse> {
  const q = new URLSearchParams();
  if (query.since_ms !== undefined) q.set("since_ms", String(query.since_ms));
  if (query.until_ms !== undefined) q.set("until_ms", String(query.until_ms));
  if (query.branch_id) q.set("branch_id", query.branch_id);
  if (query.kind) q.set("kind", query.kind);
  if (query.status) q.set("status", query.status);
  if (query.limit !== undefined) q.set("limit", String(query.limit));
  if (query.before_id !== undefined) q.set("before_id", String(query.before_id));
  const qs = q.toString();
  return apiRequest<InteractionsResponse>(`${BASE}/interactions${qs ? `?${qs}` : ""}`);
}

export function getInteractionsSummary(range: InteractionsSummaryRange = {}): Promise<InteractionsSummaryResponse> {
  const q = new URLSearchParams();
  if (range.since_ms !== undefined) q.set("since_ms", String(range.since_ms));
  if (range.until_ms !== undefined) q.set("until_ms", String(range.until_ms));
  if (range.last_ms !== undefined) q.set("last_ms", String(range.last_ms));
  const qs = q.toString();
  return apiRequest<InteractionsSummaryResponse>(`${BASE}/interactions/summary${qs ? `?${qs}` : ""}`);
}

// ---- 留言板 ----

export function listBoard(query: BoardListQuery = {}): Promise<BoardListResponse> {
  const q = new URLSearchParams();
  if (query.source_branch) q.set("source_branch", query.source_branch);
  if (query.target_branch) q.set("target_branch", query.target_branch);
  if (query.unread_only) q.set("unread_only", "true");
  if (query.since_ms !== undefined) q.set("since_ms", String(query.since_ms));
  if (query.until_ms !== undefined) q.set("until_ms", String(query.until_ms));
  if (query.limit !== undefined) q.set("limit", String(query.limit));
  if (query.before_id !== undefined) q.set("before_id", String(query.before_id));
  const qs = q.toString();
  return apiRequest<BoardListResponse>(`${BASE}/board${qs ? `?${qs}` : ""}`);
}

/** 取一条留言的附图。设了访问令牌时 `<img>` 标签带不上 Authorization 头，所以用请求取回来再转成对象地址；
 * 返回的地址用完要 `URL.revokeObjectURL`。 */
export async function fetchBoardImage(materialId: number): Promise<string> {
  const headers = new Headers();
  const token = getStoredToken();
  if (token) headers.set("Authorization", `Bearer ${token}`);
  const res = await fetch(`${BASE}/board/materials/${materialId}`, { headers });
  if (res.status === 401) {
    notifyAuthRequired("无效或缺失的 Bearer 访问令牌");
  }
  if (!res.ok) throw new Error(`取附图失败 (${res.status})`);
  return URL.createObjectURL(await res.blob());
}

// ---- 日程安排与定期日历 ----

export function getSchedule(params: {
  start_date?: string;
  end_date?: string;
  include_cancelled?: boolean;
} = {}): Promise<ScheduleResponse> {
  const q = new URLSearchParams();
  if (params.start_date) q.set("start_date", params.start_date);
  if (params.end_date) q.set("end_date", params.end_date);
  if (params.include_cancelled !== undefined) q.set("include_cancelled", String(params.include_cancelled));
  const qs = q.toString();
  return apiRequest<ScheduleResponse>(`${BASE}/schedule${qs ? `?${qs}` : ""}`);
}

export function createScheduleItem(payload: ScheduleItemCreateRequest): Promise<ScheduleItemResponse> {
  return apiRequest<ScheduleItemResponse>(`${BASE}/schedule`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function patchScheduleItem(itemId: number, payload: ScheduleItemPatchRequest): Promise<ScheduleItemResponse> {
  return apiRequest<ScheduleItemResponse>(`${BASE}/schedule/${itemId}`, {
    method: "PATCH",
    body: JSON.stringify(payload),
  });
}

export function deleteScheduleItem(itemId: number): Promise<OkResponse> {
  return apiRequest<OkResponse>(`${BASE}/schedule/${itemId}`, { method: "DELETE" });
}

export function upsertScheduleException(
  itemId: number,
  occurrenceDate: string,
  payload: ScheduleExceptionPutRequest,
): Promise<ScheduleExceptionResponse> {
  return apiRequest<ScheduleExceptionResponse>(
    `${BASE}/schedule/${itemId}/exceptions/${encodeURIComponent(occurrenceDate)}`,
    {
      method: "PUT",
      body: JSON.stringify(payload),
    },
  );
}

export function deleteScheduleException(itemId: number, occurrenceDate: string): Promise<OkResponse> {
  return apiRequest<OkResponse>(
    `${BASE}/schedule/${itemId}/exceptions/${encodeURIComponent(occurrenceDate)}`,
    { method: "DELETE" },
  );
}
