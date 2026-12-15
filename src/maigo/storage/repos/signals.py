"""场次双向实时信令仓储（``session_signals``）。"""

from __future__ import annotations

import sqlite3
from typing import List, Optional, Sequence, Tuple

from maigo.core.models import SessionSignalRow
from maigo.runtime import ClockMs, now_ms


def _row_to_signal(row: sqlite3.Row) -> SessionSignalRow:
    return SessionSignalRow(
        id=int(row["id"]),
        checkout_id=str(row["checkout_id"]),
        direction=str(row["direction"]),
        kind=str(row["kind"]),
        source_branch=str(row["source_branch"]),
        source_scope=str(row["source_scope"]),
        target_branch=str(row["target_branch"]),
        target_scope=str(row["target_scope"]),
        visibility=str(row["visibility"]),
        requester=str(row["requester"]),
        content=str(row["content"]),
        media_id=str(row["media_id"]) if "media_id" in row.keys() and row["media_id"] is not None else "",
        reply_back=bool(row["reply_back"]),
        status=str(row["status"]),
        reply_note=str(row["reply_note"]),
        idempotency_key=str(row["idempotency_key"]),
        notified_at_ms=int(row["notified_at_ms"]) if row["notified_at_ms"] is not None else None,
        created_at_ms=int(row["created_at_ms"]),
        updated_at_ms=int(row["updated_at_ms"]),
    )


