"""按场次启停接入端的会话签出、心跳同步与签入路由（``/api/v1/sessions/*``）。

本模块只做薄适配：解析请求契约 -> 调用 core 的会话用例 -> 把结果对象映射为响应；
编排逻辑、事务边界与 SSE 事件发射收口在 ``maigo.core.sessions``。
"""

from __future__ import annotations

from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query

from maigo.core.interactions import (
    KIND_CHECKIN,
    KIND_CHECKOUT,
    KIND_HEARTBEAT,
    KIND_PROMISE,
    KIND_SIGNAL,
    SIGNAL_KIND_LABELS,
    SIGNAL_STATUS_LABELS,
    note_interaction,
)
from maigo.core.models import (
    CheckinArchiveLine,
    CheckinInput,
    CheckinInteraction,
    CheckinPromise,
    CheckinRecordDraft,
    CheckoutInput,
    HeartbeatInput,
    KnowledgeEntityDraft,
    KnowledgeRelationDraft,
    LiveActivityInput,
    SessionSignalRow,
    SignalPatchInput,
    SignalRelayInput,
    SignalRelayResult,
)
from maigo.core.sessions import (
    EVENT_BRIEF_UPDATED,
    EVENT_PRESENCE_UPDATED,
    InvalidMediaIdError,
    SessionNotFoundError,
    SessionSignalNotFoundError,
    SessionUseCases,
)
from maigo.core.privacy import branch_label
from maigo.server.auth import CtxDep, require_auth
from maigo.server.schemas import (
    AnchorProjectionOut,
    CheckinRequest,
    CheckinResponse,
    CheckoutRequest,
    CheckoutResponse,
    HeartbeatRequest,
    HeartbeatResponse,
    KnowledgeEntityIn,
    KnowledgeRelationIn,
    PersonDirectoryEntryOut,
    PromiseResolveRequest,
    PromiseResolveResponse,
    RelaySignalResponse,
    SessionSignalIn,
    SessionSignalOut,
    SessionSignalPatchIn,
    SessionSignalsListOut,
    to_board_message_out,
    to_schedule_projection_out,
    to_topic_projection_out,
)

router = APIRouter(dependencies=[Depends(require_auth)])


def _signal_row_to_out(sig: SessionSignalRow) -> SessionSignalOut:
    """将已脱敏的信令记录映射为响应契约（脱敏已在用例层完成）。"""
    return SessionSignalOut(
        id=sig.id,
        checkout_id=sig.checkout_id,
        direction=sig.direction,
        kind=sig.kind,
        source_branch=sig.source_branch,
        source_scope=sig.source_scope,
        target_branch=sig.target_branch,
        target_scope=sig.target_scope,
        visibility=sig.visibility,
        requester=sig.requester,
        content=sig.content,
        media_id=sig.media_id,
        reply_back=sig.reply_back,
        status=sig.status,
        reply_note=sig.reply_note,
        notified_at_ms=sig.notified_at_ms,
        created_at_ms=sig.created_at_ms,
        updated_at_ms=sig.updated_at_ms,
    )


def _entity_in_to_draft(ent: KnowledgeEntityIn) -> KnowledgeEntityDraft:
    """把实体节点入站契约转换为用例层草稿（字段一一对应，不做业务处理）。"""
    return KnowledgeEntityDraft(
        entity_type=ent.entity_type,
        canonical_key=ent.canonical_key,
        name=ent.name,
        platform=ent.platform,
        external_id=ent.external_id,
        save_id=ent.save_id,
        visibility=ent.visibility,
        summary=ent.summary,
        aliases=list(ent.aliases),
        attributes=dict(ent.attributes),
        seen_at_ms=ent.seen_at_ms,
    )


def _relation_in_to_draft(rel: KnowledgeRelationIn) -> KnowledgeRelationDraft:
    """把关系事实边入站契约转换为用例层草稿（含主语/宾语节点递归转换）。"""
    return KnowledgeRelationDraft(
        idempotency_key=rel.idempotency_key,
        subject=_entity_in_to_draft(rel.subject),
        predicate=rel.predicate,
        object_entity=_entity_in_to_draft(rel.object_entity) if rel.object_entity is not None else None,
        object_text=rel.object_text,
        fact_text=rel.fact_text,
        quote=rel.quote,
        visibility=rel.visibility,
        save_id=rel.save_id,
        external_episode_id=rel.external_episode_id,
        confidence=rel.confidence,
        status=rel.status,
        occurred_at_ms=rel.occurred_at_ms,
    )


