"""常驻接入端流式同步路由（健康检查、事件上报、视图查询、回忆检索与 SSE 通知）。"""

from __future__ import annotations

import asyncio
import sqlite3
from typing import Any, AsyncIterator, Dict, List, Optional, Tuple

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse

from maigo.core.context import parse_active_actors
from maigo.core.ingest import KnowledgeEntityDraft, KnowledgeRelationDraft
from maigo.core.models import NewEpisodeRecord
from maigo.core.privacy import normalize_visibility, sanitize_for_model
from maigo.runtime import get_logger
from maigo.server.auth import CtxDep, require_auth
from maigo.server.schemas import (
    ActiveSessionOut,
    ActorCardOut,
    AnchorProjectionOut,
    ArchiveIngestIn,
    ArchiveIngestOut,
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
    TopicConsumeIn,
    TopicProjectionOut,
    to_new_event,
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
    if not items:
        return EventsIngestOut(accepted=0, deduplicated=0, inserted_ids=[])

    # 编排（遗忘处理、人物互动登记、整理唤醒与 SSE 广播）收口在 core 事件上报用例
    result = await ctx.event_ingest.ingest_events([to_new_event(item) for item in items])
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
) -> ContextViewOut:
    """拉取按场合与分支裁剪的快慢分层视图（支持 etag 命中省略慢层）。"""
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
        fresh_topics=[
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
            )
            for s in proj.active_sessions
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
                reply_back=sig.reply_back,
                status=sig.status,
                reply_note=sanitize_for_model(sig.reply_note),
                notified_at_ms=sig.notified_at_ms,
                created_at_ms=sig.created_at_ms,
                updated_at_ms=sig.updated_at_ms,
            )
            for sig in proj.pending_outbound_signals
        ],
    )


@router.post("/api/v1/topics/{topic_id}/consume")
async def consume_topic(
    topic_id: int,
    payload: TopicConsumeIn,
    ctx: CtxDep,
) -> Dict[str, Any]:
    """显式记录某分支已聊过某条话头，防止后续在其他分支机械复读。"""
    updated = await ctx.db.run(
        lambda c: ctx.topics_repo.mark_consumed(c, topic_id=topic_id, branch_id=payload.branch_id)
    )
    if updated is None:
        raise HTTPException(status_code=404, detail=f"话头不存在: topic_id={topic_id}")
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
    return KnowledgeIngestOut(
        entities_upserted=stats.entities_upserted,
        relations_accepted=stats.relations_accepted,
        relations_deduplicated=stats.relations_deduplicated,
        skipped_forgotten=stats.skipped_forgotten,
    )


@router.get("/api/v1/views/recall")
async def recall_life_view(
    ctx: CtxDep,
    query: str = Query(..., min_length=1, max_length=200),
    days: int = Query(default=30, ge=0, le=365),
    limit: int = Query(default=5, ge=1, le=20),
    target_visibility: str = Query(default="public"),
    branch_id: Optional[str] = Query(default=None),
    high_confidence_only: bool = Query(default=False),
    include_structured: bool = Query(default=False),
) -> Dict[str, Any]:
    """按关键词检索跨端原件书库、实体关系与立场约定（与 MCP ``maigo_recall_life`` 同源）。"""
    vis = normalize_visibility(target_visibility, default="public")
    clean_branch = branch_id.strip() if branch_id and branch_id.strip() else None
    if include_structured:
        res = await ctx.projector.recall_life_structured(
            query=query.strip(),
            days=days,
            limit=limit,
            target_visibility=vis,
            exclude_branch=clean_branch,
            high_confidence_only=high_confidence_only,
        )
        if res is not None:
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
        query=query.strip(),
        days=days,
        limit=limit,
        target_visibility=vis,
        exclude_branch=clean_branch,
        high_confidence_only=high_confidence_only,
    )
    return {"ok": True, "text": text}


@router.get("/api/v1/stream/notifications")
async def stream_notifications(ctx: CtxDep) -> StreamingResponse:
    """SSE 实时通知流：推送简报变更与场次在线状态变化。"""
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