class SessionSignalRepo:
    """管理进行中场次的双向实时事项、进度回执与主动群发信令。

    触发条件：常驻端调用实时行动请求接口、直播端心跳补拉或状态更新、下播签入转正未结案事项时使用；
    执行顺序：按幂等键去重写入 -> 按游标/状态增量读取 -> 状态推进与回执确认原子落盘。
    """

    def __init__(self, *, clock_ms: ClockMs = now_ms) -> None:
        self._clock_ms = clock_ms

    def create_signal(
        self,
        conn: sqlite3.Connection,
        *,
        checkout_id: str,
        direction: str,
        kind: str,
        source_branch: str,
        content: str,
        source_scope: str = "",
        target_branch: str = "",
        target_scope: str = "",
        visibility: str = "group",
        requester: str = "",
        media_id: str = "",
        reply_back: bool = True,
        idempotency_key: str = "",
    ) -> Tuple[SessionSignalRow, bool]:
        """创建一条场次实时信令；若同场次同幂等键已存在则直接返回既有记录。"""
        clean_idem = idempotency_key.strip()
        if clean_idem:
            existing = conn.execute(
                """
                SELECT * FROM session_signals
                WHERE checkout_id = ? AND idempotency_key = ?
                ORDER BY id DESC
                LIMIT 1
                """,
                (checkout_id, clean_idem),
            ).fetchone()
            if existing is not None:
                return _row_to_signal(existing), False

        now = int(self._clock_ms())
        cur = conn.execute(
            """
            INSERT INTO session_signals (
                checkout_id, direction, kind, source_branch, source_scope,
                target_branch, target_scope, visibility, requester, content, media_id,
                reply_back, status, reply_note, idempotency_key, notified_at_ms,
                created_at_ms, updated_at_ms
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', '', ?, NULL, ?, ?)
            """,
            (
                checkout_id,
                direction,
                kind,
                source_branch.strip().lower(),
                source_scope.strip(),
                target_branch.strip().lower(),
                target_scope.strip(),
                visibility,
                requester.strip(),
                content.strip(),
                media_id.strip(),
                1 if reply_back else 0,
                clean_idem,
                now,
                now,
            ),
        )
        assert cur.lastrowid is not None
        row = self.get_signal(conn, int(cur.lastrowid))
        assert row is not None
        return row, True

    def get_signal(self, conn: sqlite3.Connection, signal_id: int) -> Optional[SessionSignalRow]:
        """按主键读取单条实时信令。"""
        row = conn.execute("SELECT * FROM session_signals WHERE id = ?", (int(signal_id),)).fetchone()
        return _row_to_signal(row) if row is not None else None

    def list_signals(
        self,
        conn: sqlite3.Connection,
        *,
        checkout_id: str,
        direction: Optional[str] = None,
        after_id: int = 0,
        statuses: Optional[Sequence[str]] = None,
        visibilities: Optional[Sequence[str]] = None,
        limit: int = 50,
    ) -> List[SessionSignalRow]:
        """按场次、方向、游标与状态筛选增量实时信令（按 id 升序）。"""
        clauses = ["checkout_id = ?", "id > ?"]
        params: List[object] = [checkout_id, int(after_id)]
        if direction:
            clauses.append("direction = ?")
            params.append(direction)
        if statuses:
            ph = ",".join("?" for _ in statuses)
            clauses.append(f"status IN ({ph})")
            params.extend(statuses)
        if visibilities:
            ph = ",".join("?" for _ in visibilities)
            clauses.append(f"visibility IN ({ph})")
            params.extend(visibilities)
        params.append(max(1, min(int(limit), 200)))
        rows = conn.execute(
            f"""
            SELECT * FROM session_signals
            WHERE {' AND '.join(clauses)}
            ORDER BY id ASC
            LIMIT ?
            """,
            params,
        ).fetchall()
        return [_row_to_signal(r) for r in rows]

    def list_pending_outbound(
        self,
        conn: sqlite3.Connection,
        *,
        branch_id: str,
        limit: int = 20,
    ) -> List[SessionSignalRow]:
        """查询待指定常驻分支主动外发或回执确认的未通知信令。

        包含两类：
        1. 直播端主动向该分支（或未指定目标分支）发起且尚未通知的 ``from_live`` 发言；
        2. 该分支发出的 ``to_live`` 行动请求（``reply_back=1``）已完成/暂缓且尚未通知原群的回执。
        """
        branch = branch_id.strip().lower()
        rows = conn.execute(
            """
            SELECT * FROM session_signals
            WHERE notified_at_ms IS NULL
              AND (
                    (direction = 'from_live' AND status = 'pending' AND (target_branch = '' OR target_branch = ?))
                 OR (direction = 'to_live' AND source_branch = ? AND reply_back = 1 AND status IN ('done', 'deferred'))
              )
            ORDER BY id ASC
            LIMIT ?
            """,
            (branch, branch, max(1, min(int(limit), 50))),
        ).fetchall()
        return [_row_to_signal(r) for r in rows]

    def update_signal(
        self,
        conn: sqlite3.Connection,
        signal_id: int,
        *,
        status: Optional[str] = None,
        reply_note: Optional[str] = None,
        media_id: Optional[str] = None,
        mark_notified: bool = False,
    ) -> Optional[SessionSignalRow]:
        """推进信令状态、记录回执说明与附带凭证图或标记常驻端已完成外发通知。"""
        existing = self.get_signal(conn, signal_id)
        if existing is None:
            return None
        now = int(self._clock_ms())
        new_status = status if status is not None else existing.status
        new_note = reply_note.strip() if reply_note is not None else existing.reply_note
        new_media = media_id.strip() if media_id is not None else existing.media_id
        new_notified = now if mark_notified else existing.notified_at_ms
        conn.execute(
            """
            UPDATE session_signals
            SET status = ?, reply_note = ?, media_id = ?, notified_at_ms = ?, updated_at_ms = ?
            WHERE id = ?
            """,
            (new_status, new_note, new_media, new_notified, now, int(signal_id)),
        )
        return self.get_signal(conn, signal_id)

    def count_active_actions(self, conn: sqlite3.Connection, *, checkout_id: str) -> int:
        """统计指定活跃场次下尚未结案的 ``to_live`` 行动类事项数（用于温和防刷屏护栏）。"""
        row = conn.execute(
            """
            SELECT COUNT(*) FROM session_signals
            WHERE checkout_id = ? AND direction = 'to_live' AND kind = 'action'
              AND status IN ('pending', 'delivered', 'accepted')
            """,
            (checkout_id,),
        ).fetchone()
        return int(row[0]) if row is not None else 0

    def count_pending_ideas(self, conn: sqlite3.Connection, *, checkout_id: str) -> int:
        """统计指定活跃场次下尚未送达的 ``to_live`` 轻量想法数（避免群里短时间堆积刷屏）。"""
        row = conn.execute(
            """
            SELECT COUNT(*) FROM session_signals
            WHERE checkout_id = ? AND direction = 'to_live' AND kind = 'idea'
              AND status = 'pending'
            """,
            (checkout_id,),
        ).fetchone()
        return int(row[0]) if row is not None else 0

    def list_unfulfilled_actions(self, conn: sqlite3.Connection, *, checkout_id: str) -> List[SessionSignalRow]:
        """列出下播时仍未完成的 ``to_live`` 行动事项，供签入时自动转正为跨端待兑现约定。"""
        rows = conn.execute(
            """
            SELECT * FROM session_signals
            WHERE checkout_id = ? AND direction = 'to_live' AND kind = 'action'
              AND status IN ('pending', 'delivered', 'accepted', 'deferred')
            ORDER BY id ASC
            """,
            (checkout_id,),
        ).fetchall()
        return [_row_to_signal(r) for r in rows]
