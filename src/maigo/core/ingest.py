"""常驻端事件上报与实体关系图谱写入用例。

承接原始事件幂等落库、遗忘请求处理与 L2 实体关系图谱写入的编排，
供 HTTP 路由与会话签入共用；本模块不包含任何 HTTP 传输细节，
事务统一由 ``MaiGODatabase.run`` 在用例边界提交。
"""

from __future__ import annotations

import sqlite3
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from maigo.core.content_guard import check_sighting_content
from maigo.core.digest import BackgroundSynthesizer
from maigo.core.identity import IdentityService
from maigo.core.interests import InterestEngine
from maigo.core.models import (
    EventIngestResult,
    KnowledgeEntityDraft,
    KnowledgeIngestStats,
    KnowledgeRelationDraft,
    NewExperienceEvent,
    NewKnowledgeRelation,
    SightingDraft,
    SightingIngestResult,
    TopicSeedRow,
)
from maigo.core.privacy import normalize_visibility
from maigo.core.recall import HybridRecallService
from maigo.runtime import ClockMs, get_logger
from maigo.storage import MaiGODatabase
from maigo.storage.repos import (
    EpisodeRepo,
    ExperienceEventRepo,
    KnowledgeGraphRepo,
    PersonRepo,
    SessionRepo,
    TopicSeedRepo,
)

logger = get_logger("core.ingest")

# SSE 通知流的事件名常量（与 server/routes/sync.py 的 SSE 帧格式对应）
EVENT_EVENTS_INGESTED = "events_ingested"
EVENT_BRIEF_UPDATED = "brief_updated"

# 通知回调：向 SSE 广播中心投递事件名与数据帧（容器装配时注入，非阻塞同步调用）
Notifier = Callable[[str, Dict[str, Any]], None]


class SightingRejected(Exception):
    """见闻入库被内容安全规则拒绝，由 HTTP/MCP 接口层转换为参数错误提示。"""

    def __init__(self, field: str, reason: str) -> None:
        super().__init__(f"{field}：{reason}")
        self.field = field
        self.reason = reason


