"""会话签出、心跳、实时信令与会话签入用例编排。

按场次启停接入端（直播宿主、游戏宿主）的签出/签入流程原先散落在 HTTP 路由层，
现收口为本模块的用例对象：调用方提交请求参数，拿回结果对象后再映射为响应契约。
本模块不包含任何 HTTP 传输细节（不依赖 fastapi，不抛 HTTP 异常），
事务统一由 ``MaiGODatabase.run`` 在用例边界提交，SSE 事件通过注入的通知回调发出。
"""

from __future__ import annotations

import sqlite3
import uuid
from dataclasses import dataclass, replace
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from maigo.core.context import ContextProjection, TopicProjection, ViewProjector
from maigo.core.ingest import EventIngestService
from maigo.core.identity import IdentityService
from maigo.core.models import (
    CheckinInput,
    CheckinResult,
    CheckoutInput,
    HeartbeatInput,
    HeartbeatResult,
    KnowledgeEntityDraft,
    KnowledgeRelationDraft,
    NewEpisodeRecord,
    NewExperienceEvent,
    SessionSignalRow,
    SignalPatchInput,
    SignalRelayInput,
    SignalRelayResult,
)
from maigo.core.privacy import allowed_visibilities, normalize_visibility, sanitize_for_model
from maigo.runtime import ClockMs
from maigo.storage import ActorRef, MaiGODatabase, is_valid_media_id
from maigo.storage.repos import (
    EpisodeRepo,
    ExperienceEventRepo,
    PersonaAnchorRepo,
    PersonRepo,
    SessionRepo,
    SessionSignalRepo,
    TopicSeedRepo,
)

# SSE 通知流的事件名常量（帧格式由 server 层的广播中心统一拼装）
EVENT_SESSION_SIGNAL = "session_signal"
EVENT_SIGNAL_UPDATED = "signal_updated"
EVENT_PRESENCE_UPDATED = "presence_updated"
EVENT_BRIEF_UPDATED = "brief_updated"

# 温和队列上限：同一活跃场次下未结案行动请求达到上限时提示稍后再递，避免把直播侧队列刷满
_MAX_ACTIVE_ACTION_SIGNALS = 5
_MAX_PENDING_IDEA_SIGNALS = 5

# 通知回调：向 SSE 广播中心投递事件名与数据帧（容器装配时注入，非阻塞同步调用）
Notifier = Callable[[str, Dict[str, Any]], None]


class SessionNotFoundError(Exception):
    """指定的签出场次不存在时由用例层抛出，由路由层映射为 404。"""


class SessionSignalNotFoundError(Exception):
    """指定的场次实时信令不存在（或不属于该场次）时由用例层抛出，由路由层映射为 404。"""


class InvalidMediaIdError(ValueError):
    """传入的临时中转媒体编号格式非法时抛出，由路由层映射为 400。"""


@dataclass(frozen=True)
class CheckoutResult:
    """会话签出结果：场次标识与投影器构建的完整快照。"""

    checkout_id: str
    projection: ContextProjection


# 下播小结各段上限：纪要截断防群消息过长，留单限条数防刷屏
_RECAP_OVERVIEW_MAX_CHARS = 500
_RECAP_CARRY_OVER_MAX_ITEMS = 3


def _compose_recap_content(
    *,
    title: str,
    started_at_ms: Optional[int],
    ended_at_ms: int,
    overview: str,
    carry_over: Sequence[str],
) -> str:
    """拼下播小结正文：开场句带时长，纪要与留单没有的段整段省略，供常驻端转述成自己的话。"""
    clean_title = title.strip() or "这场直播"
    parts: List[str] = []
    if started_at_ms is not None and ended_at_ms > started_at_ms:
        # 时长按整分钟四舍五入，至少 1 分钟，避免极短场次播出“0 分钟”
        minutes = max(1, round((ended_at_ms - started_at_ms) / 60_000))
        parts.append(f"「{clean_title}」已下播，本场共播约 {minutes} 分钟。")
    else:
        parts.append(f"「{clean_title}」已下播。")
    clean_overview = overview.strip()
    if clean_overview:
        parts.append(f"本场纪要：{clean_overview[:_RECAP_OVERVIEW_MAX_CHARS]}")
    listed = [item.strip() for item in carry_over[:_RECAP_CARRY_OVER_MAX_ITEMS] if item.strip()]
    if listed:
        joined = "；".join(f"{idx}）{item}" for idx, item in enumerate(listed, 1))
        parts.append(f"有 {len(listed)} 件事没办完、留到下次：{joined}。")
    return "\n".join(parts)


