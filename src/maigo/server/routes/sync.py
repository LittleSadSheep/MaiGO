"""常驻接入端流式同步路由（健康检查、事件上报、视图查询、回忆检索与 SSE 通知）。"""

from __future__ import annotations

import asyncio
import sqlite3
from typing import Any, AsyncIterator, Dict, List, Optional, Tuple

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse

from maigo.core.commands import BranchCommand
from maigo.core.context import parse_active_actors
from maigo.core.ingest import KnowledgeEntityDraft, KnowledgeRelationDraft, SightingRejected
from maigo.core.interactions import KIND_ARCHIVE, KIND_EVENTS, KIND_KNOWLEDGE, KIND_PULL, KIND_RECALL, KIND_SIGNAL, KIND_TOPIC, note_interaction
from maigo.core.models import NewEpisodeRecord, SightingDraft
from maigo.core.privacy import normalize_visibility, sanitize_for_model
from maigo.runtime import get_logger
from maigo.server.auth import CtxDep, require_auth
from maigo.server.schemas import (
    ActiveSessionOut,
    ActorCardOut,
    AnchorProjectionOut,
    ArchiveIngestIn,
    ArchiveIngestOut,
    BranchCommandAckIn,
    BranchCommandIn,
    BranchCommandOut,
    BranchCommandsPendingOut,
    ContextViewOut,
    EventIn,
    EventsBatchIn,
    EventsIngestOut,
    EventsPayloadIn,
    KnowledgeEntityIn,
    KnowledgeIngestIn,
    KnowledgeIngestOut,
    KnowledgeRelationIn,
    SessionSignalOut,
    SightingIngestIn,
    SightingsViewOut,
    TopicConsumeIn,
    to_board_message_out,
    to_new_event,
    to_schedule_projection_out,
    to_topic_projection_out,
)
from maigo.storage.schema import SCHEMA_VERSION

logger = get_logger("server.sync")

router = APIRouter(dependencies=[Depends(require_auth)])
public_router = APIRouter()


@public_router.get("/health")
async def health_check(ctx: CtxDep) -> Dict[str, Any]:
    """健康检查端点（无需令牌，供进程守护与负载均衡探活）。"""
    return {
        "ok": True,
        "service": "maigo",
        "schema_version": SCHEMA_VERSION,
        "synthesizer_mode": ctx.synthesizer.mode,
        "retrieval_mode": ctx.retrieval.mode,
    }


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


@router.post("/api/v1/events", response_model=EventsIngestOut)
async def ingest_events(payload: EventsPayloadIn, ctx: CtxDep) -> EventsIngestOut:
    """接收单条或批量统一经历事件，幂等落库并触发人物互动登记与后台整理唤醒。"""
    items: List[EventIn] = payload.events if isinstance(payload, EventsBatchIn) else [payload]
    # 往来要点：一批事件来自多个端时端标识留空，实在认不出就不猜，要点开头写明来自几个端
    branches = {item.branch_id.strip() for item in items}
    batch_branch = next(iter(branches)) if len(branches) == 1 else ""

    def _events_summary(accepted: int, deduplicated: int, pending: int) -> str:
        # “N 条 · 入库 A”，判重与没整理的数量不为 0 才接在后面
        count_text = f"{len(items)} 条" if len(branches) <= 1 else f"{len(branches)} 个端的 {len(items)} 条"
        summary = f"{count_text} · 入库 {accepted}"
        if deduplicated:
            summary += f" · 判重 {deduplicated}"
        if pending:
            summary += f" · 还有 {pending} 条没整理"
        return summary

    if not items:
        note_interaction(kind=KIND_EVENTS, branch_id="", summary=_events_summary(0, 0, 0))
        return EventsIngestOut(accepted=0, deduplicated=0, inserted_ids=[])

    # 编排（遗忘处理、人物互动登记、整理唤醒与 SSE 广播）收口在 core 事件上报用例
    result = await ctx.event_ingest.ingest_events([to_new_event(item) for item in items])
    note_interaction(
        kind=KIND_EVENTS,
        branch_id=batch_branch,
        summary=_events_summary(result.accepted, result.deduplicated, result.pending_unsynthesized),
    )
    return EventsIngestOut(
        accepted=result.accepted,
        deduplicated=result.deduplicated,
        inserted_ids=result.inserted_ids,
    )


