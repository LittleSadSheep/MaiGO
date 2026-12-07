"""原始经历事件仓储（experience_events + experience_events_fts）。"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Sequence

from maigo.core.models import ActorRef, ExperienceEventRow, NewExperienceEvent
from maigo.runtime import ClockMs, now_ms
from maigo.storage.repos._text import build_fts_match, build_trigram_match, count_term_hits, extract_query_terms


@dataclass(frozen=True)
class IngestResult:
    """事件批量入库统计结果。"""

    inserted_ids: List[int]
    deduplicated_count: int


def _row_to_event(row: sqlite3.Row) -> ExperienceEventRow:
    """将数据库行反序列化为强类型事件记录。"""
    raw_actors = json.loads(row["actors_json"] or "[]")
    actors = [
        ActorRef(
            platform=str(item.get("platform", "")).strip(),
            external_id=str(item.get("external_id", "")).strip(),
            display_name=str(item.get("display_name", "")).strip(),
        )
        for item in raw_actors
        if isinstance(item, dict)
    ]
    raw_meta = json.loads(row["metadata_json"] or "{}")
    metadata: Dict[str, Any] = raw_meta if isinstance(raw_meta, dict) else {}
    return ExperienceEventRow(
        id=int(row["id"]),
        idempotency_key=str(row["idempotency_key"]),
        branch_id=str(row["branch_id"]),
        occurred_at_ms=int(row["occurred_at_ms"]),
        ingested_at_ms=int(row["ingested_at_ms"]),
        kind=str(row["kind"]),
        actor_role=str(row["actor_role"]),
        visibility=str(row["visibility"]),
        context_scope=str(row["context_scope"]),
        actors=actors,
        summary=str(row["summary"]),
        verbatim=str(row["verbatim"]),
        reaction=str(row["reaction"]),
        save_id=str(row["save_id"]) if row["save_id"] is not None else None,
        metadata=metadata,
        synthesized_at_ms=int(row["synthesized_at_ms"]) if row["synthesized_at_ms"] is not None else None,
    )


def _query_fts_table(
    conn: sqlite3.Connection,
    *,
    fts_table: str,
    match_expr: str,
    since_ms: int,
    vis_list: Sequence[str],
    limit: int,
    until_ms: Optional[int] = None,
) -> List[ExperienceEventRow]:
    if not match_expr:
        return []
    vis_placeholders = ",".join("?" for _ in vis_list)
    time_clause = "AND e.occurred_at_ms >= ?" if int(since_ms) > 0 else ""
    until_clause = "AND e.occurred_at_ms < ?" if until_ms is not None else ""
    params: List[Any] = [match_expr]
    if int(since_ms) > 0:
        params.append(int(since_ms))
    if until_ms is not None:
        params.append(int(until_ms))
    params.extend(vis_list)
    params.append(max(1, int(limit)))
    try:
        rows = conn.execute(
            f"""
            SELECT e.* FROM {fts_table} f
            JOIN experience_events e ON e.id = f.rowid
            WHERE {fts_table} MATCH ?
              {time_clause}
              {until_clause}
              AND e.visibility IN ({vis_placeholders})
            ORDER BY rank, e.occurred_at_ms DESC
            LIMIT ?
            """,
            tuple(params),
        ).fetchall()
        return [_row_to_event(row) for row in rows]
    except sqlite3.OperationalError:
        return []


class ExperienceEventRepo:
    """负责 ``experience_events`` 的幂等写入、查询与全文检索。"""

    def __init__(self, *, clock_ms: ClockMs = now_ms) -> None:
        self._clock_ms = clock_ms

    def ingest_batch(
        self,
        conn: sqlite3.Connection,
        events: Sequence[NewExperienceEvent],
    ) -> IngestResult:
        """按 ``(branch_id, idempotency_key)`` 幂等写入事件批，返回新增主键与去重数。"""
        inserted_ids: List[int] = []
        deduplicated = 0
        ingested_at = int(self._clock_ms())

        for item in events:
            actors_payload = [
                {
                    "platform": actor.platform.strip(),
                    "external_id": actor.external_id.strip(),
                    "display_name": actor.display_name.strip(),
                }
                for actor in item.actors
            ]
            cursor = conn.execute(
                """
                INSERT OR IGNORE INTO experience_events (
                    idempotency_key, branch_id, occurred_at_ms, ingested_at_ms,
                    kind, actor_role, visibility, context_scope, actors_json,
                    summary, verbatim, reaction, save_id, metadata_json, synthesized_at_ms
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL)
                """,
                (
                    item.idempotency_key,
                    item.branch_id,
                    int(item.occurred_at_ms),
                    ingested_at,
                    item.kind,
                    item.actor_role,
                    item.visibility,
                    item.context_scope,
                    json.dumps(actors_payload, ensure_ascii=False),
                    item.summary,
                    item.verbatim,
                    item.reaction,
                    item.save_id,
                    json.dumps(item.metadata, ensure_ascii=False),
                ),
            )
            if cursor.rowcount == 0 or cursor.lastrowid is None:
                deduplicated += 1
            else:
                inserted_ids.append(int(cursor.lastrowid))
        return IngestResult(inserted_ids=inserted_ids, deduplicated_count=deduplicated)

    def get_by_id(self, conn: sqlite3.Connection, event_id: int) -> Optional[ExperienceEventRow]:
        """按主键查询单条事件。"""
        row = conn.execute("SELECT * FROM experience_events WHERE id = ?", (int(event_id),)).fetchone()
        return _row_to_event(row) if row is not None else None

    def count_unsynthesized(self, conn: sqlite3.Connection) -> int:
        """统计尚未进入日内整理的事件条数。"""
        row = conn.execute("SELECT COUNT(*) AS cnt FROM experience_events WHERE synthesized_at_ms IS NULL").fetchone()
        return int(row["cnt"]) if row is not None else 0

    def list_unsynthesized(self, conn: sqlite3.Connection, *, limit: int = 200) -> List[ExperienceEventRow]:
        """按发生时刻正序读取尚未整理的事件批。"""
        rows = conn.execute(
            """
            SELECT * FROM experience_events
            WHERE synthesized_at_ms IS NULL
            ORDER BY occurred_at_ms ASC, id ASC
            LIMIT ?
            """,
            (max(1, int(limit)),),
        ).fetchall()
        return [_row_to_event(row) for row in rows]

    def mark_synthesized(
        self,
        conn: sqlite3.Connection,
        event_ids: Sequence[int],
        *,
        synthesized_at_ms: Optional[int] = None,
    ) -> int:
        """批量标记事件已完成日内整理。"""
        if not event_ids:
            return 0
        stamp = int(self._clock_ms()) if synthesized_at_ms is None else int(synthesized_at_ms)
        placeholders = ",".join("?" for _ in event_ids)
        cursor = conn.execute(
            f"UPDATE experience_events SET synthesized_at_ms = ? WHERE id IN ({placeholders})",
            (stamp, *(int(eid) for eid in event_ids)),
        )
        return int(cursor.rowcount)

    def list_recent(
        self,
        conn: sqlite3.Connection,
        *,
        since_ms: Optional[int] = None,
        visibilities: Optional[Sequence[str]] = None,
        branch_id: Optional[str] = None,
        save_id: Optional[str] = None,
        limit: int = 50,
    ) -> List[ExperienceEventRow]:
        """按时间倒序查询近期事件，支持可见性、分支与存档过滤。"""
        clauses: List[str] = []
        params: List[Any] = []
        if since_ms is not None:
            clauses.append("occurred_at_ms >= ?")
            params.append(int(since_ms))
        if visibilities is not None:
            vis_list = list(visibilities)
            if not vis_list:
                return []
            placeholders = ",".join("?" for _ in vis_list)
            clauses.append(f"visibility IN ({placeholders})")
            params.extend(vis_list)
        if branch_id:
            clauses.append("branch_id = ?")
            params.append(branch_id)
        if save_id:
            clauses.append("save_id = ?")
            params.append(save_id)
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = conn.execute(
            f"SELECT * FROM experience_events {where_sql} ORDER BY occurred_at_ms DESC, id DESC LIMIT ?",
            (*params, max(1, int(limit))),
        ).fetchall()
        return [_row_to_event(row) for row in rows]

    def list_range(
        self,
        conn: sqlite3.Connection,
        *,
        start_ms: int,
        end_ms: int,
        visibilities: Optional[Sequence[str]] = None,
        limit: int = 500,
    ) -> List[ExperienceEventRow]:
        """按时间区间正序读取事件，供按时段整理或时间线展示。"""
        clauses = ["occurred_at_ms >= ?", "occurred_at_ms < ?"]
        params: List[Any] = [int(start_ms), int(end_ms)]
        if visibilities is not None:
            vis_list = list(visibilities)
            if not vis_list:
                return []
            placeholders = ",".join("?" for _ in vis_list)
            clauses.append(f"visibility IN ({placeholders})")
            params.extend(vis_list)
        rows = conn.execute(
            f"""
            SELECT * FROM experience_events
            WHERE {" AND ".join(clauses)}
            ORDER BY occurred_at_ms ASC, id ASC
            LIMIT ?
            """,
            (*params, max(1, int(limit))),
        ).fetchall()
        return [_row_to_event(row) for row in rows]

    def count_range(
        self,
        conn: sqlite3.Connection,
        *,
        start_ms: int,
        end_ms: int,
    ) -> int:
        """统计时间区间 ``[start_ms, end_ms)`` 内的原始事件总数，供前端展示被截断时的全量条数。"""
        row = conn.execute(
            "SELECT COUNT(*) AS cnt FROM experience_events WHERE occurred_at_ms >= ? AND occurred_at_ms < ?",
            (int(start_ms), int(end_ms)),
        ).fetchone()
        return int(row["cnt"]) if row is not None else 0

    def list_range_recent(
        self,
        conn: sqlite3.Connection,
        *,
        start_ms: int,
        end_ms: int,
        limit: int = 50,
    ) -> List[ExperienceEventRow]:
        """按时间倒序读取时间区间 ``[start_ms, end_ms)`` 内最新的事件批，方向与 ``list_recent`` 一致。"""
        rows = conn.execute(
            """
            SELECT * FROM experience_events
            WHERE occurred_at_ms >= ? AND occurred_at_ms < ?
            ORDER BY occurred_at_ms DESC, id DESC
            LIMIT ?
            """,
            (int(start_ms), int(end_ms), max(1, int(limit))),
        ).fetchall()
        return [_row_to_event(row) for row in rows]

    def search(
        self,
        conn: sqlite3.Connection,
        *,
        query: str,
        since_ms: int,
        visibilities: Sequence[str],
        limit: int = 10,
        until_ms: Optional[int] = None,
    ) -> List[ExperienceEventRow]:
        """混合 FTS5（unicode61 + trigram）与中文拆词 LIKE 检索事件，按实词命中数与新近度排序。"""
        vis_list = list(visibilities)
        if not vis_list:
            return []
        vis_placeholders = ",".join("?" for _ in vis_list)
        stripped = query.strip()
        if not stripped:
            if until_ms is not None:
                return self.list_range(
                    conn,
                    start_ms=max(0, int(since_ms)),
                    end_ms=int(until_ms),
                    visibilities=vis_list,
                    limit=limit,
                )
            return self.list_recent(
                conn,
                since_ms=since_ms if int(since_ms) > 0 else None,
                visibilities=vis_list,
                limit=limit,
            )

        # 使用统一中文拆词助手，避免整段问句被死锁为连续子串而漏检
        terms = extract_query_terms(stripped)
        found: Dict[int, ExperienceEventRow] = {}

        for table, expr in (
            ("experience_events_fts", build_fts_match(stripped)),
            ("experience_events_trigram", build_trigram_match(stripped)),
        ):
            for ev in _query_fts_table(
                conn,
                fts_table=table,
                match_expr=expr,
                since_ms=since_ms,
                until_ms=until_ms,
                vis_list=vis_list,
                limit=max(1, int(limit) * 2),
            ):
                found.setdefault(ev.id, ev)

        # 拆词 LIKE 兜底覆盖 2 字短中文实词（如“钻石”“袭击”）
        like_terms = [tok for tok in terms if len(tok) >= 2][:6] or [stripped]
        or_clauses = " OR ".join(
            "(summary LIKE ? OR verbatim LIKE ? OR reaction LIKE ? OR context_scope LIKE ?)" for _ in like_terms
        )
        time_clause = "occurred_at_ms >= ? AND" if int(since_ms) > 0 else ""
        until_clause = "occurred_at_ms < ? AND" if until_ms is not None else ""
        like_params: List[Any] = []
        if int(since_ms) > 0:
            like_params.append(int(since_ms))
        if until_ms is not None:
            like_params.append(int(until_ms))
        like_params.extend(vis_list)
        for tok in like_terms:
            pat = f"%{tok}%"
            like_params.extend((pat, pat, pat, pat))
        like_params.append(max(1, int(limit) * 2))
        like_rows = conn.execute(
            f"""
            SELECT * FROM experience_events
            WHERE {time_clause} {until_clause} visibility IN ({vis_placeholders})
              AND ({or_clauses})
            ORDER BY occurred_at_ms DESC, id DESC
            LIMIT ?
            """,
            tuple(like_params),
        ).fetchall()
        for row in like_rows:
            ev = _row_to_event(row)
            found.setdefault(ev.id, ev)

        scored = [
            (
                count_term_hits(f"{ev.summary} {ev.verbatim} {ev.reaction}", terms),
                ev.occurred_at_ms,
                ev,
            )
            for ev in found.values()
        ]
        scored.sort(key=lambda item: (item[0], item[1]), reverse=True)
        return [item[2] for item in scored[: max(1, int(limit))]]

    def scrub_actor_name(self, conn: sqlite3.Connection, *, platform: str, external_id: str, replacement: str) -> int:
        """执行遗忘时，将事件 ``actors_json`` 中命中该外部账号的显示名抹去。"""
        rows = conn.execute("SELECT id, actors_json FROM experience_events WHERE actors_json != '[]'").fetchall()
        updated = 0
        for row in rows:
            raw = json.loads(row["actors_json"] or "[]")
            changed = False
            for actor in raw:
                if (
                    isinstance(actor, dict)
                    and str(actor.get("platform", "")) == platform
                    and str(actor.get("external_id", "")) == external_id
                ):
                    actor["display_name"] = replacement
                    actor["external_id"] = "redacted"
                    changed = True
            if changed:
                conn.execute(
                    "UPDATE experience_events SET actors_json = ? WHERE id = ?",
                    (json.dumps(raw, ensure_ascii=False), int(row["id"])),
                )
                updated += 1
        return updated
