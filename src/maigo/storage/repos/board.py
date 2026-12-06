"""留言板仓储（``board_messages``、``board_targets``、``board_materials``）。"""

from __future__ import annotations

import sqlite3
from dataclasses import replace
from typing import Dict, List, Optional, Sequence

from maigo.core.models import BoardMaterialRow, BoardMessageRow, BoardTargetRow, NewBoardMaterial
from maigo.runtime import ClockMs, now_ms

# 留言和它对应的原始事件连表取：种类与文字都在事件那一行，留言这一行只有指向与提及信息
_MESSAGE_SELECT = """
SELECT m.id, m.source_event_id, m.source_branch, m.visibility, m.created_at_ms,
       e.kind, e.summary, e.reaction, e.verbatim
FROM board_messages m
JOIN experience_events e ON e.id = m.source_event_id
"""


def _row_to_message(row: sqlite3.Row) -> BoardMessageRow:
    return BoardMessageRow(
        id=int(row["id"]),
        source_event_id=int(row["source_event_id"]),
        source_branch=str(row["source_branch"]),
        visibility=str(row["visibility"]),
        created_at_ms=int(row["created_at_ms"]),
        kind=str(row["kind"]),
        summary=str(row["summary"]),
        reaction=str(row["reaction"]),
        verbatim=str(row["verbatim"]),
    )


def _row_to_target(row: sqlite3.Row) -> BoardTargetRow:
    raw = row["read_at_ms"]
    return BoardTargetRow(
        target_branch=str(row["target_branch"]),
        read_at_ms=int(raw) if raw is not None else None,
        checkout_id=str(row["checkout_id"]),
    )


def _row_to_material(row: sqlite3.Row) -> BoardMaterialRow:
    return BoardMaterialRow(
        id=int(row["id"]),
        message_id=int(row["message_id"]),
        kind=str(row["kind"]),
        url=str(row["url"]),
        title=str(row["title"]),
        mime_type=str(row["mime_type"]),
        size_bytes=int(row["size_bytes"]),
        file_id=str(row["file_id"]),
        created_at_ms=int(row["created_at_ms"]),
    )