@router.get("/api/v1/views/context", response_model=ContextViewOut)
async def get_context_view(
    ctx: CtxDep,
    branch_id: str = Query(..., min_length=1),
    target_visibility: str = Query(default="public"),
    save_id: Optional[str] = Query(default=None),
    active_actors: str = Query(default=""),
    if_brief_etag: Optional[str] = Query(default=None),
    include_topics: bool = Query(default=True),
    topic_limit: int = Query(default=6, ge=1, le=30),
    context_scope: str = Query(default="", max_length=256),
) -> ContextViewOut:
    """拉取按场合与分支裁剪的上下文视图（支持 etag 命中时省略稳定背景，支持原群作用域过滤）。"""
    await ctx.db.run(
        lambda c: ctx.sessions_repo.touch_branch(c, branch_id=branch_id, mode="streaming", status="online")
    )
    actors = parse_active_actors(active_actors)
    proj = await ctx.projector.build_context(
        branch_id=branch_id,
        target_visibility=target_visibility,
        save_id=save_id,
        active_actors=actors,
        if_brief_etag=if_brief_etag,
        include_topics=include_topics,
        include_directory=False,
        topic_limit=topic_limit,
        context_scope=context_scope,
    )
    # 往来要点：先说稳定背景。带了上次的版本号且命中是“没变”，带了没命中是“已更新”，没带是“带回”。
    # 带了在场人物时形态记 actors（看板不折叠这一种），要点再写在场几人、认出几人。
    # 后面接实时动态的字数和带回的话题、约定条数，排障时才看得出这一次到底带回了多少东西。
    if not (if_brief_etag or "").strip():
        stable_phrase, shape = "带回稳定背景", "first"
    elif proj.stable_unchanged:
        stable_phrase, shape = "稳定背景没变", "plain"
    else:
        stable_phrase, shape = "稳定背景已更新", "updated"
    parts = [f"在场 {len(actors)} 人，认出 {len(proj.actor_cards)} 人"] if actors else []
    if actors:
        shape = "actors"
    parts.append(stable_phrase)
    parts.append(f"实时动态 {len(proj.live_context or '')} 字")
    if include_topics:
        parts.append(f"话题 {len(proj.fresh_topics)} 条")
    parts.append(f"约定 {len(proj.open_promises)} 条")
    if proj.board_messages:
        parts.append(f"留言 {len(proj.board_messages)} 条")
    note_interaction(kind=KIND_PULL, branch_id=branch_id, shape=shape, scope=target_visibility, summary=" · ".join(parts))
    # 放进这次响应的留言就算读过了：此后不再反复返回给它，看板上记下是谁几点读的
    await ctx.board.mark_read(
        message_ids=[item.id for item in proj.board_messages],
        target_branch=branch_id,
    )
    return ContextViewOut(
        brief_etag=proj.brief_etag,
        stable_unchanged=proj.stable_unchanged,
        stable_brief=proj.stable_brief,
        live_context=proj.live_context,
        actor_cards=[
            ActorCardOut(
                person_id=card.person_id,
                display_name=card.display_name,
                hint=card.hint,
                platforms=card.platforms,
            )
            for card in proj.actor_cards
        ],
        fresh_topics=[to_topic_projection_out(t) for t in proj.fresh_topics],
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
        active_sessions=[
            ActiveSessionOut(
                checkout_id=s.checkout_id,
                branch_id=s.branch_id,
                external_session_id=s.external_session_id,
                title=s.title,
                platform=s.platform,
                room_id=s.room_id,
                segment_title=s.segment_title,
                save_id=s.save_id,
                started_at_ms=s.started_at_ms,
                last_heartbeat_ms=s.last_heartbeat_ms,
                live_status=s.live_status,
                phase=getattr(s, "phase", "live"),
                countdown_ends_at_ms=getattr(s, "countdown_ends_at_ms", None),
                stream_url=getattr(s, "stream_url", ""),
            )
            for s in proj.active_sessions
        ],
        active_game_sessions=[
            ActiveSessionOut(
                checkout_id=s.checkout_id,
                branch_id=s.branch_id,
                external_session_id=s.external_session_id,
                title=s.title,
                platform=s.platform,
                room_id=s.room_id,
                segment_title=s.segment_title,
                save_id=s.save_id,
                started_at_ms=s.started_at_ms,
                last_heartbeat_ms=s.last_heartbeat_ms,
                live_status=s.live_status,
                phase=getattr(s, "phase", "live"),
                countdown_ends_at_ms=getattr(s, "countdown_ends_at_ms", None),
                stream_url=getattr(s, "stream_url", ""),
            )
            for s in proj.active_game_sessions
        ],
        save_brief=proj.save_brief,
        pending_outbound_signals=[
            SessionSignalOut(
                id=sig.id,
                checkout_id=sig.checkout_id,
                direction=sig.direction,
                kind=sig.kind,
                source_branch=sig.source_branch,
                source_scope=sig.source_scope,
                target_branch=sig.target_branch,
                target_scope=sig.target_scope,
                visibility=sig.visibility,
                requester=sanitize_for_model(sig.requester),
                content=sanitize_for_model(sig.content),
                media_id=sig.media_id,
                reply_back=sig.reply_back,
                status=sig.status,
                reply_note=sanitize_for_model(sig.reply_note),
                notified_at_ms=sig.notified_at_ms,
                created_at_ms=sig.created_at_ms,
                updated_at_ms=sig.updated_at_ms,
            )
            for sig in proj.pending_outbound_signals
        ],
        board_messages=[to_board_message_out(item) for item in proj.board_messages],
        upcoming_schedule=[to_schedule_projection_out(item) for item in proj.upcoming_schedule],
        schedule_window_start=proj.schedule_window_start,
        schedule_window_end=proj.schedule_window_end,
    )