def _use_cases(ctx: CtxDep) -> SessionUseCases:
    """从请求上下文取出会话用例对象（依赖注入的便捷别名）。"""
    return ctx.session_use_cases


def _clip_text(text: str, limit: int) -> str:
    """往来要点里要放的文字截到指定长度，免得一条很长的话把一行撑开。"""
    return text.strip()[:limit]


def _clip_session_title(title: str) -> str:
    """场次标题放进往来要点前截到 40 字：标题是端自己填的，可能很长。"""
    return _clip_text(title, 40)


@router.post("/api/v1/sessions/checkout", response_model=CheckoutResponse)
async def checkout_session(
    payload: CheckoutRequest,
    ctx: CtxDep,
) -> CheckoutResponse:
    """会话签出：一次性返回稳定背景、实时动态、待兑现约定、待聊话题与跨端人物目录。"""
    # 往来要点：“{场次种类} · {标题}”；没有总标题时用这一场的分段标题
    kind_label = "彩排" if payload.kind == "rehearsal" else "直播"
    session_title = _clip_session_title(payload.title) or _clip_session_title(payload.segment_title)
    summary = f"{kind_label} · {session_title}" if session_title else kind_label
    note_interaction(kind=KIND_CHECKOUT, branch_id=payload.branch_id, scope=payload.visibility, summary=summary)
    result = await _use_cases(ctx).checkout(
        CheckoutInput(
            branch_id=payload.branch_id,
            external_session_id=payload.external_session_id,
            kind=payload.kind,
            visibility=payload.visibility,
            title=payload.title,
            platform=payload.platform,
            room_id=payload.room_id,
            segment_title=payload.segment_title,
            save_id=payload.save_id,
            phase=payload.phase,
            countdown_ends_at_ms=payload.countdown_ends_at_ms,
            stream_url=payload.stream_url,
        )
    )
    proj = result.projection
    # 放进签出快照的留言就算这个端读过了：记下是哪一场读的，此后不再反复返回给它
    if proj.board_messages:
        await ctx.board.mark_read(
            message_ids=[item.id for item in proj.board_messages],
            target_branch=payload.branch_id,
            checkout_id=result.checkout_id,
        )
        note_interaction(summary=f"{summary} · 留言 {len(proj.board_messages)} 条")
    return CheckoutResponse(
        checkout_id=result.checkout_id,
        brief_etag=proj.brief_etag,
        stable_brief=proj.stable_brief or "",
        live_context=proj.live_context,
        open_promises=[
            AnchorProjectionOut(
                id=a.id,
                anchor_type=a.anchor_type,
                content=a.content,
                status=a.status,
                source_branch=a.source_branch,
                save_id=a.save_id,
                target_person_id=a.target_person_id,
                target_person_name=a.target_person_name,
            )
            for a in proj.open_promises
        ],
        topic_cards=[to_topic_projection_out(t) for t in proj.fresh_topics],
        person_directory=[
            PersonDirectoryEntryOut(
                person_id=entry.person_id,
                platform=entry.platform,
                external_id=entry.external_id,
                display_name=entry.display_name,
                prompt_hint=entry.prompt_hint,
            )
            for entry in proj.person_directory
        ],
        save_brief=proj.save_brief,
        board_messages=[to_board_message_out(item) for item in proj.board_messages],
        upcoming_schedule=[to_schedule_projection_out(item) for item in proj.upcoming_schedule],
        schedule_window_start=proj.schedule_window_start,
        schedule_window_end=proj.schedule_window_end,
    )