class BoardRepo:
    """留言板的读写。

    触发条件：端贴留言、端在签出或拉取上下文时读到留言、看板读留言板时使用；
    执行顺序：写入在一个事务里完成（留言、提及记录、材料）；读取先取留言，再按编号补上提及记录与材料。
    """

    def __init__(self, *, clock_ms: ClockMs = now_ms) -> None:
        self._clock_ms = clock_ms

    def create_message(
        self,
        conn: sqlite3.Connection,
        *,
        source_event_id: int,
        source_branch: str,
        visibility: str,
        targets: Sequence[str],
        materials: Sequence[NewBoardMaterial],
        created_at_ms: int,
    ) -> BoardMessageRow:
        """写入一条留言和它的提及记录、材料；调用方负责在同一事务里先写好对应的原始事件。"""
        cur = conn.execute(
            "INSERT INTO board_messages (source_event_id, source_branch, visibility, created_at_ms) VALUES (?, ?, ?, ?)",
            (source_event_id, source_branch, visibility, created_at_ms),
        )
        assert cur.lastrowid is not None
        message_id = int(cur.lastrowid)
        conn.executemany(
            "INSERT INTO board_targets (message_id, target_branch, read_at_ms, checkout_id) VALUES (?, ?, NULL, '')",
            [(message_id, target) for target in targets],
        )
        conn.executemany(
            """
            INSERT INTO board_materials (message_id, kind, url, title, mime_type, size_bytes, file_id, created_at_ms)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (message_id, item.kind, item.url, item.title, item.mime_type, item.size_bytes, item.file_id, created_at_ms)
                for item in materials
            ],
        )
        found = self.get_message(conn, message_id)
        assert found is not None
        return found

    def get_message(self, conn: sqlite3.Connection, message_id: int) -> Optional[BoardMessageRow]:
        """按编号取一条留言，带它的提及记录与材料；没有返回空。"""
        row = conn.execute(_MESSAGE_SELECT + " WHERE m.id = ?", (message_id,)).fetchone()
        if row is None:
            return None
        return self._with_children(conn, _row_to_message(row))

    def find_by_event_key(
        self,
        conn: sqlite3.Connection,
        *,
        branch_id: str,
        idempotency_key: str,
    ) -> Optional[BoardMessageRow]:
        """按（端，去重编号）找已经贴过的留言，供重复提交时直接返回那一条而不是再写一遍。"""
        row = conn.execute(
            _MESSAGE_SELECT + " WHERE e.branch_id = ? AND e.idempotency_key = ? ORDER BY m.id DESC LIMIT 1",
            (branch_id, idempotency_key),
        ).fetchone()
        if row is None:
            return None
        return self._with_children(conn, _row_to_message(row))

    def list_unread_for_branch(
        self,
        conn: sqlite3.Connection,
        *,
        target_branch: str,
        visibilities: Sequence[str],
        limit: int,
    ) -> List[BoardMessageRow]:
        """提及某个端、那个端还没读的留言，旧的在前；只取这个端的目标场合看得见的。"""
        if not visibilities:
            return []
        placeholders = ", ".join("?" for _ in visibilities)
        rows = conn.execute(
            _MESSAGE_SELECT
            + f"""
            JOIN board_targets d ON d.message_id = m.id
            WHERE d.target_branch = ? AND d.read_at_ms IS NULL
              AND m.visibility IN ({placeholders})
            ORDER BY m.created_at_ms ASC, m.id ASC
            LIMIT ?
            """,
            (target_branch, *visibilities, limit),
        ).fetchall()
        messages = [_row_to_message(row) for row in rows]
        return self._attach(conn, messages, with_targets=False)

    def mark_read(
        self,
        conn: sqlite3.Connection,
        *,
        message_ids: Sequence[int],
        target_branch: str,
        read_at_ms: int,
        checkout_id: str = "",
    ) -> int:
        """把某个端还没读的几条留言记成已读；返回实际改动的行数。"""
        if not message_ids:
            return 0
        placeholders = ", ".join("?" for _ in message_ids)
        cur = conn.execute(
            f"""
            UPDATE board_targets SET read_at_ms = ?, checkout_id = ?
            WHERE target_branch = ? AND read_at_ms IS NULL AND message_id IN ({placeholders})
            """,
            (read_at_ms, checkout_id, target_branch, *message_ids),
        )
        rowcount = cur.rowcount
        return int(rowcount) if rowcount is not None and rowcount >= 0 else 0

    def list_messages(
        self,
        conn: sqlite3.Connection,
        *,
        source_branch: Optional[str],
        target_branch: Optional[str],
        unread_only: bool,
        before_id: Optional[int],
        limit: int,
        since_ms: Optional[int] = None,
        until_ms: Optional[int] = None,
    ) -> List[BoardMessageRow]:
        """按时间倒序取留言，新的在前；可按贴的端、被提及的端、留言时间段筛，可只看还有端没读的。"""
        rows = conn.execute(
            _MESSAGE_SELECT
            + """
            WHERE (:before_id IS NULL OR m.id < :before_id)
              AND (:since IS NULL OR m.created_at_ms >= :since)
              AND (:until IS NULL OR m.created_at_ms < :until)
              AND (:source IS NULL OR m.source_branch = :source COLLATE NOCASE)
              AND (
                :target IS NULL
                OR EXISTS (
                  SELECT 1 FROM board_targets d WHERE d.message_id = m.id AND d.target_branch = :target
                )
              )
              AND (
                :unread = 0
                OR EXISTS (SELECT 1 FROM board_targets d2 WHERE d2.message_id = m.id AND d2.read_at_ms IS NULL)
              )
            ORDER BY m.created_at_ms DESC, m.id DESC
            LIMIT :limit
            """,
            {
                "before_id": before_id,
                "source": source_branch,
                "target": target_branch,
                "unread": 1 if unread_only else 0,
                "since": since_ms,
                "until": until_ms,
                "limit": limit,
            },
        ).fetchall()
        messages = [_row_to_message(row) for row in rows]
        return self._attach(conn, messages, with_targets=True)

    def list_targets(
        self,
        conn: sqlite3.Connection,
        message_ids: Sequence[int],
    ) -> Dict[int, List[BoardTargetRow]]:
        """按留言编号批量取提及记录。"""
        if not message_ids:
            return {}
        placeholders = ", ".join("?" for _ in message_ids)
        rows = conn.execute(
            f"""
            SELECT message_id, target_branch, read_at_ms, checkout_id
            FROM board_targets WHERE message_id IN ({placeholders})
            ORDER BY message_id, target_branch
            """,
            tuple(message_ids),
        ).fetchall()
        grouped: Dict[int, List[BoardTargetRow]] = {}
        for row in rows:
            grouped.setdefault(int(row["message_id"]), []).append(_row_to_target(row))
        return grouped

    def list_materials(
        self,
        conn: sqlite3.Connection,
        message_ids: Sequence[int],
    ) -> Dict[int, List[BoardMaterialRow]]:
        """按留言编号批量取材料。"""
        if not message_ids:
            return {}
        placeholders = ", ".join("?" for _ in message_ids)
        rows = conn.execute(
            f"""
            SELECT id, message_id, kind, url, title, mime_type, size_bytes, file_id, created_at_ms
            FROM board_materials WHERE message_id IN ({placeholders})
            ORDER BY id
            """,
            tuple(message_ids),
        ).fetchall()
        grouped: Dict[int, List[BoardMaterialRow]] = {}
        for row in rows:
            grouped.setdefault(int(row["message_id"]), []).append(_row_to_material(row))
        return grouped

    def get_material(self, conn: sqlite3.Connection, material_id: int) -> Optional[BoardMaterialRow]:
        """按编号取一条材料；没有返回空。"""
        row = conn.execute(
            """
            SELECT id, message_id, kind, url, title, mime_type, size_bytes, file_id, created_at_ms
            FROM board_materials WHERE id = ?
            """,
            (material_id,),
        ).fetchone()
        return _row_to_material(row) if row is not None else None

    def _with_children(self, conn: sqlite3.Connection, message: BoardMessageRow) -> BoardMessageRow:
        """给一条留言补上提及记录与材料。"""
        return self._attach(conn, [message], with_targets=True)[0]

    def _attach(
        self,
        conn: sqlite3.Connection,
        messages: List[BoardMessageRow],
        *,
        with_targets: bool,
    ) -> List[BoardMessageRow]:
        """一次取齐这批留言的提及记录与材料再拼回去，免得逐条再查。"""
        if not messages:
            return []
        ids = [item.id for item in messages]
        materials = self.list_materials(conn, ids)
        targets = self.list_targets(conn, ids) if with_targets else {}
        return [
            replace(
                item,
                materials=list(materials.get(item.id, [])),
                targets=list(targets.get(item.id, [])),
            )
            for item in messages
        ]