@router.post("/api/v1/topics/{topic_id}/consume")
async def consume_topic(
    topic_id: int,
    payload: TopicConsumeIn,
    ctx: CtxDep,
) -> Dict[str, Any]:
    """显式记录某分支已聊过某条待聊话题，防止后续在其他分支机械复读。"""
    # 往来要点先补种类与归属端，查不到话题抛 404 时原因由异常处理器记录
    note_interaction(kind=KIND_TOPIC, branch_id=payload.branch_id, summary=f"话题 #{topic_id}")
    updated = await ctx.db.run(
        lambda c: ctx.topics_repo.mark_consumed(c, topic_id=topic_id, branch_id=payload.branch_id)
    )
    if updated is None:
        raise HTTPException(status_code=404, detail=f"待聊话题不存在: topic_id={topic_id}")
    return {"ok": True, "topic_id": updated.id, "consumed_branches": updated.consumed_branches}


@router.post("/api/v1/archive/ingest", response_model=ArchiveIngestOut)
async def ingest_archive(payload: ArchiveIngestIn, ctx: CtxDep) -> ArchiveIngestOut:
    """将场次目录与细粒度原始证据幂等归档到 L0 原件书库（绝不进入日内摘要）。"""

    def _op(
        conn: sqlite3.Connection,
    ) -> Tuple[Optional[int], List[int], int, List[Tuple[str, int, str]]]:
        ep_id: Optional[int] = None
        embed_items: List[Tuple[str, int, str]] = []
        ext_ep_cache: Dict[str, Optional[int]] = {}

        # 解析本批默认归属场次：携带完整 episode 时先幂等登记，仅携带 external_episode_id 时复用已有场次 ID（供分片续传）
        if payload.episode is not None:
            ep_in = payload.episode
            ep_branch = ep_in.branch_id.strip() or payload.branch_id
            ep_row = ctx.episodes_repo.upsert_episode(
                conn,
                branch_id=ep_branch,
                external_episode_id=ep_in.external_episode_id,
                kind=ep_in.kind,
                title=ep_in.title,
                platform=ep_in.platform,
                save_id=ep_in.save_id,
                visibility=normalize_visibility(ep_in.visibility, default="public"),
                started_at_ms=ep_in.started_at_ms,
                ended_at_ms=ep_in.ended_at_ms,
                overview=ep_in.overview,
                metadata=ep_in.metadata,
            )
            ep_id = ep_row.id
            ext_ep_cache[ep_row.external_episode_id] = ep_row.id
            if ep_row.overview:
                embed_items.append(("episode", ep_row.id, f"{ep_row.title} {ep_row.overview}".strip()))
        elif payload.external_episode_id and payload.external_episode_id.strip():
            ext_key = payload.external_episode_id.strip()
            existing = ctx.episodes_repo.get_by_external(
                conn, branch_id=payload.branch_id, external_episode_id=ext_key
            )
            ep_id = existing.id if existing is not None else None
            ext_ep_cache[ext_key] = ep_id

        def _resolve_record_episode_id(rec_ext_id: Optional[str]) -> Optional[int]:
            # 单条记录显式指定 external_episode_id 时优先按该场次绑定，否则沿用本批默认场次
            clean = (rec_ext_id or "").strip()
            if not clean:
                return ep_id
            if clean not in ext_ep_cache:
                found = ctx.episodes_repo.get_by_external(
                    conn, branch_id=payload.branch_id, external_episode_id=clean
                )
                ext_ep_cache[clean] = found.id if found is not None else None
            return ext_ep_cache[clean] if ext_ep_cache[clean] is not None else ep_id

        new_records = [
            NewEpisodeRecord(
                idempotency_key=rec.idempotency_key,
                episode_id=_resolve_record_episode_id(rec.external_episode_id),
                branch_id=payload.branch_id,
                record_type=rec.record_type,
                actor_role=rec.actor_role,
                visibility=normalize_visibility(rec.visibility, default="public"),
                occurred_at_ms=rec.occurred_at_ms,
                save_id=rec.save_id,
                title=rec.title,
                content=rec.content,
                verbatim=rec.verbatim,
                metadata=rec.metadata,
            )
            for rec in payload.records
        ]
        res = ctx.episodes_repo.ingest_records(conn, new_records)
        for rid in res.inserted_ids:
            saved = ctx.episodes_repo.get_record_by_id(conn, rid)
            if saved is not None:
                text = f"{saved.title} {saved.content}".strip()
                if text:
                    embed_items.append(("record", saved.id, text))
        return ep_id, res.inserted_ids, res.deduplicated_count, embed_items

    episode_id, inserted_ids, deduplicated, to_embed = await ctx.db.run(_op)
    if ctx.config.embedding.auto_index and to_embed:
        await ctx.retrieval.index_items(to_embed)
    # 往来要点：“N 条原件 · 入库 A”，判重不为 0 才接在后面
    archive_summary = f"{len(payload.records)} 条原件 · 入库 {len(inserted_ids)}"
    if deduplicated:
        archive_summary += f" · 判重 {deduplicated}"
    note_interaction(kind=KIND_ARCHIVE, branch_id=payload.branch_id, summary=archive_summary)
    return ArchiveIngestOut(
        episode_id=episode_id,
        accepted=len(inserted_ids),
        deduplicated=deduplicated,
        inserted_ids=inserted_ids,
    )