class EventIngestService:
    """原始事件上报与实体关系图谱写入的用例编排。

    触发条件：常驻端上报事件、看板快捷录入/模拟事件、签入时回写实体社交事实；
    事务边界：``ingest_events`` 与 ``ingest_knowledge`` 各自通过 ``db.run`` 独立成事务，
    ``write_knowledge`` 为纯同步写入步骤，事务由调用方（如会话签入）统一承载。
    """

    def __init__(
        self,
        *,
        db: MaiGODatabase,
        clock_ms: ClockMs,
        events_repo: ExperienceEventRepo,
        sessions_repo: SessionRepo,
        persons_repo: PersonRepo,
        episodes_repo: EpisodeRepo,
        knowledge_repo: KnowledgeGraphRepo,
        topics_repo: TopicSeedRepo,
        interest_engine: InterestEngine,
        identity: IdentityService,
        retrieval: HybridRecallService,
        bg_synthesizer: BackgroundSynthesizer,
        notifier: Notifier,
        auto_index_embeddings: bool,
        default_topic_ttl_ms: int = 7 * 24 * 3600 * 1000,
    ) -> None:
        self._db = db
        self._clock_ms = clock_ms
        self._events_repo = events_repo
        self._sessions_repo = sessions_repo
        self._persons_repo = persons_repo
        self._episodes_repo = episodes_repo
        self._knowledge_repo = knowledge_repo
        self._topics_repo = topics_repo
        self._interest_engine = interest_engine
        self._identity = identity
        self._retrieval = retrieval
        self._bg_synthesizer = bg_synthesizer
        self._notifier = notifier
        self._auto_index_embeddings = auto_index_embeddings
        self._default_topic_ttl_ms = default_topic_ttl_ms

    async def ingest_events(
        self,
        events: Sequence[NewExperienceEvent],
        after_event_insert: Optional[Callable[[sqlite3.Connection, Sequence[int]], None]] = None,
    ) -> EventIngestResult:
        """批量幂等落库原始事件，处理遗忘请求并唤醒后台整理。

        执行顺序：先执行显式遗忘请求（在入库前拦截后续写入）-> 单事务写入事件、
        登记人物互动、更新存档状态与分支在线状态 -> 通知整理引擎 -> 广播 SSE。

        ``after_event_insert`` 是可选回调：事件插入之后、事务提交之前，
        在同一个事务里被调用，拿到连接与本次新插入的事件编号列表；
        留言板用它把留言与对应的原始事件写进同一事务，避免出现事件入库了、留言没入库的中间状态。
        回调自身不得提交或回滚事务；未传入时行为与原先完全一致。
        """
        if not events:
            return EventIngestResult()

        # 先执行显式遗忘请求，确保在入库同批前就拦截后续写入
        for event in events:
            if event.kind == "forget_request":
                for actor in event.actors:
                    await self._identity.forget_identity(platform=actor.platform, external_id=actor.external_id)

        def _op(conn: sqlite3.Connection) -> Tuple[List[int], int, int]:
            res = self._events_repo.ingest_batch(conn, list(events))
            branches_seen: set[str] = set()
            for eid in res.inserted_ids:
                ev = self._events_repo.get_by_id(conn, eid)
                if ev is None:
                    continue
                branches_seen.add(ev.branch_id)
                if ev.kind != "forget_request" and ev.actors:
                    self._identity.record_event_actors_sync(
                        conn,
                        event_id=ev.id,
                        branch_id=ev.branch_id,
                        visibility=ev.visibility,
                        summary=ev.summary,
                        occurred_at_ms=ev.occurred_at_ms,
                        actors=ev.actors,
                    )
                if ev.save_id and ev.kind in ("milestone", "interaction"):
                    self._sessions_repo.upsert_save_state(
                        conn,
                        save_id=ev.save_id,
                        branch_id=ev.branch_id,
                        summary=ev.summary,
                    )
            for event in events:
                branches_seen.add(event.branch_id)
            for branch_id in branches_seen:
                self._sessions_repo.touch_branch(conn, branch_id=branch_id, mode="streaming", status="online")
            # 事件及其连带写入完成后再调回调：留言要引用事件编号，且必须与事件同事务提交
            if after_event_insert is not None:
                after_event_insert(conn, res.inserted_ids)
            pending = self._events_repo.count_unsynthesized(conn)
            return res.inserted_ids, res.deduplicated_count, pending

        inserted_ids, deduplicated, pending = await self._db.run(_op)
        self._bg_synthesizer.notify_new_events(pending)
        if inserted_ids:
            self._notifier(
                EVENT_EVENTS_INGESTED,
                {"count": len(inserted_ids), "ts_ms": int(self._clock_ms())},
            )
        # pending 一并带回，供上报事件的往来要点写“还有 N 条没整理”
        return EventIngestResult(
            accepted=len(inserted_ids),
            deduplicated=deduplicated,
            inserted_ids=inserted_ids,
            pending_unsynthesized=pending,
        )

    def write_knowledge(
        self,
        conn: sqlite3.Connection,
        *,
        branch_id: str,
        entities: Sequence[KnowledgeEntityDraft],
        relations: Sequence[KnowledgeRelationDraft],
        default_episode_id: Optional[int] = None,
    ) -> KnowledgeIngestStats:
        """在调用方持有的 SQLite 写事务中同步写入实体节点与关系边。

        执行顺序：先校验外部账号是否命中遗忘名单 -> 已绑定账号挂接 person_id -> 幂等写入
        实体与关系边 -> 收集新建关系边的待向量化文本返回给异步层建索引。
        注意：本方法不自行提交事务，须由调用方通过 ``db.run`` 在用例边界统一提交。
        """
        entities_upserted = 0
        relations_accepted = 0
        relations_dedup = 0
        skipped_forgotten = 0
        to_embed: List[Tuple[str, int, str]] = []

        def _upsert_entity(ent: KnowledgeEntityDraft) -> Tuple[Optional[int], bool]:
            plat = ent.platform.strip()
            ext_id = ent.external_id.strip()
            person_id: Optional[int] = None
            if plat and ext_id:
                if self._persons_repo.is_forgotten_hash(conn, self._identity.hash_identity(plat, ext_id)):
                    return None, True
                ident = self._persons_repo.get_identity(conn, platform=plat, external_id=ext_id)
                if ident is not None:
                    person_id = ident.person_id
            row = self._knowledge_repo.upsert_entity(
                conn,
                entity_type=ent.entity_type,
                canonical_key=ent.canonical_key,
                name=ent.name,
                person_id=person_id,
                save_id=ent.save_id,
                visibility=normalize_visibility(ent.visibility, default="public"),
                summary=ent.summary,
                aliases=ent.aliases,
                attributes=ent.attributes,
                seen_at_ms=ent.seen_at_ms,
            )
            return row.id, False

        for ent in entities:
            eid, forgotten = _upsert_entity(ent)
            if forgotten:
                skipped_forgotten += 1
            elif eid is not None:
                entities_upserted += 1

        for rel in relations:
            subj_id, subj_forgotten = _upsert_entity(rel.subject)
            if subj_forgotten or subj_id is None:
                skipped_forgotten += 1
                continue
            obj_id: Optional[int] = None
            if rel.object_entity is not None:
                obj_id, obj_forgotten = _upsert_entity(rel.object_entity)
                if obj_forgotten:
                    skipped_forgotten += 1
                    continue
            ep_id = default_episode_id
            if rel.external_episode_id:
                ep = self._episodes_repo.get_by_external(
                    conn, branch_id=branch_id, external_episode_id=rel.external_episode_id
                )
                if ep is not None:
                    ep_id = ep.id
            rel_id, created = self._knowledge_repo.upsert_relation(
                conn,
                NewKnowledgeRelation(
                    idempotency_key=rel.idempotency_key,
                    branch_id=branch_id,
                    subject_entity_id=subj_id,
                    predicate=rel.predicate,
                    object_entity_id=obj_id,
                    object_text=rel.object_text,
                    fact_text=rel.fact_text,
                    quote=rel.quote,
                    visibility=normalize_visibility(rel.visibility, default="public"),
                    save_id=rel.save_id,
                    episode_id=ep_id,
                    confidence=rel.confidence,
                    status=rel.status,
                    occurred_at_ms=rel.occurred_at_ms,
                ),
            )
            if created and rel_id > 0:
                relations_accepted += 1
                obj_part = rel.object_entity.name if rel.object_entity is not None else rel.object_text
                embed_text = f"{rel.subject.name} {rel.predicate} {obj_part}：{rel.fact_text}".strip()
                to_embed.append(("relation", rel_id, embed_text))
            else:
                relations_dedup += 1

        return KnowledgeIngestStats(
            entities_upserted=entities_upserted,
            relations_accepted=relations_accepted,
            relations_deduplicated=relations_dedup,
            skipped_forgotten=skipped_forgotten,
            to_embed=to_embed,
        )

    async def ingest_knowledge(
        self,
        *,
        branch_id: str,
        entities: Sequence[KnowledgeEntityDraft],
        relations: Sequence[KnowledgeRelationDraft],
    ) -> KnowledgeIngestStats:
        """独立事务批量写入 L2 实体与关系边，写后按配置异步补齐语义向量。"""
        stats = await self._db.run(
            lambda conn: self.write_knowledge(
                conn,
                branch_id=branch_id,
                entities=entities,
                relations=relations,
            )
        )
        if self._auto_index_embeddings and stats.to_embed:
            await self._retrieval.index_items(stats.to_embed)
        return stats

    async def ingest_sighting(self, draft: SightingDraft) -> SightingIngestResult:
        """接收外部平台或 MCP 上报的结构化见闻，幂等入库、建立向量索引并温和演化兴趣热度。

        触发条件：HTTP ``POST /api/v1/sightings`` 与 MCP ``maigo_report_sighting`` 共用本用例；
        执行顺序：规范可见性与视角归属（外界资讯标 ``system`` 防止误入本人观点与约定，
        群友近况强制移出公开场合）-> 单事务写入关联原始事件与见闻行并记录非传闻接触热度
        -> 唤醒后台整理与异步补齐见闻语义向量 -> 广播 ``brief_updated``。
        """
        # 内容安全守门：政治敏感、引战对立、色暴灰产直接拒绝入库；悲痛悼念仅留作后台认知不主动浮起话题
        safety = check_sighting_content(
            title=draft.title,
            summary=draft.summary,
            reaction=draft.reaction,
            tags=draft.tags,
            source_url=draft.source_url,
        )
        if not safety.allowed:
            logger.warning(f"见闻入库命中安全红线已拦截: branch={draft.branch_id} category={safety.category}")
            raise SightingRejected(field="content", reason=safety.reason)
        effective_cross_allowed = draft.cross_branch_allowed
        if safety.category == "tragedy_obituary":
            effective_cross_allowed = False

        now = int(draft.occurred_at_ms) if draft.occurred_at_ms is not None else int(self._clock_ms())
        ttl = int(draft.ttl_ms) if draft.ttl_ms is not None else int(self._default_topic_ttl_ms)
        expires_at = now + ttl
        scope_type = draft.scope_type if draft.scope_type in ("world", "peer", "self") else "world"
        epistemic = draft.epistemic if draft.epistemic in ("confirmed", "tentative", "rumor") else "confirmed"
        eff_vis = normalize_visibility(draft.visibility, default="public")
        if scope_type == "peer" and eff_vis == "public":
            eff_vis = "group"

        # 外界刷站见闻固定归为 browsed/system，确保他人视频或资讯绝不会在整理阶段误入本人观点与约定
        if scope_type == "world":
            ev_kind, ev_role = "browsed", "system"
        elif scope_type == "peer":
            ev_kind, ev_role = "interaction", "peer"
        else:
            ev_kind, ev_role = "speech", "self"

        ev_meta: Dict[str, Any] = {
            "sighting_direct": True,
            "scope_type": scope_type,
            "epistemic": epistemic,
            "event_date": draft.event_date,
            "event_end_date": draft.event_end_date,
            "event_time_label": draft.event_time_label,
            "source_platform": draft.source_platform,
            "source_url": draft.source_url,
            "source_author": draft.source_author,
            "tags": list(draft.tags),
        }
        ev_summary = f"{draft.title}：{draft.summary}" if draft.title not in draft.summary else draft.summary

        def _op(conn: sqlite3.Connection) -> Tuple[TopicSeedRow, bool, int, List[int]]:
            ing = self._events_repo.ingest_batch(
                conn,
                [
                    NewExperienceEvent(
                        idempotency_key=draft.idempotency_key,
                        branch_id=draft.branch_id,
                        occurred_at_ms=now,
                        kind=ev_kind,
                        actor_role=ev_role,
                        visibility=eff_vis,
                        context_scope=draft.origin_scope,
                        summary=ev_summary,
                        reaction=draft.reaction,
                        metadata=ev_meta,
                    )
                ],
            )
            dedup = ing.deduplicated_count > 0 and not ing.inserted_ids
            if ing.inserted_ids:
                src_ev_id: Optional[int] = ing.inserted_ids[0]
            else:
                existing_ev = conn.execute(
                    "SELECT id FROM experience_events WHERE branch_id = ? AND idempotency_key = ? LIMIT 1",
                    (draft.branch_id, draft.idempotency_key),
                ).fetchone()
                src_ev_id = int(existing_ev["id"]) if existing_ev is not None else None

            topic_row = self._topics_repo.create(
                conn,
                title=draft.title,
                summary=draft.summary,
                reaction=draft.reaction,
                source_branch=draft.branch_id,
                source_event_id=src_ev_id,
                visibility=eff_vis,
                expires_at_ms=expires_at,
                scope_type=scope_type,
                epistemic=epistemic,
                event_date=draft.event_date,
                event_end_date=draft.event_end_date,
                event_time_label=draft.event_time_label,
                origin_scope=draft.origin_scope,
                source_platform=draft.source_platform,
                source_url=draft.source_url,
                source_author=draft.source_author,
                tags=draft.tags,
                cross_branch_allowed=effective_cross_allowed,
            )
            # 若新核实见闻明确声明取代旧误读条目，在同一事务内自动将旧错条归档退场
            archived_ids: List[int] = []
            seen_sup: set[int] = set()
            for raw_sid in draft.supersedes_ids:
                sid = int(raw_sid)
                if sid <= 0 or sid == topic_row.id or sid in seen_sup:
                    continue
                seen_sup.add(sid)
                old_row = self._topics_repo.get_by_id(conn, sid)
                if old_row is not None and old_row.status != "archived":
                    self._topics_repo.update(conn, sid, status="archived")
                    archived_ids.append(sid)
                if len(archived_ids) >= 10:
                    break
            # 非传闻新见闻温和累加标签接触热度，小道消息不参与兴趣反哺
            if not dedup and topic_row.epistemic != "rumor" and topic_row.tags:
                self._interest_engine.record_exposure(
                    conn,
                    topic_row.tags,
                    event_id=src_ev_id,
                    epistemic=topic_row.epistemic,
                    now_ms_val=now,
                )
            self._sessions_repo.touch_branch(conn, branch_id=draft.branch_id, mode="streaming", status="online")
            pending = self._events_repo.count_unsynthesized(conn)
            return topic_row, dedup, pending, archived_ids

        saved_row, deduplicated, pending, superseded_ids = await self._db.run(_op)
        if not deduplicated:
            self._bg_synthesizer.notify_new_events(pending)
        if not deduplicated and self._auto_index_embeddings:
            embed_text = " ".join(
                p for p in (saved_row.title, saved_row.summary, saved_row.reaction, " ".join(saved_row.tags)) if p
            )
            if embed_text:
                try:
                    await self._retrieval.index_items([("topic", saved_row.id, embed_text)])
                except Exception as exc:
                    logger.warning(f"见闻入库后自动向量化失败（不影响主库落盘）: topic_id={saved_row.id} err={exc}")
        self._notifier(
            EVENT_BRIEF_UPDATED,
            {"reason": "sighting_ingested", "topic_id": saved_row.id, "ts_ms": now},
        )
        return SightingIngestResult(
            topic=saved_row,
            deduplicated=deduplicated,
            effective_visibility=eff_vis,
            superseded_ids=superseded_ids,
        )
