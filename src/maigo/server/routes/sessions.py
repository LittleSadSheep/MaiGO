"""按场次启停接入端的会话签出、心跳同步与签入路由（``/api/v1/sessions/*``）。"""

from __future__ import annotations

import sqlite3
import uuid
from typing import Any, Dict, List, Optional, Sequence

from fastapi import APIRouter, Depends, HTTPException, Query

from maigo.core.ingest import KnowledgeRelationDraft
from maigo.core.models import KnowledgeEntityDraft, NewEpisodeRecord, SessionSignalRow
from maigo.core.privacy import normalize_visibility, sanitize_for_model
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

_MAX_ACTIVE_ACTION_SIGNALS = 5


def _signal_to_out(sig: SessionSignalRow, known_external_ids: Sequence[str] = ()) -> SessionSignalOut:
    """将场次实时信令转换为面向模型安全的脱敏输出结构。"""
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
        requester=sanitize_for_model(sig.requester, known_external_ids),
        content=sanitize_for_model(sig.content, known_external_ids),
        reply_back=sig.reply_back,
        status=sig.status,
        reply_note=sanitize_for_model(sig.reply_note, known_external_ids),
        notified_at_ms=sig.notified_at_ms,
        created_at_ms=sig.created_at_ms,
        updated_at_ms=sig.updated_at_ms,
    )