@router.post("/api/v1/knowledge/ingest", response_model=KnowledgeIngestOut)
async def ingest_knowledge(payload: KnowledgeIngestIn, ctx: CtxDep) -> KnowledgeIngestOut:
    """批量写入 L2 实体节点与关系事实边，自动关联已绑定人物并跳过遗忘账号。"""
    # 编排（遗忘名单过滤、person_id 关联、幂等写入与向量索引）收口在 core 事件上报用例
    stats = await ctx.event_ingest.ingest_knowledge(
        branch_id=payload.branch_id,
        entities=[_entity_in_to_draft(ent) for ent in payload.entities],
        relations=[_relation_in_to_draft(rel) for rel in payload.relations],
    )
    # 往来要点：“实体 E 个 · 关系 R 条”，判重和因遗忘跳过的数量不为 0 才接在后面
    knowledge_summary = f"实体 {stats.entities_upserted} 个 · 关系 {stats.relations_accepted} 条"
    if stats.relations_deduplicated:
        knowledge_summary += f" · 判重 {stats.relations_deduplicated}"
    if stats.skipped_forgotten:
        knowledge_summary += f" · 因遗忘跳过 {stats.skipped_forgotten}"
    note_interaction(kind=KIND_KNOWLEDGE, branch_id=payload.branch_id, summary=knowledge_summary)
    return KnowledgeIngestOut(
        entities_upserted=stats.entities_upserted,
        relations_accepted=stats.relations_accepted,
        relations_deduplicated=stats.relations_deduplicated,
        skipped_forgotten=stats.skipped_forgotten,
    )