@router.post("/api/v1/sessions/{checkout_id}/heartbeat", response_model=HeartbeatResponse)
async def heartbeat_session(
    checkout_id: str,
    payload: HeartbeatRequest,
    ctx: CtxDep,
) -> HeartbeatResponse:
    """刷新进行中会话的状态心跳、实时近况与待聊话题消费，并增量带回未送达实时信令。"""
    try:
        result = await _use_cases(ctx).heartbeat(
            checkout_id,
            HeartbeatInput(
                segment_title=payload.segment_title,
                save_id=payload.save_id,
                title=payload.title,
                consumed_seed_ids=list(payload.consumed_seed_ids),
                last_signal_id=payload.last_signal_id,
                live_activity=(
                    LiveActivityInput(
                        current_activity=payload.live_activity.current_activity,
                        recent_highlights=list(payload.live_activity.recent_highlights),
                        game=payload.live_activity.game,
                        updated_at_ms=payload.live_activity.updated_at_ms,
                        speaking=payload.live_activity.speaking,
                        hands_busy=payload.live_activity.hands_busy,
                        attention_load=payload.live_activity.attention_load,
                        last_speech_end_ms=payload.live_activity.last_speech_end_ms,
                    )
                    if payload.live_activity is not None
                    else None
                ),
                include_fresh_topics=payload.include_fresh_topics,
                last_topic_id=payload.last_topic_id,
                phase=payload.phase,
                countdown_ends_at_ms=payload.countdown_ends_at_ms,
                stream_url=payload.stream_url,
                external_session_id=payload.external_session_id,
                started_at_ms=payload.started_at_ms,
            ),
        )
    except SessionNotFoundError:
        raise HTTPException(status_code=404, detail=f"签出场次不存在: {checkout_id}") from None
    # 往来要点：场次标题，带了信令、消费或下发了话题再接上数量
    parts = [_clip_session_title(result.session_title)] if result.session_title else []
    if result.pending_signals:
        parts.append(f"带回信令 {len(result.pending_signals)} 条")
    if result.consumed_count:
        parts.append(f"消费话题 {result.consumed_count} 条")
    if result.fresh_topics:
        parts.append(f"下发话题 {len(result.fresh_topics)} 条")
    note_interaction(
        kind=KIND_HEARTBEAT,
        branch_id=result.branch_id,
        shape="signal" if result.pending_signals else "plain",
        summary=" · ".join(parts),
    )
    return HeartbeatResponse(
        checkout_id=checkout_id,
        consumed_count=result.consumed_count,
        pending_signals=[_signal_row_to_out(s) for s in result.pending_signals],
        fresh_topics=[to_topic_projection_out(t) for t in result.fresh_topics],
    )


def _relay_response(result: SignalRelayResult) -> RelaySignalResponse:
    """把用例层信令投递结果映射为响应契约。"""
    return RelaySignalResponse(
        ok=result.ok,
        live=result.live,
        queued=result.queued,
        reason=result.reason,
        message=result.message,
        checkout_id=result.checkout_id,
        signal=_signal_row_to_out(result.signal) if result.signal is not None else None,
        saved_as_promise=result.saved_as_promise,
        promise_id=result.promise_id,
    )


def _signal_input_to_case(payload: SessionSignalIn, explicit_checkout_id: Optional[str]) -> SignalRelayInput:
    """把信令入站契约转换为用例层入参（含显式指定的目标场次标识）。"""
    return SignalRelayInput(
        direction=payload.direction,
        kind=payload.kind,
        source_branch=payload.source_branch,
        source_scope=payload.source_scope,
        target_branch=payload.target_branch,
        target_scope=payload.target_scope,
        visibility=payload.visibility,
        requester=payload.requester,
        content=payload.content,
        media_id=payload.media_id,
        reply_back=payload.reply_back,
        fallback_to_promise=payload.fallback_to_promise,
        idempotency_key=payload.idempotency_key,
        explicit_checkout_id=explicit_checkout_id,
    )


def _note_signal_relay(payload: SessionSignalIn, result: SignalRelayResult) -> None:
    """补信令投递的往来要点：投出去了写种类、编号、从哪个端到哪个端与状态；
    没有正在运行的场次时写转记成了哪条约定；没投出去时写用例给的原因。"""
    if result.saved_as_promise:
        summary = f"没有正在运行的场次，转记为约定 · 约#{result.promise_id}"
    elif result.signal is not None:
        kind_label = SIGNAL_KIND_LABELS.get(result.signal.kind, result.signal.kind)
        status_label = SIGNAL_STATUS_LABELS.get(result.signal.status, result.signal.status)
        summary = (
            f"{kind_label} #{result.signal.id} · "
            f"{branch_label(result.signal.source_branch)} → {branch_label(result.signal.target_branch)} · {status_label}"
        )
    else:
        summary = f"没有投出去：{_clip_text(result.message, 60)}" if result.message else "没有投出去"
    note_interaction(kind=KIND_SIGNAL, branch_id=payload.source_branch, scope=payload.visibility, summary=summary)


@router.post("/api/v1/sessions/active/signals", response_model=RelaySignalResponse)
async def relay_signal_to_active_session(payload: SessionSignalIn, ctx: CtxDep) -> RelaySignalResponse:
    """向当前活跃的跨端场次实时投递事项（无活跃场次时可自动转记为待兑现约定）。"""
    try:
        result = await _use_cases(ctx).relay_signal(_signal_input_to_case(payload, None))
    except InvalidMediaIdError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    _note_signal_relay(payload, result)
    return _relay_response(result)


