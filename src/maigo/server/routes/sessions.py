"""按场次启停接入端的会话签出、心跳同步与签入路由（``/api/v1/sessions/*``）。

本模块只做薄适配：解析请求契约 -> 调用 core 的会话用例 -> 把结果对象映射为响应；
编排逻辑、事务边界与 SSE 事件发射收口在 ``maigo.core.sessions``。
"""

from __future__ import annotations

import sqlite3
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query

from maigo.core.models import (
    CheckoutInput,
    HeartbeatInput,
    KnowledgeEntityDraft,
    KnowledgeRelationDraft,
    LiveActivityInput,
    NewEpisodeRecord,
    SessionSignalRow,
    SignalPatchInput,
    SignalRelayInput,
    SignalRelayResult,
)
from maigo.core.privacy import normalize_visibility
from maigo.core.sessions import (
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
    RelaySignalResponse,
    SessionSignalIn,
    SessionSignalOut,
    SessionSignalPatchIn,
    SessionSignalsListOut,
    TopicProjectionOut,
)
from maigo.storage import ActorRef, NewExperienceEvent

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
    """刷新进行中会话的状态心跳、实时近况与话头消费，并增量带回未送达实时信令。"""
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
        reply_back=payload.reply_back,
        fallback_to_promise=payload.fallback_to_promise,
        idempotency_key=payload.idempotency_key,
        explicit_checkout_id=explicit_checkout_id,
    )


@router.post("/api/v1/sessions/active/signals", response_model=RelaySignalResponse)
async def relay_signal_to_active_session(payload: SessionSignalIn, ctx: CtxDep) -> RelaySignalResponse:
    """向当前活跃的跨端场次实时投递事项（无活跃场次时可自动转记为待兑现约定）。"""
    result = await _use_cases(ctx).relay_signal(_signal_input_to_case(payload, None))
    return _relay_response(result)


@router.post("/api/v1/sessions/{checkout_id}/signals", response_model=RelaySignalResponse)
async def create_session_signal(
    checkout_id: str,
    payload: SessionSignalIn,
    ctx: CtxDep,
) -> RelaySignalResponse:
    """向指定签出场次投递实时信令（支持 ``to_live`` 托付与 ``from_live`` 主动发群）。"""
    try:
        result = await _use_cases(ctx).relay_signal(_signal_input_to_case(payload, checkout_id))
    except SessionNotFoundError:
        raise HTTPException(status_code=404, detail=f"签出场次不存在: {checkout_id}") from None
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
            SignalPatchInput(status=payload.status, reply_note=payload.reply_note, mark_notified=payload.mark_notified),
        )
    except SessionSignalNotFoundError:
        raise HTTPException(status_code=404, detail=f"场次实时信令不存在: {signal_id}") from None
    return _signal_row_to_out(updated)