@router.post("/api/v1/sessions/checkout", response_model=CheckoutResponse)
async def checkout_session(
    payload: CheckoutRequest,
    ctx: CtxDep,
) -> CheckoutResponse:
    """会话签出：一次性返回稳定背景、实时动态、待兑现约定、待聊话题与跨端人物目录。"""
    checkout_id = uuid.uuid4().hex
    vis = normalize_visibility(payload.visibility, default="public")

    def _create(conn: sqlite3.Connection) -> None:
        ctx.sessions_repo.create_checkout(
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
        )
        ctx.sessions_repo.touch_branch(
            conn,
            branch_id=payload.branch_id,
            mode="session",
            status="live" if payload.kind == "live" else "rehearsal",
            detail={"checkout_id": checkout_id, "title": payload.title, "segment_title": payload.segment_title},
        )

    await ctx.db.run(_create)
    proj = await ctx.projector.build_context(
        branch_id=payload.branch_id,
        target_visibility=vis,
        save_id=payload.save_id,
        include_topics=True,
        include_directory=True,
        topic_limit=12,
    )
    if payload.kind == "live":
        ctx.broker.publish("presence_updated", {"branch_id": payload.branch_id, "live": True})
    return CheckoutResponse(
        checkout_id=checkout_id,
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

    def _op(conn: sqlite3.Connection) -> tuple[Optional[str], int, List[SessionSignalOut]]:
        known_ext_ids = [item.external_id for item in ctx.persons_repo.list_all_identities(conn)]
        live_status_dict: Optional[Dict[str, Any]] = None
        if payload.live_activity is not None:
            # 实时近况先脱敏再覆盖写入，不触碰日内时间线也不破坏稳定背景前缀缓存
            clean_act = sanitize_for_model(payload.live_activity.current_activity.strip(), known_ext_ids)
            clean_hl = [
                sanitize_for_model(str(item).strip(), known_ext_ids)[:200]
                for item in payload.live_activity.recent_highlights[-8:]
                if str(item).strip()
            ]
            live_status_dict = {
                "current_activity": clean_act[:240],
                "recent_highlights": clean_hl,
                "game": payload.live_activity.game.strip()[:64],
                "updated_at_ms": int(payload.live_activity.updated_at_ms or ctx.clock_ms()),
            }

        sess = ctx.sessions_repo.update_heartbeat(
            conn,
            checkout_id=checkout_id,
            segment_title=payload.segment_title,
            save_id=payload.save_id,
            title=payload.title,
            live_status=live_status_dict,
        )
        if sess is None:
            return None, 0, []
        consumed = 0
        for seed_id in payload.consumed_seed_ids:
            if ctx.topics_repo.mark_consumed(conn, topic_id=seed_id, branch_id=sess.branch_id) is not None:
                consumed += 1
        ctx.sessions_repo.touch_branch(
            conn,
            branch_id=sess.branch_id,
            mode="session",
            status="live" if (sess.active and sess.kind == "live") else "idle",
            detail={"checkout_id": checkout_id, "segment_title": sess.segment_title},
        )
        # 按游标拉取自 last_signal_id 以来的待处理/已投递 to_live 实时信令，作为 SSE 断连兜底
        raw_signals = ctx.signals_repo.list_signals(
            conn,
            checkout_id=checkout_id,
            direction="to_live",
            after_id=payload.last_signal_id,
            statuses=("pending", "delivered"),
            limit=20,
        )
        out_signals = [_signal_to_out(s, known_ext_ids) for s in raw_signals]
        return sess.branch_id, consumed, out_signals

    branch_id, consumed_count, pending_signals = await ctx.db.run(_op)
    if branch_id is None:
        raise HTTPException(status_code=404, detail=f"签出场次不存在: {checkout_id}")
    return HeartbeatResponse(
        checkout_id=checkout_id,
        consumed_count=consumed_count,
        pending_signals=pending_signals,
    )


async def _relay_signal_to_session(
    *,
    ctx: CtxDep,
    payload: SessionSignalIn,
    explicit_checkout_id: Optional[str],
) -> RelaySignalResponse:
    """核心信令投递流程：校验活跃场次、脱敏与限流落盘、离线转正承诺并广播 SSE。"""
    source_branch = payload.source_branch.strip().lower()
    vis = normalize_visibility(payload.visibility, default="group")

    def _op(conn: sqlite3.Connection) -> tuple[RelaySignalResponse, Optional[Dict[str, Any]]]:
        known_ext_ids = [item.external_id for item in ctx.persons_repo.list_all_identities(conn)]
        clean_content = sanitize_for_model(payload.content.strip(), known_ext_ids)
        clean_requester = sanitize_for_model(payload.requester.strip(), known_ext_ids)
        if not clean_content:
            return RelaySignalResponse(ok=False, reason="empty_content", message="事项内容不能为空"), None

        target_sess = None
        if explicit_checkout_id:
            target_sess = ctx.sessions_repo.get_checkout(conn, explicit_checkout_id)
            if target_sess is None:
                raise HTTPException(status_code=404, detail=f"签出场次不存在: {explicit_checkout_id}")
        else:
            for active in ctx.sessions_repo.list_active_checkouts(conn):
                if active.branch_id.strip().lower() != source_branch:
                    target_sess = active
                    break

        # 无活跃直播场次时：若为 to_live 行动托付且允许兜底，自动落为正式跨端待兑现约定，绝不静默丢单
        if target_sess is None or not target_sess.active:
            if payload.direction == "to_live" and payload.kind == "action" and payload.fallback_to_promise:
                now = int(ctx.clock_ms())
                idem = payload.idempotency_key.strip() or f"offline-relay-{source_branch}-{uuid.uuid4().hex[:10]}"
                ev_res = ctx.events_repo.ingest_batch(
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
                existing_prom = ctx.anchors_repo.find_by_content(conn, anchor_type="promise", content=clean_content[:400])
                if existing_prom is not None:
                    prom_id = existing_prom.id
                else:
                    src_eid = ev_res.inserted_ids[0] if ev_res.inserted_ids else None
                    created_prom = ctx.anchors_repo.create(
                        conn,
                        anchor_type="promise",
                        content=clean_content[:400],
                        verbatim=clean_content[:1000],
                        source_event_id=src_eid,
                        branch_id=source_branch,
                        visibility=vis,
                        status="open",
                        note=f"离线托付自{clean_requester}" if clean_requester and vis != "private" else "",
                    )
                    prom_id = created_prom.id
                return (
                    RelaySignalResponse(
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
                RelaySignalResponse(
                    ok=True,
                    live=False,
                    queued=False,
                    reason="no_active_session",
                    message="当前没有进行中的直播场次。",
                ),
                None,
            )

        # 温和队列上限：同一活跃场次下未结案行动托付达到上限时提示稍后再递，避免把直播侧队列刷满
        if payload.direction == "to_live" and payload.kind == "action":
            active_cnt = ctx.signals_repo.count_active_actions(conn, checkout_id=target_sess.checkout_id)
            if active_cnt >= _MAX_ACTIVE_ACTION_SIGNALS:
                return (
                    RelaySignalResponse(
                        ok=False,
                        live=True,
                        queued=False,
                        reason="queue_full",
                        checkout_id=target_sess.checkout_id,
                        message=f"直播手头待办较多（已有 {active_cnt} 件未结案），先等消化一件再递。",
                    ),
                    None,
                )

        # 隐私隔离：私聊发往公开直播时剥离具体发起人称呼，避免在公开直播间暴露私聊身份
        stored_requester = "" if (vis == "private" and target_sess.visibility == "public") else clean_requester
        sig_row, created = ctx.signals_repo.create_signal(
            conn,
            checkout_id=target_sess.checkout_id,
            direction=payload.direction,
            kind=payload.kind,
            source_branch=source_branch,
            source_scope=payload.source_scope,
            target_branch=payload.target_branch or (target_sess.branch_id if payload.direction == "to_live" else ""),
            target_scope=payload.target_scope,
            visibility=vis,
            requester=stored_requester,
            content=clean_content,
            reply_back=payload.reply_back,
            idempotency_key=payload.idempotency_key,
        )
        sig_out = _signal_to_out(sig_row, known_ext_ids)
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
            RelaySignalResponse(
                ok=True,
                live=True,
                queued=True,
                checkout_id=target_sess.checkout_id,
                signal=sig_out,
                message=f"已实时送达进行中的场次（便条 #{sig_row.id}）。",
            ),
            sse_data,
        )

    resp, sse_data = await ctx.db.run(_op)
    if sse_data is not None:
        ctx.broker.publish("session_signal", sse_data)
    return resp


@router.post("/api/v1/sessions/active/signals", response_model=RelaySignalResponse)
async def relay_signal_to_active_session(payload: SessionSignalIn, ctx: CtxDep) -> RelaySignalResponse:
    """向当前活跃的跨端场次实时投递事项（无活跃场次时可自动转记为待兑现约定）。"""
    return await _relay_signal_to_session(ctx=ctx, payload=payload, explicit_checkout_id=None)


@router.post("/api/v1/sessions/{checkout_id}/signals", response_model=RelaySignalResponse)
async def create_session_signal(
    checkout_id: str,
    payload: SessionSignalIn,
    ctx: CtxDep,
) -> RelaySignalResponse:
    """向指定签出场次投递实时信令（支持 ``to_live`` 托付与 ``from_live`` 主动发群）。"""
    return await _relay_signal_to_session(ctx=ctx, payload=payload, explicit_checkout_id=checkout_id)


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

    def _op(conn: sqlite3.Connection) -> List[SessionSignalOut]:
        sess = ctx.sessions_repo.get_checkout(conn, checkout_id)
        if sess is None:
            raise HTTPException(status_code=404, detail=f"签出场次不存在: {checkout_id}")
        known_ext_ids = [item.external_id for item in ctx.persons_repo.list_all_identities(conn)]
        st_list = [s.strip() for s in statuses.split(",") if s.strip()] or None
        rows = ctx.signals_repo.list_signals(
            conn,
            checkout_id=checkout_id,
            direction=direction.strip() if direction and direction.strip() else None,
            after_id=after_id,
            statuses=st_list,
            limit=limit,
        )
        return [_signal_to_out(r, known_ext_ids) for r in rows]

    signals = await ctx.db.run(_op)
    return SessionSignalsListOut(checkout_id=checkout_id, signals=signals)


@router.patch("/api/v1/sessions/{checkout_id}/signals/{signal_id}", response_model=SessionSignalOut)
async def patch_session_signal(
    checkout_id: str,
    signal_id: int,
    payload: SessionSignalPatchIn,
    ctx: CtxDep,
) -> SessionSignalOut:
    """更新场次实时信令状态与回执说明，或标记常驻端已完成外发通知。"""

    def _op(conn: sqlite3.Connection) -> tuple[SessionSignalOut, Optional[Dict[str, Any]]]:
        existing = ctx.signals_repo.get_signal(conn, signal_id)
        if existing is None or existing.checkout_id != checkout_id:
            raise HTTPException(status_code=404, detail=f"场次实时信令不存在: {signal_id}")
        known_ext_ids = [item.external_id for item in ctx.persons_repo.list_all_identities(conn)]
        clean_note = (
            sanitize_for_model(payload.reply_note.strip(), known_ext_ids)
            if payload.reply_note is not None
            else None
        )
        updated = ctx.signals_repo.update_signal(
            conn,
            signal_id,
            status=payload.status,
            reply_note=clean_note,
            mark_notified=payload.mark_notified,
        )
        assert updated is not None
        # 完成一项托付事项后顺手写入场次实时进展，方便群聊侧第一时间知情
        if payload.status == "done":
            hl_text = clean_note or f"已完成：{updated.content}"
            ctx.sessions_repo.append_live_highlight(conn, checkout_id=checkout_id, highlight=hl_text[:160])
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
        return _signal_to_out(updated, known_ext_ids), sse_event

    out, sse_event = await ctx.db.run(_op)
    if sse_event is not None:
        ctx.broker.publish("signal_updated", sse_event)
    return out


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
