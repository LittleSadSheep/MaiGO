"""按场次启停接入端的会话签出、心跳同步与签入路由（``/api/v1/sessions/*``）。

本模块只做薄适配：解析请求契约 -> 调用 core 的会话用例 -> 把结果对象映射为响应；
编排逻辑、事务边界与 SSE 事件发射收口在 ``maigo.core.sessions``。
"""

from __future__ import annotations

from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query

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
    TopicProjectionOut,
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


@router.post("/api/v1/sessions/checkout", response_model=CheckoutResponse)
async def checkout_session(
    payload: CheckoutRequest,
    ctx: CtxDep,
) -> CheckoutResponse:
    """会话签出：一次性返回稳定背景、实时动态、待兑现约定、待聊话题与跨端人物目录。"""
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
        )
    )
    proj = result.projection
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
            )
            for a in proj.open_promises
        ],
        topic_cards=[
            TopicProjectionOut(
                id=t.id,
                title=t.title,
                summary=t.summary,
                reaction=t.reaction,
                source_branch=t.source_branch,
                consumed_branches=t.consumed_branches,
                transition_hint=t.transition_hint,
            )
            for t in proj.fresh_topics
        ],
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
                    )
                    if payload.live_activity is not None
                    else None
                ),
            ),
        )
    except SessionNotFoundError:
        raise HTTPException(status_code=404, detail=f"签出场次不存在: {checkout_id}") from None
    return HeartbeatResponse(
        checkout_id=checkout_id,
        consumed_count=result.consumed_count,
        pending_signals=[_signal_row_to_out(s) for s in result.pending_signals],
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


@router.post("/api/v1/sessions/active/signals", response_model=RelaySignalResponse)
async def relay_signal_to_active_session(payload: SessionSignalIn, ctx: CtxDep) -> RelaySignalResponse:
    """向当前活跃的跨端场次实时投递事项（无活跃场次时可自动转记为待兑现约定）。"""
    try:
        result = await _use_cases(ctx).relay_signal(_signal_input_to_case(payload, None))
    except InvalidMediaIdError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    return _relay_response(result)


@router.post("/api/v1/sessions/{checkout_id}/signals", response_model=RelaySignalResponse)
async def create_session_signal(
    checkout_id: str,
    payload: SessionSignalIn,
    ctx: CtxDep,
) -> RelaySignalResponse:
    """向指定签出场次投递实时信令（支持 ``to_live`` 托付/轻想法与 ``from_live`` 主动发群/晒图）。"""
    try:
        result = await _use_cases(ctx).relay_signal(_signal_input_to_case(payload, checkout_id))
    except SessionNotFoundError:
        raise HTTPException(status_code=404, detail=f"签出场次不存在: {checkout_id}") from None
    except InvalidMediaIdError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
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
        return CheckinResponse(checkout_id=checkout_id, ignored_rehearsal=True)
    # 签入入库事务提交后将向量建索引与封存整理排入后台队列，避免阻塞下播超时窗口
    ctx.bg_synthesizer.enqueue_post_checkin(
        to_embed=list(result.to_embed),
        retrieval=ctx.retrieval,
        auto_index=ctx.config.embedding.auto_index,
        force_seal=True,
    )
    ctx.broker.publish(EVENT_PRESENCE_UPDATED, {"branch_id": result.branch_id, "live": False})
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
    """独立结案或作废一条跨端约定，立即生效并广播简报刷新，不依赖下播批签入。"""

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
        raise HTTPException(status_code=404, detail=f"约定锚点不存在: {anchor_id}")
    if state == "not_promise" or row is None:
        raise HTTPException(status_code=400, detail=f"锚点 #{anchor_id} 不是跨端约定（promise），不可经由此接口结案")
    ctx.broker.publish(EVENT_BRIEF_UPDATED, {"ts_ms": int(ctx.clock_ms()), "anchor_id": row.id})
    return PromiseResolveResponse(
        anchor_id=row.id,
        status=row.status,
        note=row.note,
        updated=True,
    )