@router.post("/api/v1/sightings")
async def ingest_sighting(payload: SightingIngestIn, ctx: CtxDep) -> Dict[str, Any]:
    """接收外部平台（B站/X/RSS/Telegram/群聊）的结构化见闻，委托核心用例幂等入库。"""
    try:
        result = await ctx.event_ingest.ingest_sighting(
            SightingDraft(
                idempotency_key=payload.idempotency_key,
                branch_id=payload.branch_id,
                title=payload.title,
                summary=payload.summary,
                reaction=payload.reaction,
                scope_type=payload.scope_type,
                epistemic=payload.epistemic,
                visibility=payload.visibility,
                event_date=payload.event_date,
                event_end_date=payload.event_end_date,
                event_time_label=payload.event_time_label,
                origin_scope=payload.origin_scope,
                source_platform=payload.source_platform,
                source_url=payload.source_url,
                source_author=payload.source_author,
                tags=list(payload.tags),
                cross_branch_allowed=payload.cross_branch_allowed,
                occurred_at_ms=payload.occurred_at_ms,
                ttl_ms=payload.ttl_ms,
                supersedes_ids=list(payload.supersedes_ids),
            )
        )
    except SightingRejected as exc:
        raise HTTPException(status_code=400, detail=f"{exc.field}：{exc.reason}") from exc
    note_interaction(
        kind=KIND_TOPIC,
        branch_id=payload.branch_id,
        scope=result.effective_visibility,
        summary=f"见闻入库 · #{result.topic.id}" + (" · 判重" if result.deduplicated else ""),
    )
    return {
        "ok": True,
        "deduplicated": result.deduplicated,
        "topic_id": result.topic.id,
        "superseded_ids": result.superseded_ids,
    }


@router.get("/api/v1/views/sightings", response_model=SightingsViewOut)
async def get_sightings_view(
    ctx: CtxDep,
    branch_id: str = Query(..., min_length=1),
    target_visibility: str = Query(default="public"),
    context_scope: str = Query(default="", max_length=256),
    mode: str = Query(default="fresh"),
    limit: int = Query(default=8, ge=1, le=30),
) -> SightingsViewOut:
    """为主动杂谈与跨端搬运返回排序后的可见见闻候选（严格执行原群隔离与传闻护栏）。"""
    clean_mode = mode if mode in ("fresh", "upcoming", "all") else "fresh"
    vis = normalize_visibility(target_visibility, default="public")
    items = await ctx.projector.list_proactive_sightings(
        branch_id=branch_id,
        target_visibility=vis,
        context_scope=context_scope,
        mode=clean_mode,
        limit=limit,
    )
    note_interaction(
        kind=KIND_PULL,
        branch_id=branch_id,
        scope=vis,
        summary=f"拉取见闻候选 · {len(items)} 条",
    )
    return SightingsViewOut(
        ok=True,
        mode=clean_mode,
        items=[to_topic_projection_out(item) for item in items],
    )