@router.post("/api/v1/sessions/{checkout_id}/signals", response_model=RelaySignalResponse)
async def create_session_signal(
    checkout_id: str,
    payload: SessionSignalIn,
    ctx: CtxDep,
) -> RelaySignalResponse:
    """向指定签出场次投递实时信令（支持 ``to_live`` 行动请求/轻想法与 ``from_live`` 主动发群/晒图）。"""
    try:
        result = await _use_cases(ctx).relay_signal(_signal_input_to_case(payload, checkout_id))
    except SessionNotFoundError:
        raise HTTPException(status_code=404, detail=f"签出场次不存在: {checkout_id}") from None
    except InvalidMediaIdError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    _note_signal_relay(payload, result)
    return _relay_response(result)


@router.get("/api/v1/sessions/{checkout_id}/signals", response_model=SessionSignalsListOut)
async def list_session_signals(
    checkout_id: str,
    ctx: CtxDep,
    direction: Optional[str] = Query(default=None),
    after_id: int = Query(default=0, ge=0),
    statuses: str = Query(default=""),
    limit: int = Query(default=50, ge=1, le=200),
) -> SessionSignalsListOut:
    """按游标与方向增量拉取指定场次的实时信令列表。"""
    st_list: Optional[List[str]] = [s.strip() for s in statuses.split(",") if s.strip()] or None
    clean_direction = direction.strip() if direction and direction.strip() else None
    try:
        rows = await _use_cases(ctx).list_signals(
            checkout_id,
            direction=clean_direction,
            after_id=after_id,
            statuses=st_list,
            limit=limit,
        )
    except SessionNotFoundError:
        raise HTTPException(status_code=404, detail=f"签出场次不存在: {checkout_id}") from None
    # 往来要点：拉取信令的条数；形态记 list，看板把它折叠成一行。
    # 端标识从拉回来的信令上认：发往运行中场次的信令属于那一场的端，来自场次的信令以发起的端为准。
    caller_branch = ""
    if rows:
        first = rows[0]
        caller_branch = first.target_branch if first.direction == "to_live" else first.source_branch
    note_interaction(kind=KIND_SIGNAL, branch_id=caller_branch, shape="list", summary=f"拉取信令 {len(rows)} 条")
    return SessionSignalsListOut(checkout_id=checkout_id, signals=[_signal_row_to_out(r) for r in rows])


@router.patch("/api/v1/sessions/{checkout_id}/signals/{signal_id}", response_model=SessionSignalOut)
async def patch_session_signal(
    checkout_id: str,
    signal_id: int,
    payload: SessionSignalPatchIn,
    ctx: CtxDep,
) -> SessionSignalOut:
    """更新场次实时信令状态与回执说明，或标记常驻端已完成外发通知。"""
    try:
        updated = await _use_cases(ctx).patch_signal(
            checkout_id,
            signal_id,
            SignalPatchInput(
                status=payload.status,
                reply_note=payload.reply_note,
                media_id=payload.media_id,
                mark_notified=payload.mark_notified,
            ),
        )
    except SessionSignalNotFoundError:
        raise HTTPException(status_code=404, detail=f"场次实时信令不存在: {signal_id}") from None
    except InvalidMediaIdError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    # 往来要点：“信令 #编号 · 新状态”。改状态的是收信令的那一方（运行中的场次或被提及的端）
    status_label = SIGNAL_STATUS_LABELS.get(updated.status, updated.status)
    note_interaction(
        kind=KIND_SIGNAL,
        branch_id=updated.target_branch or updated.source_branch,
        scope=updated.visibility,
        summary=f"信令 #{updated.id} · {status_label}",
    )
    return _signal_row_to_out(updated)


