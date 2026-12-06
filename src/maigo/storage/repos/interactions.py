"""往来记录仓储（``interaction_log``，只追加表）。"""

from __future__ import annotations

import sqlite3
from typing import Dict, List, Optional, Sequence

from maigo.core.models import BranchInteractionStats, InteractionEntry, InteractionSummary
from maigo.runtime import ClockMs, now_ms


def _row_to_entry(row: sqlite3.Row) -> InteractionEntry:
    return InteractionEntry(
        id=int(row["id"]),
        occurred_ms=int(row["occurred_ms"]),
        branch_id=str(row["branch_id"]),
        kind=str(row["kind"]),
        shape=str(row["shape"]),
        scope=str(row["scope"]),
        summary=str(row["summary"]),
        status=str(row["status"]),
        status_code=int(row["status_code"]) if row["status_code"] is not None else None,
        duration_ms=int(row["duration_ms"]),
        detail=str(row["detail"]),
    )


class InteractionRepo:
    """往来记录的批量追加与按时间倒序查询、多维计数。

    触发条件：记录器批量落库与看板查询接口调用时使用；
    全表只追加不更新不删除，不设保留期。
    """

    def __init__(self, *, clock_ms: ClockMs = now_ms) -> None:
        self._clock_ms = clock_ms

    def insert_batch(self, conn: sqlite3.Connection, entries: Sequence[InteractionEntry]) -> int:
        """批量追加往来记录，返回写入条数；由调用方事务统一提交。"""
        rows = [
            (
                int(entry.occurred_ms),
                entry.branch_id,
                entry.kind,
                entry.shape,
                entry.scope,
                entry.summary,
                entry.status,
                entry.status_code,
                int(entry.duration_ms),
                entry.detail,
            )
            for entry in entries
        ]
        conn.executemany(
            """
            INSERT INTO interaction_log (
                occurred_ms, branch_id, kind, shape, scope, summary,
                status, status_code, duration_ms, detail
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            rows,
        )
        return len(rows)

    @staticmethod
    def _filter_sql(
        *,
        since_ms: int,
        until_ms: int,
        branch_id: Optional[str],
        kinds: Optional[Sequence[str]],
        statuses: Optional[Sequence[str]],
        before_id: Optional[int],
    ) -> tuple[str, list[object]]:
        """拼出与列表查询完全一致的过滤条件，供计数与列表共用避免口径漂移。"""
        conditions = ["occurred_ms >= ?", "occurred_ms <= ?"]
        params: list[object] = [int(since_ms), int(until_ms)]
        if branch_id:
            conditions.append("branch_id = ?")
            params.append(branch_id)
        if kinds:
            conditions.append(f"kind IN ({', '.join('?' for _ in kinds)})")
            params.extend(kinds)
        if statuses:
            conditions.append(f"status IN ({', '.join('?' for _ in statuses)})")
            params.extend(statuses)
        if before_id is not None:
            conditions.append("id < ?")
            params.append(int(before_id))
        return " AND ".join(conditions), params

    def list_entries(
        self,
        conn: sqlite3.Connection,
        *,
        since_ms: int,
        until_ms: int,
        branch_id: Optional[str] = None,
        kinds: Optional[Sequence[str]] = None,
        statuses: Optional[Sequence[str]] = None,
        limit: int = 300,
        before_id: Optional[int] = None,
    ) -> List[InteractionEntry]:
        """按时间从新到旧分页取往来记录，只取编号小于 before_id 的（供再往前加载）。"""
        where, params = self._filter_sql(
            since_ms=since_ms,
            until_ms=until_ms,
            branch_id=branch_id,
            kinds=kinds,
            statuses=statuses,
            before_id=before_id,
        )
        rows = conn.execute(
            f"SELECT * FROM interaction_log WHERE {where} ORDER BY id DESC LIMIT ?",
            (*params, max(1, int(limit))),
        ).fetchall()
        return [_row_to_entry(row) for row in rows]

    def count_entries(
        self,
        conn: sqlite3.Connection,
        *,
        since_ms: int,
        until_ms: int,
        branch_id: Optional[str] = None,
        kinds: Optional[Sequence[str]] = None,
        statuses: Optional[Sequence[str]] = None,
        before_id: Optional[int] = None,
    ) -> int:
        """按与列表完全一致的过滤条件返回符合条件的总条数（供翻页判断还有没有更多）。"""
        where, params = self._filter_sql(
            since_ms=since_ms,
            until_ms=until_ms,
            branch_id=branch_id,
            kinds=kinds,
            statuses=statuses,
            before_id=before_id,
        )
        row = conn.execute(f"SELECT COUNT(*) FROM interaction_log WHERE {where}", params).fetchone()
        return int(row[0]) if row is not None else 0

    def summarize(self, conn: sqlite3.Connection, *, since_ms: int, until_ms: int) -> InteractionSummary:
        """汇总一段时间里的往来计数：总数、按种类、按结果、按端与 MaiGO 自身整理动作。"""
        window = "occurred_ms >= ? AND occurred_ms <= ?"
        window_params: list[object] = [int(since_ms), int(until_ms)]

        total_row = conn.execute(f"SELECT COUNT(*) FROM interaction_log WHERE {window}", window_params).fetchone()
        total = int(total_row[0]) if total_row is not None else 0

        by_kind: Dict[str, int] = {
            str(r[0]): int(r[1])
            for r in conn.execute(
                f"SELECT kind, COUNT(*) FROM interaction_log WHERE {window} GROUP BY kind", window_params
            ).fetchall()
        }
        by_status: Dict[str, int] = {
            str(r[0]): int(r[1])
            for r in conn.execute(
                f"SELECT status, COUNT(*) FROM interaction_log WHERE {window} GROUP BY status", window_params
            ).fetchall()
        }

        # 按端聚合：空 branch_id 不是某个端（整理引擎自身或未识别调用方），不进各端概况
        branch_rows = conn.execute(
            f"""
            SELECT branch_id, COUNT(*) AS total,
                   SUM(CASE WHEN status != 'ok' THEN 1 ELSE 0 END) AS problems,
                   MAX(occurred_ms) AS last_ms
            FROM interaction_log
            WHERE {window} AND branch_id != ''
            GROUP BY branch_id
            ORDER BY total DESC
            """,
            window_params,
        ).fetchall()
        branches: List[BranchInteractionStats] = []
        for r in branch_rows:
            kind_rows = conn.execute(
                f"SELECT kind, COUNT(*) FROM interaction_log WHERE {window} AND branch_id = ? GROUP BY kind",
                (*window_params, str(r["branch_id"])),
            ).fetchall()
            branches.append(
                BranchInteractionStats(
                    branch_id=str(r["branch_id"]),
                    total=int(r["total"]),
                    problems=int(r["problems"] or 0),
                    last_occurred_ms=int(r["last_ms"]),
                    by_kind={str(k): int(c) for k, c in kind_rows},
                )
            )

        # MaiGO 自己的动作：整理引擎自己发起的整理轮次（branch_id 为空且种类为整理一轮）
        maigo_row = conn.execute(
            f"""
            SELECT COUNT(*), MAX(occurred_ms) FROM interaction_log
            WHERE {window} AND branch_id = '' AND kind = 'synthesis'
            """,
            window_params,
        ).fetchone()
        maigo_count = int(maigo_row[0]) if maigo_row is not None else 0
        maigo_last: Optional[int] = int(maigo_row[1]) if maigo_row is not None and maigo_row[1] is not None else None

        return InteractionSummary(
            total=total,
            by_kind=by_kind,
            by_status=by_status,
            branches=branches,
            maigo_count=maigo_count,
            maigo_last_occurred_ms=maigo_last,
        )