@router.get("/api/v1/views/recall")
async def recall_life_view(
    ctx: CtxDep,
    query: str = Query(default="", max_length=200),
    days: int = Query(default=30, ge=0, le=365),
    limit: int = Query(default=5, ge=1, le=20),
    target_visibility: str = Query(default="public"),
    branch_id: Optional[str] = Query(default=None),
    high_confidence_only: bool = Query(default=False),
    include_structured: bool = Query(default=False),
    time_range: Optional[str] = Query(default=None, max_length=80),
    source: Optional[str] = Query(default=None, max_length=40),
    reference_time_ms: Optional[int] = Query(default=None, ge=0),
    context_scope: str = Query(default="", max_length=256),
) -> Dict[str, Any]:
    """双通路回忆检索：支持按主题（向量+全文+平台筛选）与按相对/绝对日期翻看时间表（与 MCP 同源）。"""
    clean_query = query.strip()
    clean_time_range = time_range.strip() if time_range and time_range.strip() else None
    clean_source = source.strip() if source and source.strip() else None
    if not clean_query and not clean_time_range:
        raise HTTPException(status_code=422, detail="query 与 time_range 至少填写一项")

    vis = normalize_visibility(target_visibility, default="public")
    clean_branch = branch_id.strip() if branch_id and branch_id.strip() else None
    # 往来要点只写固定维度词与天数/条数，绝不回写检索词、原始时间表达式或来源原串
    scope_desc = "按时间段" if clean_time_range else f"近 {days} 天"
    if clean_source:
        scope_desc += " · 按来源筛选"

    if include_structured:
        res = await ctx.projector.recall_life_structured(
            query=clean_query,
            days=days,
            limit=limit,
            target_visibility=vis,
            exclude_branch=clean_branch,
            high_confidence_only=high_confidence_only,
            time_range=clean_time_range,
            source=clean_source,
            reference_time_ms=reference_time_ms,
            context_scope=context_scope,
        )
        note_interaction(
            kind=KIND_RECALL,
            branch_id=clean_branch or "",
            scope=vis,
            summary=f"{scope_desc} · 命中 {len(res.hits)} 条",
        )
        return {
            "ok": True,
            "text": res.text,
            "strong_hit": res.strong_hit,
            "hits": [
                {
                    "item_type": h.item_type,
                    "item_id": h.item_id,
                    "text": h.text,
                    "score": round(h.score, 4),
                    "occurred_at_ms": h.occurred_at_ms,
                    "strong_hit": h.strong_hit,
                }
                for h in res.hits
            ],
        }
    text = await ctx.projector.recall_life(
        query=clean_query,
        days=days,
        limit=limit,
        target_visibility=vis,
        exclude_branch=clean_branch,
        high_confidence_only=high_confidence_only,
        time_range=clean_time_range,
        source=clean_source,
        reference_time_ms=reference_time_ms,
        context_scope=context_scope,
    )
    note_interaction(kind=KIND_RECALL, branch_id=clean_branch or "", scope=vis, summary=scope_desc)
    return {"ok": True, "text": text}


@router.get("/api/v1/stream/notifications")
async def stream_notifications(ctx: CtxDep) -> StreamingResponse:
    """SSE 实时通知流：推送稳定背景变更与场次在线状态变化。"""
    queue = ctx.broker.subscribe()

    async def _gen() -> AsyncIterator[str]:
        try:
            yield 'event: connected\ndata: {"ok": true}\n\n'
            while True:
                try:
                    msg = await asyncio.wait_for(queue.get(), timeout=15.0)
                    yield msg
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
        except asyncio.CancelledError:
            pass
        finally:
            ctx.broker.unsubscribe(queue)

    return StreamingResponse(_gen(), media_type="text/event-stream")