@router.post("/api/v1/sessions/{checkout_id}/checkin", response_model=CheckinResponse)
async def checkin_session(
    checkout_id: str,
    payload: CheckinRequest,
    ctx: CtxDep,
) -> CheckinResponse:
    """会话签入：单批写入本场纪要、约定状态、人物互动与存档更新，并触发封存整理。"""
    result = await _use_cases(ctx).checkin(
        CheckinInput(
            checkout_id=checkout_id,
            ended_at_ms=payload.ended_at_ms,
            overview=payload.overview,
            save_id=payload.save_id,
            save_summary=payload.save_summary,
            archive_lines=[
                CheckinArchiveLine(
                    title=line.title, verbatim=line.verbatim, highlight=line.highlight, save_id=line.save_id
                )
                for line in payload.archive_lines
            ],
            archive_records=[
                CheckinRecordDraft(
                    idempotency_key=rec.idempotency_key,
                    record_type=rec.record_type,
                    actor_role=rec.actor_role,
                    visibility=rec.visibility,
                    occurred_at_ms=rec.occurred_at_ms,
                    save_id=rec.save_id,
                    title=rec.title,
                    content=rec.content,
                    verbatim=rec.verbatim,
                    metadata=dict(rec.metadata),
                )
                for rec in payload.archive_records
            ],
            promises=[
                CheckinPromise(
                    anchor_id=prom.anchor_id,
                    content=prom.content,
                    verbatim=prom.verbatim,
                    status=prom.status,
                    save_id=prom.save_id,
                    note=prom.note,
                )
                for prom in payload.promises
            ],
            interactions=[
                CheckinInteraction(
                    platform=inter.platform,
                    external_id=inter.external_id,
                    display_name=inter.display_name,
                    summary=inter.summary,
                    kind=inter.kind,
                    fact=inter.fact,
                    visibility=inter.visibility,
                )
                for inter in payload.interactions
            ],
            social_facts=[_relation_in_to_draft(rel) for rel in payload.social_facts],
            consumed_seed_ids=list(payload.consumed_seed_ids),
            discarded=payload.discarded,
        )
    )
    if result.ignored_rehearsal:
        # 显式丢弃的场次只结束会话不入库，往来要点单独写明
        note_interaction(kind=KIND_CHECKIN, branch_id=result.branch_id, summary="场次已丢弃，没有入库")
        return CheckinResponse(checkout_id=checkout_id, ignored_rehearsal=True)
    # 签入入库事务提交后将向量建索引与封存整理排入后台队列，避免阻塞下播超时窗口
    ctx.bg_synthesizer.enqueue_post_checkin(
        to_embed=list(result.to_embed),
        retrieval=ctx.retrieval,
        auto_index=ctx.config.embedding.auto_index,
        force_seal=True,
    )
    ctx.broker.publish(EVENT_PRESENCE_UPDATED, {"branch_id": result.branch_id, "live": False})
    # 往来要点：“{标题} · 入库 E 条事件 · 约定 P 条 · 原件 R 条”，没有的和为 0 的那段不写
    parts = [_clip_session_title(result.session_title)] if result.session_title else []
    if result.ingested_events:
        parts.append(f"入库 {result.ingested_events} 条事件")
    if result.updated_promises:
        parts.append(f"约定 {result.updated_promises} 条")
    if result.ingested_records:
        parts.append(f"原件 {result.ingested_records} 条")
    note_interaction(kind=KIND_CHECKIN, branch_id=result.branch_id, summary=" · ".join(parts))
    return CheckinResponse(
        checkout_id=checkout_id,
        ingested_events=result.ingested_events,
        ingested_records=result.ingested_records,
        ingested_relations=result.ingested_relations,
        updated_promises=result.updated_promises,
        sealed_slots=0,
        synthesis_queued=True,
    )


@router.post("/api/v1/promises/{anchor_id}/resolve", response_model=PromiseResolveResponse)
async def resolve_promise(
    anchor_id: int,
    payload: PromiseResolveRequest,
    ctx: CtxDep,
) -> PromiseResolveResponse:
    """独立结案或作废一条跨端约定，立即生效并广播稳定背景刷新，不依赖下播批签入。"""
    # 往来要点：“约#编号 · 标记兑现/标记作废”，写的是这次请求要做的事，不写成“已作废”那种像是办成了的说法——
    # 被拒时结果一栏会写明。查不到或不是约定抛 HTTPException 时，原因由异常处理器记录
    verb_label = "标记兑现" if payload.status == "closed" else "标记作废"
    note_interaction(kind=KIND_PROMISE, branch_id=payload.branch_id, summary=f"约#{anchor_id} · {verb_label}")

    def _op(conn):
        existing = ctx.anchors_repo.get_by_id(conn, anchor_id)
        if existing is None:
            return None, "missing"
        if existing.anchor_type != "promise":
            return existing, "not_promise"
        note_clean = payload.note.strip() or existing.note
        updated = ctx.anchors_repo.update(conn, anchor_id, status=payload.status, note=note_clean)
        return updated, "ok"

    row, state = await ctx.db.run(_op)
    if state == "missing":
        raise HTTPException(status_code=404, detail=f"约定条目不存在: {anchor_id}")
    if state == "not_promise" or row is None:
        raise HTTPException(status_code=400, detail=f"条目 #{anchor_id} 不是跨端约定（promise），不可经由此接口结案")
    ctx.broker.publish(EVENT_BRIEF_UPDATED, {"ts_ms": int(ctx.clock_ms()), "anchor_id": row.id})
    return PromiseResolveResponse(
        anchor_id=row.id,
        status=row.status,
        note=row.note,
        updated=True,
    )
