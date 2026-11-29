"""常驻端事件上报与实体关系图谱写入用例。

承接原始事件幂等落库、遗忘请求处理与 L2 实体关系图谱写入的编排，
供 HTTP 路由与会话签入共用；本模块不包含任何 HTTP 传输细节，
事务统一由 ``MaiGODatabase.run`` 在用例边界提交。
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from maigo.core.digest import BackgroundSynthesizer
from maigo.core.identity import IdentityService
from maigo.core.models import NewExperienceEvent, NewKnowledgeRelation
from maigo.core.privacy import normalize_visibility
from maigo.core.recall import HybridRecallService
from maigo.runtime import ClockMs
from maigo.storage import MaiGODatabase
from maigo.storage.repos import (
    EpisodeRepo,
    ExperienceEventRepo,
    KnowledgeGraphRepo,
    PersonRepo,
    SessionRepo,
)

# SSE 通知流的事件名常量（与 server/routes/sync.py 的 SSE 帧格式对应）
EVENT_EVENTS_INGESTED = "events_ingested"

# 通知回调：向 SSE 广播中心投递事件名与数据帧（容器装配时注入，非阻塞同步调用）
Notifier = Callable[[str, Dict[str, Any]], None]


@dataclass(frozen=True)
class KnowledgeEntityDraft:
    """待写入实体图谱的节点草稿（与 HTTP 入站契约字段一一对应）。"""

    entity_type: str = "concept"
    canonical_key: str = ""
    name: str = ""
    platform: str = ""
    external_id: str = ""
    save_id: Optional[str] = None
    visibility: str = "public"
    summary: str = ""
    aliases: List[str] = field(default_factory=list)
    attributes: Dict[str, Any] = field(default_factory=dict)
    seen_at_ms: Optional[int] = None


@dataclass(frozen=True)
class KnowledgeRelationDraft:
    """待写入实体图谱的事实边草稿（含主语/宾语节点草稿）。"""

    idempotency_key: str = ""
    subject: KnowledgeEntityDraft = field(default_factory=KnowledgeEntityDraft)
    predicate: str = "interacted_with"
    object_entity: Optional[KnowledgeEntityDraft] = None
    object_text: str = ""
    fact_text: str = ""
    quote: str = ""
    visibility: str = "public"
    save_id: Optional[str] = None
    external_episode_id: Optional[str] = None
    confidence: float = 0.8
    status: str = "active"
    occurred_at_ms: int = 0


@dataclass(frozen=True)
class KnowledgeIngestStats:
    """实体关系图谱写入结果统计与待向量化条目。"""

    entities_upserted: int = 0
    relations_accepted: int = 0
    relations_deduplicated: int = 0
    skipped_forgotten: int = 0
    to_embed: List[Tuple[str, int, str]] = field(default_factory=list)


@dataclass(frozen=True)
class EventIngestResult:
    """原始事件批量上报结果。"""

    accepted: int = 0
    deduplicated: int = 0
    inserted_ids: List[int] = field(default_factory=list)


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
        identity: IdentityService,
        retrieval: HybridRecallService,
        bg_synthesizer: BackgroundSynthesizer,
        notifier: Notifier,
        auto_index_embeddings: bool,
    ) -> None:
        self._db = db
        self._clock_ms = clock_ms
        self._events_repo = events_repo
        self._sessions_repo = sessions_repo
        self._persons_repo = persons_repo
        self._episodes_repo = episodes_repo
        self._knowledge_repo = knowledge_repo
        self._identity = identity
        self._retrieval = retrieval
        self._bg_synthesizer = bg_synthesizer
        self._notifier = notifier
        self._auto_index_embeddings = auto_index_embeddings

    async def ingest_events(self, events: Sequence[NewExperienceEvent]) -> EventIngestResult:
        """批量幂等落库原始事件，处理遗忘请求并唤醒后台整理。

        执行顺序：先执行显式遗忘请求（在入库前拦截后续写入）-> 单事务写入事件、
        登记人物互动、更新存档状态与分支在线状态 -> 通知整理引擎 -> 广播 SSE。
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
            pending = self._events_repo.count_unsynthesized(conn)
            return res.inserted_ids, res.deduplicated_count, pending

        inserted_ids, deduplicated, pending = await self._db.run(_op)
        self._bg_synthesizer.notify_new_events(pending)
        if inserted_ids:
            self._notifier(
                EVENT_EVENTS_INGESTED,
                {"count": len(inserted_ids), "ts_ms": int(self._clock_ms())},
            )
        return EventIngestResult(accepted=len(inserted_ids), deduplicated=deduplicated, inserted_ids=inserted_ids)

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