def _command_to_out(cmd: BranchCommand) -> BranchCommandOut:
    """把内存态跨端控制指令快照映射为 HTTP 响应模型。"""
    return BranchCommandOut(
        ok=True,
        command_id=cmd.command_id,
        target_branch=cmd.target_branch,
        source_branch=cmd.source_branch,
        action=cmd.action,
        reason=cmd.reason,
        requester=cmd.requester,
        status=cmd.status,
        outcome=cmd.outcome,
        message=cmd.message,
        created_at_ms=cmd.created_at_ms,
        resolved_at_ms=cmd.resolved_at_ms,
    )


@router.post("/api/v1/branches/{target_branch}/commands", response_model=BranchCommandOut)
async def dispatch_branch_command(
    target_branch: str,
    payload: BranchCommandIn,
    ctx: CtxDep,
) -> BranchCommandOut:
    """向指定常驻端派发跨端控制指令（经 SSE 秒推，支持同步等待回执且超时作废）。"""
    clean_target = target_branch.strip().lower()
    if not clean_target:
        raise HTTPException(status_code=400, detail="目标分支标识不能为空")
    known_ext_ids = await ctx.db.run(
        lambda c: [item.external_id for item in ctx.persons_repo.list_all_identities(c)]
    )
    clean_reason = sanitize_for_model(payload.reason, known_ext_ids)
    clean_requester = sanitize_for_model(payload.requester, known_ext_ids)
    cmd = await ctx.branch_commands.dispatch(
        target_branch=clean_target,
        source_branch=payload.source_branch,
        action=payload.action,
        reason=clean_reason,
        requester=clean_requester,
        source_scope=payload.source_scope,
        visibility=normalize_visibility(payload.visibility, default="group"),
        wait_ms=payload.wait_ms,
        ttl_ms=payload.ttl_ms,
    )
    # 往来要点只记目标端、动作与结果码，绝不落具体聊天内容或称呼
    note_interaction(
        kind=KIND_SIGNAL,
        branch_id=payload.source_branch.strip(),
        scope=payload.visibility,
        summary=f"跨端指令 {clean_target} · {cmd.action} -> {cmd.outcome or cmd.status}",
    )
    return _command_to_out(cmd)


@router.get("/api/v1/branches/{target_branch}/commands/pending", response_model=BranchCommandsPendingOut)
async def list_pending_branch_commands(
    target_branch: str,
    ctx: CtxDep,
) -> BranchCommandsPendingOut:
    """目标端拉取待处理的跨端控制指令（供 SSE 断线兜底轮询）。"""
    clean_target = target_branch.strip().lower()
    pending = ctx.branch_commands.list_pending(clean_target)
    return BranchCommandsPendingOut(
        ok=True,
        target_branch=clean_target,
        commands=[_command_to_out(item) for item in pending],
    )


@router.post("/api/v1/branches/{target_branch}/commands/{command_id}/ack", response_model=BranchCommandOut)
async def ack_branch_command(
    target_branch: str,
    command_id: str,
    payload: BranchCommandAckIn,
    ctx: CtxDep,
) -> BranchCommandOut:
    """目标端回执跨端控制指令结果，立即唤醒正在等待的发起端。"""
    clean_target = target_branch.strip().lower()
    updated = ctx.branch_commands.ack(
        target_branch=clean_target,
        command_id=command_id,
        status=payload.status,
        outcome=payload.outcome,
        message=payload.message,
    )
    if updated is None:
        raise HTTPException(status_code=404, detail=f"跨端指令不存在: {command_id}")
    note_interaction(
        kind=KIND_SIGNAL,
        branch_id=clean_target,
        summary=f"指令回执 {updated.action} -> {updated.outcome or updated.status}",
    )
    return _command_to_out(updated)