@router.post("/api/v1/sessions/{checkout_id}/checkin", response_model=CheckinResponse)
async def checkin_session(
    checkout_id: str,
    payload: CheckinRequest,
    ctx: CtxDep,
) -> CheckinResponse:
    """会话签入：单批写入本场纪要、约定状态、人物互动与存档更新，并触发封存整理。"""
    session = await ctx.db.run(lambda c: ctx.sessions_repo.get_checkout(c, checkout_id))
    if session is None:
        raise HTTPException(status_code=404, detail=f"签出场次不存在: {checkout_id}")

    if session.kind == "rehearsal" or payload.discarded:
        await ctx.db.run(lambda c: ctx.sessions_repo.finish_checkout(c, checkout_id=checkout_id))
        await ctx.db.run(
            lambda c: ctx.sessions_repo.touch_branch(c, branch_id=session.branch_id, mode="session", status="offline")
        )
        return CheckinResponse(checkout_id=checkout_id, ignored_rehearsal=True)

    # 先将本场 L1 纪要映射为幂等原始事件，同步拆出 L0 原件书库记录与 L2 实体关系事实
    # （玩家互动不再写入 L1 experience_events，避免空壳 greet/gift 噪音污染日内时间线）
    events_to_ingest: List[NewExperienceEvent] = []
    records_to_ingest: List[NewEpisodeRecord] = []
    target_save = payload.save_id or session.save_id

    for idx, line in enumerate(payload.archive_lines):
        line_save = line.save_id or target_save
        events_to_ingest.append(
            NewExperienceEvent(
                idempotency_key=f"checkin-{checkout_id}-arc-{idx}",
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
                idempotency_key=f"checkin-{checkout_id}-arc-{idx}",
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
                idempotency_key=f"checkin-{checkout_id}-overview",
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

    def _entity_draft(ent: KnowledgeEntityIn) -> KnowledgeEntityDraft:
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

    relations_to_ingest: List[KnowledgeRelationDraft] = [
        KnowledgeRelationDraft(
            idempotency_key=rel.idempotency_key,
            subject=_entity_draft(rel.subject),
            predicate=rel.predicate,
            object_entity=_entity_draft(rel.object_entity) if rel.object_entity is not None else None,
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
        for rel in payload.social_facts
    ]
    for idx, inter in enumerate(payload.interactions):
        fact_text = inter.fact.strip() or inter.summary.strip()
        if not fact_text:
            continue
        plat_lower = inter.platform.strip().lower()
        relations_to_ingest.append(
            KnowledgeRelationDraft(
                idempotency_key=f"checkin-{checkout_id}-int-{idx}",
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

    def _apply_checkin(conn: sqlite3.Connection) -> tuple[int, int, int, int, List[tuple[str, int, str]]]:
        # 1. 登记或更新 L0 场次目录，支撑 4 小时内刚下播余温态与按场次召回锚点
        ep_row = ctx.episodes_repo.upsert_episode(
            conn,
            branch_id=session.branch_id,
            external_episode_id=session.external_session_id,
            kind="live",
            title=session.title,
            platform=session.platform,
            save_id=target_save,
            visibility=session.visibility,
            started_at_ms=session.started_at_ms,
            ended_at_ms=payload.ended_at_ms,
            overview=payload.overview.strip(),
            metadata={"checkout_id": checkout_id, "room_id": session.room_id},
        )
        to_embed: List[tuple[str, int, str]] = []
        if ep_row.overview:
            to_embed.append(("episode", ep_row.id, f"{ep_row.title} {ep_row.overview}".strip()))

        # 2. 写入 L1 场次主线事件
        ing = ctx.events_repo.ingest_batch(conn, events_to_ingest)

        # 3. 写入 L0 原件书库记录并挂接本场 episode_id
        bound_records = [
            NewEpisodeRecord(
                idempotency_key=r.idempotency_key,
                episode_id=ep_row.id,
                branch_id=r.branch_id,
                record_type=r.record_type,
                actor_role=r.actor_role,
                visibility=r.visibility,
                occurred_at_ms=r.occurred_at_ms,
                save_id=r.save_id,
                title=r.title,
                content=r.content,
                verbatim=r.verbatim,
                metadata=r.metadata,
            )
            for r in records_to_ingest
        ]
        rec_ing = ctx.episodes_repo.ingest_records(conn, bound_records)
        for rid in rec_ing.inserted_ids:
            saved_rec = ctx.episodes_repo.get_record_by_id(conn, rid)
            if saved_rec is not None:
                text = f"{saved_rec.title} {saved_rec.content}".strip()
                if text:
                    to_embed.append(("record", saved_rec.id, text))

        # 4. 本场熟人互动写入跨端人物履历与 L2 实体关系图谱（自动跳过遗忘账号）
        for inter in payload.interactions:
            ctx.identity.record_event_actors_sync(
                conn,
                event_id=None,
                branch_id=session.branch_id,
                visibility=inter.visibility,
                summary=inter.fact.strip() or inter.summary.strip(),
                occurred_at_ms=payload.ended_at_ms,
                actors=[
                    ActorRef(platform=inter.platform, external_id=inter.external_id, display_name=inter.display_name)
                ],
            )
        # 实体关系写入编排（遗忘过滤、person 关联、幂等入库）收口在 core 用例层
        knowledge_stats = ctx.event_ingest.write_knowledge(
            conn,
            branch_id=session.branch_id,
            entities=(),
            relations=relations_to_ingest,
            default_episode_id=ep_row.id,
        )
        rel_accepted = knowledge_stats.relations_accepted
        to_embed.extend(knowledge_stats.to_embed)

        updated_promises = 0
        for p_idx, prom in enumerate(payload.promises):
            if prom.anchor_id is not None:
                res = ctx.anchors_repo.update(conn, prom.anchor_id, status=prom.status, note=prom.note)
                if res is not None:
                    updated_promises += 1
                continue
            existing = ctx.anchors_repo.find_by_content(conn, anchor_type="promise", content=prom.content)
            if existing is not None:
                ctx.anchors_repo.update(conn, existing.id, status=prom.status, note=prom.note or existing.note)
                updated_promises += 1
            elif prom.verbatim.strip():
                # 新增或更新的约定须先记录可核验的 self 原始事件
                ev_res = ctx.events_repo.ingest_batch(
                    conn,
                    [
                        NewExperienceEvent(
                            idempotency_key=f"checkin-{checkout_id}-prom-{p_idx}",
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
                    ctx.anchors_repo.create(
                        conn,
                        anchor_type="promise",
                        content=prom.content,
                        verbatim=prom.verbatim,
                        source_event_id=ev_res.inserted_ids[0],
                        branch_id=session.branch_id,
                        visibility=session.visibility,
                        save_id=prom.save_id or target_save,
                        status=prom.status,
                        note=prom.note,
                    )
                    updated_promises += 1

        for seed_id in payload.consumed_seed_ids:
            ctx.topics_repo.mark_consumed(conn, topic_id=seed_id, branch_id=session.branch_id)

        if target_save and (payload.save_summary.strip() or payload.overview.strip()):
            ctx.sessions_repo.upsert_save_state(
                conn,
                save_id=target_save,
                branch_id=session.branch_id,
                summary=payload.save_summary.strip() or payload.overview.strip(),
            )

        # 5. 下播兜底：本场未完成的实时行动托付自动转正为跨端待兑现约定，避免下播丢单
        unfulfilled = ctx.signals_repo.list_unfulfilled_actions(conn, checkout_id=checkout_id)
        for sig in unfulfilled:
            if sig.status != "deferred":
                ctx.signals_repo.update_signal(conn, sig.id, status="expired")
            existing_prom = ctx.anchors_repo.find_by_content(conn, anchor_type="promise", content=sig.content)
            if existing_prom is None:
                ev_sig = ctx.events_repo.ingest_batch(
                    conn,
                    [
                        NewExperienceEvent(
                            idempotency_key=f"checkin-{checkout_id}-sig-prom-{sig.id}",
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
                ctx.anchors_repo.create(
                    conn,
                    anchor_type="promise",
                    content=sig.content[:400],
                    verbatim=sig.content[:1000],
                    source_event_id=src_eid,
                    branch_id=sig.source_branch,
                    visibility=sig.visibility,
                    save_id=target_save,
                    status="open",
                    note=note_text[:400],
                )
                updated_promises += 1

        ctx.sessions_repo.finish_checkout(conn, checkout_id=checkout_id)
        ctx.sessions_repo.touch_branch(conn, branch_id=session.branch_id, mode="session", status="offline")
        return len(ing.inserted_ids), len(rec_ing.inserted_ids), rel_accepted, updated_promises, to_embed

    ingested_count, records_count, relations_count, updated_promises, to_embed = await ctx.db.run(_apply_checkin)
    if ctx.config.embedding.auto_index and to_embed:
        await ctx.retrieval.index_items(to_embed)
    # 签入后立即执行一轮封存整理，使常驻分支下次即可拉取到本场结论
    report = await ctx.bg_synthesizer.trigger_now(force_seal=True)
    ctx.broker.publish("presence_updated", {"branch_id": session.branch_id, "live": False})
    return CheckinResponse(
        checkout_id=checkout_id,
        ingested_events=ingested_count,
        ingested_records=records_count,
        ingested_relations=relations_count,
        updated_promises=updated_promises,
        sealed_slots=report.sealed_slots,
    )