class SessionUseCases:
    """按场次启停接入端的签出、心跳、实时信令与签入用例编排。

    事务边界：每个用例方法内部通过 ``db.run`` 恰好承载一个写事务；
    SSE 事件在事务提交成功后经注入的 ``notifier`` 回调发出，时序与原先保持一致。
    """

    def __init__(
        self,
        *,
        db: MaiGODatabase,
        clock_ms: ClockMs,
        sessions_repo: SessionRepo,
        signals_repo: SessionSignalRepo,
        events_repo: ExperienceEventRepo,
        anchors_repo: PersonaAnchorRepo,
        topics_repo: TopicSeedRepo,
        persons_repo: PersonRepo,
        episodes_repo: EpisodeRepo,
        identity: IdentityService,
        ingest: EventIngestService,
        projector: ViewProjector,
        notifier: Notifier,
        recap_enabled: bool = True,
    ) -> None:
        self._recap_enabled = recap_enabled
        self._db = db
        self._clock_ms = clock_ms
        self._sessions_repo = sessions_repo
        self._signals_repo = signals_repo
        self._events_repo = events_repo
        self._anchors_repo = anchors_repo
        self._topics_repo = topics_repo
        self._persons_repo = persons_repo
        self._episodes_repo = episodes_repo
        self._identity = identity
        self._ingest = ingest
        self._projector = projector
        self._notifier = notifier

    def _sanitized_signal_row(self, sig: SessionSignalRow, known_external_ids: Sequence[str]) -> SessionSignalRow:
        """对信令记录的发起人、正文与回执字段做面向模型的脱敏，其余字段原样保留。"""
        return replace(
            sig,
            requester=sanitize_for_model(sig.requester, known_external_ids),
            content=sanitize_for_model(sig.content, known_external_ids),
            reply_note=sanitize_for_model(sig.reply_note, known_external_ids),
        )

    # ---- 会话签出 ----

    async def checkout(self, payload: CheckoutInput) -> CheckoutResult:
        """会话签出：登记场次、刷新分支状态并一次性构建整场所需快照。"""
        checkout_id = uuid.uuid4().hex
        vis = normalize_visibility(payload.visibility, default="public")

        def _create(conn: sqlite3.Connection) -> None:
            self._sessions_repo.create_checkout(
                conn,
                checkout_id=checkout_id,
                branch_id=payload.branch_id,
                external_session_id=payload.external_session_id,
                kind=payload.kind,
                title=payload.title,
                platform=payload.platform,
                room_id=payload.room_id,
                segment_title=payload.segment_title,
                save_id=payload.save_id,
                visibility=vis,
                phase=payload.phase,
                countdown_ends_at_ms=payload.countdown_ends_at_ms,
                stream_url=payload.stream_url,
            )
            self._sessions_repo.touch_branch(
                conn,
                branch_id=payload.branch_id,
                mode="session",
                status="live" if payload.kind == "live" else "rehearsal",
                detail={"checkout_id": checkout_id, "title": payload.title, "segment_title": payload.segment_title},
            )

        await self._db.run(_create)
        proj = await self._projector.build_context(
            branch_id=payload.branch_id,
            target_visibility=vis,
            save_id=payload.save_id,
            include_topics=True,
            include_directory=True,
            topic_limit=12,
        )
        if payload.kind == "live":
            self._notifier(
                EVENT_PRESENCE_UPDATED,
                {
                    "branch_id": payload.branch_id,
                    "live": True,
                    "phase": payload.phase,
                    "countdown_ends_at_ms": payload.countdown_ends_at_ms,
                    "stream_url": payload.stream_url,
                },
            )
        return CheckoutResult(checkout_id=checkout_id, projection=proj)

    # ---- 会话心跳 ----

    async def heartbeat(self, checkout_id: str, payload: HeartbeatInput) -> HeartbeatResult:
        """刷新进行中会话的状态心跳、实时近况与待聊话题消费，并带回未送达实时信令。

        执行顺序：实时近况先脱敏再覆盖写入 -> 更新心跳与待聊话题消费 -> 刷新分支状态
        -> 按游标拉取待处理/已投递的 ``to_live`` 信令作为 SSE 断连兜底。
        """
        known_ext_ids = await self._db.run(
            lambda conn: [item.external_id for item in self._persons_repo.list_all_identities(conn)]
        )

        def _op(
            conn: sqlite3.Connection,
        ) -> Tuple[Optional[str], str, int, List[SessionSignalRow], List[TopicProjection], Optional[Dict[str, Any]]]:
            live_status_dict: Optional[Dict[str, Any]] = None
            if payload.live_activity is not None:
                # 实时近况与身体负荷先脱敏再覆盖写入，不触碰日内时间线也不破坏稳定背景前缀缓存
                clean_act = sanitize_for_model(payload.live_activity.current_activity.strip(), known_ext_ids)
                clean_hl = [
                    sanitize_for_model(str(item).strip(), known_ext_ids)[:200]
                    for item in payload.live_activity.recent_highlights[-8:]
                    if str(item).strip()
                ]
                raw_load = str(payload.live_activity.attention_load or "medium").strip().lower()
                eff_load = raw_load if raw_load in ("low", "medium", "high") else "medium"
                raw_end_ms = payload.live_activity.last_speech_end_ms
                live_status_dict = {
                    "current_activity": clean_act[:240],
                    "recent_highlights": clean_hl,
                    "game": payload.live_activity.game.strip()[:64],
                    "updated_at_ms": int(payload.live_activity.updated_at_ms or self._clock_ms()),
                    "speaking": bool(payload.live_activity.speaking),
                    "hands_busy": bool(payload.live_activity.hands_busy),
                    "attention_load": eff_load,
                    "last_speech_end_ms": int(raw_end_ms) if raw_end_ms is not None else None,
                }

            prev_sess = self._sessions_repo.get_checkout(conn, checkout_id)
            sess = self._sessions_repo.update_heartbeat(
                conn,
                checkout_id=checkout_id,
                segment_title=payload.segment_title,
                save_id=payload.save_id,
                title=payload.title,
                live_status=live_status_dict,
                phase=payload.phase,
                countdown_ends_at_ms=payload.countdown_ends_at_ms,
                stream_url=payload.stream_url,
                external_session_id=payload.external_session_id,
                started_at_ms=payload.started_at_ms,
            )
            if sess is None:
                return None, "", 0, [], [], None
            consumed = 0
            for seed_id in payload.consumed_seed_ids:
                if self._topics_repo.mark_consumed(conn, topic_id=seed_id, branch_id=sess.branch_id) is not None:
                    consumed += 1
            # 彩排/游戏场次活跃期间保持 rehearsal 状态，不覆写成 idle，方便其他端区分“正在玩游戏”与离线
            branch_status = "live" if (sess.active and sess.kind == "live") else ("rehearsal" if sess.active else "idle")
            self._sessions_repo.touch_branch(
                conn,
                branch_id=sess.branch_id,
                mode="session",
                status=branch_status,
                detail={"checkout_id": checkout_id, "segment_title": sess.segment_title},
            )
            # 按游标拉取自 last_signal_id 以来的待处理/已投递 to_live 实时信令，作为 SSE 断连兜底
            raw_signals = self._signals_repo.list_signals(
                conn,
                checkout_id=checkout_id,
                direction="to_live",
                after_id=payload.last_signal_id,
                statuses=("pending", "delivered"),
                limit=20,
            )
            out_signals = [self._sanitized_signal_row(s, known_ext_ids) for s in raw_signals]

            # 若直播端请求增量待聊话题：仅返回 id 大于游标的非本端话题。
            # 可见性按公开直播口径放开 public 与 group 两级（与签出快照、上下文拉取同口径）：
            # 公开场合本就允许看到脱敏后的群聊话题，否则播中群聊反馈到不了直播端；
            # 涉及具体群友的话题（peer 强制不跨端）、传闻（不上公开场合）与未授权话题
            # （cross_branch_allowed=0）仍由话题池自身的跨端守卫拦截，private 照旧不可见。
            fresh_topics: List[TopicProjection] = []
            if payload.include_fresh_topics and sess.active:
                sess_branch = sess.branch_id.strip().lower()
                now_val = int(self._clock_ms())
                pool = self._topics_repo.list_available_for_branch(
                    conn,
                    branch_id=sess.branch_id,
                    visibilities=allowed_visibilities("public"),
                    now_override_ms=now_val,
                    target_visibility="public",
                    limit=12,
                )
                candidates = [
                    topic
                    for topic in pool
                    if topic.id > int(payload.last_topic_id)
                    and topic.source_branch.strip().lower() != sess_branch
                ]
                candidates.sort(key=lambda t: t.id)
                fresh_topics = [
                    self._projector.to_topic_projection(
                        topic,
                        branch_id=sess.branch_id,
                        all_ext_ids=known_ext_ids,
                    )
                    for topic in candidates[:3]
                ]

            # 直播阶段或候场倒计时变更时发一条 presence_updated，让订阅 SSE 的其他端同步感知
            presence_event: Optional[Dict[str, Any]] = None
            if (
                sess.kind == "live"
                and prev_sess is not None
                and (
                    sess.phase != prev_sess.phase
                    or sess.countdown_ends_at_ms != prev_sess.countdown_ends_at_ms
                    or sess.stream_url != prev_sess.stream_url
                )
            ):
                presence_event = {
                    "branch_id": sess.branch_id,
                    "live": True,
                    "phase": sess.phase,
                    "countdown_ends_at_ms": sess.countdown_ends_at_ms,
                    "stream_url": sess.stream_url,
                }

            # 场次标题取心跳覆盖后的标题，缺省回退分段标题，供往来要点与响应使用
            session_title = sess.title or sess.segment_title
            return sess.branch_id, session_title, consumed, out_signals, fresh_topics, presence_event

        branch_id, session_title, consumed_count, pending_signals, fresh_topics, presence_event = await self._db.run(_op)
        if branch_id is None:
            raise SessionNotFoundError(checkout_id)
        if presence_event is not None:
            self._notifier(EVENT_PRESENCE_UPDATED, presence_event)
        return HeartbeatResult(
            checkout_id=checkout_id,
            consumed_count=consumed_count,
            pending_signals=pending_signals,
            branch_id=branch_id,
            session_title=session_title,
            fresh_topics=fresh_topics,
        )

    # ---- 实时信令 ----

    async def relay_signal(self, payload: SignalRelayInput) -> SignalRelayResult:
        """实时信令投递：定位活跃场次、脱敏与限流落盘、离线转约定并广播 SSE。

        执行顺序：内容脱敏与空校验 -> 定位目标场次（显式指定或跨分支取活跃场次）
        -> 无活跃场次且为行动请求时自动落为待兑现约定 -> 队列上限校验 -> 幂等写入信令
        -> 事务提交成功后广播 ``session_signal`` 事件。
        """
        source_branch = payload.source_branch.strip().lower()
        vis = normalize_visibility(payload.visibility, default="group")

        def _op(conn: sqlite3.Connection) -> Tuple[SignalRelayResult, Optional[Dict[str, Any]]]:
            known_ext_ids = [item.external_id for item in self._persons_repo.list_all_identities(conn)]
            clean_content = sanitize_for_model(payload.content.strip(), known_ext_ids)
            clean_requester = sanitize_for_model(payload.requester.strip(), known_ext_ids)
            if not clean_content:
                return SignalRelayResult(
                    ok=False, live=False, queued=False, reason="empty_content", message="事项内容不能为空"
                ), None

            target_sess = None
            if payload.explicit_checkout_id:
                target_sess = self._sessions_repo.get_checkout(conn, payload.explicit_checkout_id)
                if target_sess is None:
                    raise SessionNotFoundError(payload.explicit_checkout_id)
            else:
                for active in self._sessions_repo.list_active_checkouts(conn):
                    if active.branch_id.strip().lower() != source_branch:
                        target_sess = active
                        break

            # 无活跃直播场次时：若为 to_live 行动请求且允许兜底，自动落为正式跨端待兑现约定，绝不静默丢单
            if target_sess is None or not target_sess.active:
                if payload.direction == "to_live" and payload.kind == "action" and payload.fallback_to_promise:
                    now = int(self._clock_ms())
                    idem = payload.idempotency_key.strip() or f"offline-relay-{source_branch}-{uuid.uuid4().hex[:10]}"
                    ev_res = self._events_repo.ingest_batch(
                        conn,
                        [
                            NewExperienceEvent(
                                idempotency_key=idem,
                                branch_id=source_branch,
                                occurred_at_ms=now,
                                kind="promise_update",
                                actor_role="self",
                                visibility=vis,
                                context_scope=payload.source_scope,
                                summary=clean_content[:400],
                                verbatim=clean_content[:1000],
                                metadata={"promise_action": "open", "promise_content": clean_content[:400]},
                            )
                        ],
                    )
                    # 若已绑定跨端人物（或点名了某人），绑定到对应对象，确保仅向该对象或本人提醒
                    resolved_pid = self._identity.resolve_target_person_id_sync(
                        conn,
                        text=f"{clean_content}\n{clean_requester}",
                    )
                    existing_prom = self._anchors_repo.find_by_content(
                        conn, anchor_type="promise", content=clean_content[:400]
                    )
                    if existing_prom is not None:
                        prom_id = existing_prom.id
                        if existing_prom.target_person_id is None and resolved_pid is not None:
                            self._anchors_repo.update(conn, existing_prom.id, target_person_id=resolved_pid)
                    else:
                        src_eid = ev_res.inserted_ids[0] if ev_res.inserted_ids else None
                        created_prom = self._anchors_repo.create(
                            conn,
                            anchor_type="promise",
                            content=clean_content[:400],
                            verbatim=clean_content[:1000],
                            source_event_id=src_eid,
                            branch_id=source_branch,
                            visibility=vis,
                            target_person_id=resolved_pid,
                            status="open",
                            note=f"离线行动请求，来自{clean_requester}" if clean_requester and vis != "private" else "",
                        )
                        prom_id = created_prom.id
                    return (
                        SignalRelayResult(
                            ok=True,
                            live=False,
                            queued=False,
                            saved_as_promise=True,
                            promise_id=prom_id,
                            message="当前没有进行中的直播，已记入待兑现约定，下次开播会自动带上。",
                        ),
                        None,
                    )
                return (
                    SignalRelayResult(
                        ok=True,
                        live=False,
                        queued=False,
                        reason="no_active_session",
                        message="当前没有进行中的直播场次。",
                    ),
                    None,
                )

            # 温和队列上限：行动请求与轻想法分别限流，互不挤占；idea 离线不落约定、下播也不转正
            if payload.direction == "to_live" and payload.kind == "action":
                active_cnt = self._signals_repo.count_active_actions(conn, checkout_id=target_sess.checkout_id)
                if active_cnt >= _MAX_ACTIVE_ACTION_SIGNALS:
                    return (
                        SignalRelayResult(
                            ok=False,
                            live=True,
                            queued=False,
                            reason="queue_full",
                            checkout_id=target_sess.checkout_id,
                            message=f"直播手头待办较多（已有 {active_cnt} 件未结案），先等消化一件再递。",
                        ),
                        None,
                    )
            elif payload.direction == "to_live" and payload.kind == "idea":
                idea_cnt = self._signals_repo.count_pending_ideas(conn, checkout_id=target_sess.checkout_id)
                if idea_cnt >= _MAX_PENDING_IDEA_SIGNALS:
                    return (
                        SignalRelayResult(
                            ok=False,
                            live=True,
                            queued=False,
                            reason="idea_queue_full",
                            checkout_id=target_sess.checkout_id,
                            message="直播那边刚收到不少群友点子还没看过来，稍后再递新想法。",
                        ),
                        None,
                    )

            clean_media = payload.media_id.strip()
            if clean_media and not is_valid_media_id(clean_media):
                raise InvalidMediaIdError("非法的 media_id 格式")

            # 隐私隔离：私聊发往公开直播时剥离具体发起人称呼，避免在公开直播间暴露私聊身份
            stored_requester = "" if (vis == "private" and target_sess.visibility == "public") else clean_requester
            # 轻量想法（idea）不触发完成后强制回执，仅作直播侧参考灵感
            effective_reply_back = False if payload.kind == "idea" else payload.reply_back
            sig_row, created = self._signals_repo.create_signal(
                conn,
                checkout_id=target_sess.checkout_id,
                direction=payload.direction,
                kind=payload.kind,
                source_branch=source_branch,
                source_scope=payload.source_scope,
                target_branch=payload.target_branch
                or (target_sess.branch_id if payload.direction == "to_live" else ""),
                target_scope=payload.target_scope,
                visibility=vis,
                requester=stored_requester,
                content=clean_content,
                media_id=clean_media,
                reply_back=effective_reply_back,
                idempotency_key=payload.idempotency_key,
            )
            sig_out = self._sanitized_signal_row(sig_row, known_ext_ids)
            sse_data = (
                {
                    "checkout_id": target_sess.checkout_id,
                    "signal_id": sig_row.id,
                    "direction": sig_row.direction,
                    "kind": sig_row.kind,
                    "target_branch": sig_row.target_branch,
                    "source_branch": sig_row.source_branch,
                }
                if created
                else None
            )
            return (
                SignalRelayResult(
                    ok=True,
                    live=True,
                    queued=True,
                    checkout_id=target_sess.checkout_id,
                    signal=sig_out,
                    message=f"已实时送达进行中的场次（信令 #{sig_row.id}）。",
                ),
                sse_data,
            )

        resp, sse_data = await self._db.run(_op)
        if sse_data is not None:
            self._notifier(EVENT_SESSION_SIGNAL, sse_data)
        return resp

    async def list_signals(
        self,
        checkout_id: str,
        *,
        direction: Optional[str],
        after_id: int,
        statuses: Optional[Sequence[str]],
        limit: int,
    ) -> List[SessionSignalRow]:
        """按游标与方向增量拉取指定场次的脱敏实时信令列表。"""
        known_ext_ids = await self._db.run(
            lambda conn: [item.external_id for item in self._persons_repo.list_all_identities(conn)]
        )

        def _op(conn: sqlite3.Connection) -> List[SessionSignalRow]:
            sess = self._sessions_repo.get_checkout(conn, checkout_id)
            if sess is None:
                raise SessionNotFoundError(checkout_id)
            rows = self._signals_repo.list_signals(
                conn,
                checkout_id=checkout_id,
                direction=direction,
                after_id=after_id,
                statuses=list(statuses) if statuses else None,
                limit=limit,
            )
            return [self._sanitized_signal_row(r, known_ext_ids) for r in rows]

        return await self._db.run(_op)

    async def patch_signal(self, checkout_id: str, signal_id: int, payload: SignalPatchInput) -> SessionSignalRow:
        """更新信令状态与回执说明；完成行动请求时顺带写入场次实时进展并广播状态变更。"""
        known_ext_ids = await self._db.run(
            lambda conn: [item.external_id for item in self._persons_repo.list_all_identities(conn)]
        )

        def _op(conn: sqlite3.Connection) -> Tuple[SessionSignalRow, Optional[Dict[str, Any]]]:
            existing = self._signals_repo.get_signal(conn, signal_id)
            if existing is None or existing.checkout_id != checkout_id:
                raise SessionSignalNotFoundError(str(signal_id))
            clean_note = (
                sanitize_for_model(payload.reply_note.strip(), known_ext_ids)
                if payload.reply_note is not None
                else None
            )
            clean_media: Optional[str] = None
            if payload.media_id is not None:
                candidate = payload.media_id.strip()
                if candidate and not is_valid_media_id(candidate):
                    raise InvalidMediaIdError("非法的 media_id 格式")
                clean_media = candidate
            updated = self._signals_repo.update_signal(
                conn,
                signal_id,
                status=payload.status,
                reply_note=clean_note,
                media_id=clean_media,
                mark_notified=payload.mark_notified,
            )
            assert updated is not None
            # 完成一项行动请求后顺手写入场次实时进展，方便群聊侧第一时间知情
            if payload.status == "done":
                hl_text = clean_note or f"已完成：{updated.content}"
                self._sessions_repo.append_live_highlight(conn, checkout_id=checkout_id, highlight=hl_text[:160])
            sse_event: Optional[Dict[str, Any]] = None
            if payload.status in ("accepted", "done", "deferred"):
                sse_event = {
                    "checkout_id": checkout_id,
                    "signal_id": updated.id,
                    "direction": updated.direction,
                    "status": updated.status,
                    "reply_back": updated.reply_back,
                    "source_branch": updated.source_branch,
                    "target_branch": updated.target_branch,
                }
            return self._sanitized_signal_row(updated, known_ext_ids), sse_event

        out, sse_event = await self._db.run(_op)
        if sse_event is not None:
            self._notifier(EVENT_SIGNAL_UPDATED, sse_event)
        return out

    # ---- 会话签入 ----

    async def checkin(self, payload: CheckinInput) -> CheckinResult:
        """会话签入：单事务写入本场纪要、约定状态、实体关系与存档更新。

        执行顺序：读取签出场次 -> 显式丢弃（``discarded=true``）仅结束会话不污染时间线
        -> 否则（含未丢弃的彩排场）映射 L1 纪要事件、L0 原件记录与 L2 实体社交事实后单事务写入
        （含约定增改、待聊话题消费、存档摘要与未结案行动请求自动转正）-> 正式直播场追加一条
        下播小结信令（``from_live``/``recap``，纯拼装不调模型，供常驻端在群里转述本场），
        最后结束场次；小结信令在事务提交后广播。
        """
        session = await self._db.run(lambda conn: self._sessions_repo.get_checkout(conn, payload.checkout_id))
        if session is None:
            raise SessionNotFoundError(payload.checkout_id)

        if payload.discarded:

            def _finish_only(conn: sqlite3.Connection) -> None:
                # 显式丢弃的场次只结束会话并置分支离线，不写任何经历记录
                self._sessions_repo.finish_checkout(conn, checkout_id=payload.checkout_id)
                self._sessions_repo.touch_branch(conn, branch_id=session.branch_id, mode="session", status="offline")

            await self._db.run(_finish_only)
            return CheckinResult(
                checkout_id=payload.checkout_id,
                branch_id=session.branch_id,
                ignored_rehearsal=True,
                session_title=session.title or session.segment_title,
            )

        # 先将本场 L1 纪要映射为幂等原始事件，同步拆出 L0 原件书库记录
        # （玩家互动不再写入 L1 experience_events，避免空壳 greet/gift 噪音污染日内时间线）
        events_to_ingest: List[NewExperienceEvent] = []
        records_to_ingest: List[NewEpisodeRecord] = []
        target_save = payload.save_id or session.save_id

        for idx, line in enumerate(payload.archive_lines):
            line_save = line.save_id or target_save
            events_to_ingest.append(
                NewExperienceEvent(
                    idempotency_key=f"checkin-{payload.checkout_id}-arc-{idx}",
                    branch_id=session.branch_id,
                    occurred_at_ms=payload.ended_at_ms,
                    kind="milestone",
                    actor_role="self",
                    visibility=session.visibility,
                    context_scope=f"{session.platform}:{session.room_id}",
                    summary=line.title,
                    verbatim=line.verbatim,
                    save_id=line_save,
                    metadata={"highlight": line.highlight, "topic_title": line.title},
                )
            )
            records_to_ingest.append(
                NewEpisodeRecord(
                    idempotency_key=f"checkin-{payload.checkout_id}-arc-{idx}",
                    episode_id=None,
                    branch_id=session.branch_id,
                    record_type="archive_line",
                    actor_role="self",
                    visibility=session.visibility,
                    occurred_at_ms=payload.ended_at_ms,
                    save_id=line_save,
                    title=line.title,
                    content=line.verbatim.strip() or line.title,
                    verbatim=line.verbatim,
                    metadata={"highlight": line.highlight},
                )
            )

        for rec in payload.archive_records:
            records_to_ingest.append(
                NewEpisodeRecord(
                    idempotency_key=rec.idempotency_key,
                    episode_id=None,
                    branch_id=session.branch_id,
                    record_type=rec.record_type,
                    actor_role=rec.actor_role,
                    visibility=normalize_visibility(rec.visibility, default=session.visibility),
                    occurred_at_ms=rec.occurred_at_ms,
                    save_id=rec.save_id or target_save,
                    title=rec.title,
                    content=rec.content,
                    verbatim=rec.verbatim,
                    metadata=rec.metadata,
                )
            )

        if payload.overview.strip():
            events_to_ingest.append(
                NewExperienceEvent(
                    idempotency_key=f"checkin-{payload.checkout_id}-overview",
                    branch_id=session.branch_id,
                    occurred_at_ms=payload.ended_at_ms,
                    kind="milestone",
                    actor_role="self",
                    visibility=session.visibility,
                    context_scope=f"{session.platform}:{session.room_id}",
                    summary=payload.overview.strip(),
                    verbatim=payload.overview.strip(),
                    save_id=target_save,
                    metadata={"session_overview": True},
                )
            )

        relations_to_ingest: List[KnowledgeRelationDraft] = list(payload.social_facts)
        for idx, inter in enumerate(payload.interactions):
            fact_text = inter.fact.strip() or inter.summary.strip()
            if not fact_text:
                continue
            plat_lower = inter.platform.strip().lower()
            relations_to_ingest.append(
                KnowledgeRelationDraft(
                    idempotency_key=f"checkin-{payload.checkout_id}-int-{idx}",
                    subject=KnowledgeEntityDraft(
                        entity_type="player" if plat_lower == "minecraft" else "person",
                        canonical_key=f"{plat_lower}:{inter.external_id.strip()}",
                        name=inter.display_name.strip() or inter.external_id.strip(),
                        platform=inter.platform,
                        external_id=inter.external_id,
                        save_id=target_save,
                        visibility=inter.visibility,
                        seen_at_ms=payload.ended_at_ms,
                    ),
                    predicate=inter.kind.strip() or "interacted_with",
                    fact_text=fact_text,
                    visibility=inter.visibility,
                    save_id=target_save,
                    occurred_at_ms=payload.ended_at_ms,
                )
            )

        def _apply(conn: sqlite3.Connection) -> Tuple[int, int, int, int, List[Tuple[str, int, str]]]:
            # 1. 登记或更新 L0 场次目录；服务端游玩与彩排场次落为 game，避免在稳定背景与直播检索里被错当成正式直播
            is_game_session = (
                session.kind == "rehearsal"
                or session.platform.strip().lower() == "minecraft"
                or session.branch_id.strip().lower() in ("maicraft", "mc_runner")
            )
            ep_kind = "game" if is_game_session else "live"
            ep_row = self._episodes_repo.upsert_episode(
                conn,
                branch_id=session.branch_id,
                external_episode_id=session.external_session_id,
                kind=ep_kind,
                title=session.title,
                platform=session.platform,
                save_id=target_save,
                visibility=session.visibility,
                started_at_ms=session.started_at_ms,
                ended_at_ms=payload.ended_at_ms,
                overview=payload.overview.strip(),
                metadata={"checkout_id": payload.checkout_id, "room_id": session.room_id},
            )
            to_embed: List[Tuple[str, int, str]] = []
            if ep_row.overview:
                to_embed.append(("episode", ep_row.id, f"{ep_row.title} {ep_row.overview}".strip()))

            # 2. 写入 L1 场次主线事件
            ing = self._events_repo.ingest_batch(conn, events_to_ingest)

            # 3. 写入 L0 原件书库记录并挂接本场 episode_id
            bound_records = [replace(r, episode_id=ep_row.id) if r.episode_id is None else r for r in records_to_ingest]
            rec_ing = self._episodes_repo.ingest_records(conn, bound_records)
            for rid in rec_ing.inserted_ids:
                saved_rec = self._episodes_repo.get_record_by_id(conn, rid)
                if saved_rec is not None:
                    text = f"{saved_rec.title} {saved_rec.content}".strip()
                    if text:
                        to_embed.append(("record", saved_rec.id, text))

            # 4. 本场人物互动写入跨端人物履历与 L2 实体关系图谱（自动跳过遗忘账号）
            for inter in payload.interactions:
                self._identity.record_event_actors_sync(
                    conn,
                    event_id=None,
                    branch_id=session.branch_id,
                    visibility=inter.visibility,
                    summary=inter.fact.strip() or inter.summary.strip(),
                    occurred_at_ms=payload.ended_at_ms,
                    actors=[
                        ActorRef(
                            platform=inter.platform, external_id=inter.external_id, display_name=inter.display_name
                        )
                    ],
                )
            stats = self._ingest.write_knowledge(
                conn,
                branch_id=session.branch_id,
                entities=(),
                relations=relations_to_ingest,
                default_episode_id=ep_row.id,
            )
            to_embed.extend(stats.to_embed)

            updated_promises = 0
            for p_idx, prom in enumerate(payload.promises):
                if prom.anchor_id is not None:
                    target_row = self._anchors_repo.get_by_id(conn, prom.anchor_id)
                    if target_row is not None and target_row.anchor_type == "promise":
                        self._anchors_repo.update(
                            conn,
                            prom.anchor_id,
                            status=prom.status,
                            note=prom.note or target_row.note,
                        )
                        updated_promises += 1
                    continue
                existing = self._anchors_repo.find_similar(conn, anchor_type="promise", content=prom.content)
                if existing is not None:
                    self._anchors_repo.update(conn, existing.id, status=prom.status, note=prom.note or existing.note)
                    updated_promises += 1
                elif prom.verbatim.strip():
                    # 新增或更新的约定须先记录可核验的 self 原始事件（观点与约定只从本人发言提取）
                    ev_res = self._events_repo.ingest_batch(
                        conn,
                        [
                            NewExperienceEvent(
                                idempotency_key=f"checkin-{payload.checkout_id}-prom-{p_idx}",
                                branch_id=session.branch_id,
                                occurred_at_ms=payload.ended_at_ms,
                                kind="promise_update",
                                actor_role="self",
                                visibility=session.visibility,
                                summary=prom.content,
                                verbatim=prom.verbatim,
                                save_id=prom.save_id or target_save,
                                metadata={
                                    "promise_action": prom.status,
                                    "promise_content": prom.content,
                                    "note": prom.note,
                                },
                            )
                        ],
                    )
                    if ev_res.inserted_ids:
                        resolved_pid = getattr(prom, "target_person_id", None)
                        if resolved_pid is None:
                            resolved_pid = self._identity.resolve_target_person_id_sync(
                                conn,
                                text=f"{prom.content}\n{prom.note}",
                            )
                        self._anchors_repo.create(
                            conn,
                            anchor_type="promise",
                            content=prom.content,
                            verbatim=prom.verbatim,
                            source_event_id=ev_res.inserted_ids[0],
                            branch_id=session.branch_id,
                            visibility=session.visibility,
                            save_id=prom.save_id or target_save,
                            target_person_id=resolved_pid,
                            status=prom.status,
                            note=prom.note,
                        )
                        updated_promises += 1

            for seed_id in payload.consumed_seed_ids:
                self._topics_repo.mark_consumed(conn, topic_id=seed_id, branch_id=session.branch_id)

            if target_save and (payload.save_summary.strip() or payload.overview.strip()):
                self._sessions_repo.upsert_save_state(
                    conn,
                    save_id=target_save,
                    branch_id=session.branch_id,
                    summary=payload.save_summary.strip() or payload.overview.strip(),
                )

            # 5. 下播兜底：本场未完成的实时行动请求自动转正为跨端待兑现约定，避免下播丢单
            unfulfilled = self._signals_repo.list_unfulfilled_actions(conn, checkout_id=payload.checkout_id)
            recap_carry_over: List[str] = []
            for sig in unfulfilled:
                if sig.status != "deferred":
                    self._signals_repo.update_signal(conn, sig.id, status="expired")
                existing_prom = self._anchors_repo.find_by_content(conn, anchor_type="promise", content=sig.content)
                if existing_prom is None:
                    ev_sig = self._events_repo.ingest_batch(
                        conn,
                        [
                            NewExperienceEvent(
                                idempotency_key=f"checkin-{payload.checkout_id}-sig-prom-{sig.id}",
                                branch_id=sig.source_branch,
                                occurred_at_ms=sig.created_at_ms,
                                kind="promise_update",
                                actor_role="self",
                                visibility=sig.visibility,
                                context_scope=sig.source_scope,
                                summary=sig.content[:400],
                                verbatim=sig.content[:1000],
                                save_id=target_save,
                                metadata={"promise_action": "open", "promise_content": sig.content[:400]},
                            )
                        ],
                    )
                    src_eid = ev_sig.inserted_ids[0] if ev_sig.inserted_ids else None
                    note_text = sig.reply_note or "上场直播结束前未及办完，留待下场继续"
                    resolved_pid = self._identity.resolve_target_person_id_sync(
                        conn,
                        text=f"{sig.content}\n{sig.requester}\n{note_text}",
                    )
                    self._anchors_repo.create(
                        conn,
                        anchor_type="promise",
                        content=sig.content[:400],
                        verbatim=sig.content[:1000],
                        source_event_id=src_eid,
                        branch_id=sig.source_branch,
                        visibility=sig.visibility,
                        save_id=target_save,
                        target_person_id=resolved_pid,
                        status="open",
                        note=note_text[:400],
                    )
                    updated_promises += 1
                    # 本次新转正的留单进下播小结；已有同文约定的不重复列，免得群里翻旧账
                    recap_carry_over.append(sig.content[:120])

            # 6. 下播小结：正式直播签入后生成一条 from_live/recap 信令，供常驻端在群里说一场播了啥。
            # 只认正式直播（彩排与游戏游玩场次是 rehearsal），作废场不经过这里；
            # 内容纯拼装（标题时长 + 签入纪要 + 转正留单），不调模型；幂等键防重复签入重发
            recap_row: Optional[SessionSignalRow] = None
            if self._recap_enabled and session.kind == "live":
                recap_row = self._signals_repo.create_signal(
                    conn,
                    checkout_id=payload.checkout_id,
                    direction="from_live",
                    kind="recap",
                    source_branch=session.branch_id,
                    source_scope=f"{session.platform}:{session.room_id}",
                    visibility=session.visibility,
                    content=_compose_recap_content(
                        title=session.title or session.segment_title,
                        started_at_ms=session.started_at_ms,
                        ended_at_ms=payload.ended_at_ms,
                        overview=payload.overview,
                        carry_over=recap_carry_over,
                    ),
                    reply_back=False,
                    idempotency_key=f"checkin-{payload.checkout_id}-recap",
                )[0]

            self._sessions_repo.finish_checkout(conn, checkout_id=payload.checkout_id)
            self._sessions_repo.touch_branch(conn, branch_id=session.branch_id, mode="session", status="offline")
            return (
                len(ing.inserted_ids),
                len(rec_ing.inserted_ids),
                stats.relations_accepted,
                updated_promises,
                to_embed,
                recap_row,
            )

        (
            ingested_count,
            records_count,
            relations_count,
            updated_promises,
            to_embed,
            recap_row,
        ) = await self._db.run(_apply)
        if recap_row is not None:
            # 小结信令随签入事务落库后立即广播，让订阅 SSE 的常驻端秒级拉走并触发发声
            self._notifier(
                EVENT_SESSION_SIGNAL,
                {
                    "checkout_id": payload.checkout_id,
                    "signal_id": recap_row.id,
                    "direction": recap_row.direction,
                    "kind": recap_row.kind,
                    "target_branch": recap_row.target_branch,
                    "source_branch": recap_row.source_branch,
                },
            )
        return CheckinResult(
            checkout_id=payload.checkout_id,
            branch_id=session.branch_id,
            session_title=session.title or session.segment_title,
            ingested_events=ingested_count,
            ingested_records=records_count,
            ingested_relations=relations_count,
            updated_promises=updated_promises,
            to_embed=to_embed,
        )
