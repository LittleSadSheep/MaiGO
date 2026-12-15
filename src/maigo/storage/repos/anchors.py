"""言行观点与跨端约定条目仓储（persona_anchors + persona_anchors_fts）。"""

from __future__ import annotations

import re
import sqlite3
from typing import Any, List, Optional, Sequence, Set

from maigo.core.models import PersonaAnchorRow
from maigo.runtime import ClockMs, now_ms

_ANCHOR_PUNCT_RE = re.compile(r"[\s·•\-—_:：,，。！？!?()（）【】\[\]「」《》\"'、/]+")
_ANCHOR_LEAD_RE = re.compile(r"^(?:答应|约定|承诺|打算|准备|要给|要帮|帮|给)+")


def _normalize_anchor_text(text: str) -> str:
    """规范化条目正文用于近义去重：移除标点空白与常见约定、承诺前导词。"""
    compact = _ANCHOR_PUNCT_RE.sub("", str(text or "").strip().lower())
    stripped = _ANCHOR_LEAD_RE.sub("", compact)
    return stripped or compact


def _anchor_bigrams(text: str) -> Set[str]:
    if len(text) < 2:
        return {text} if text else set()
    return {text[i : i + 2] for i in range(len(text) - 1)}


def _anchor_similarity(a: str, b: str) -> float:
    na = _normalize_anchor_text(a)
    nb = _normalize_anchor_text(b)
    if not na or not nb:
        return 0.0
    if na == nb:
        return 1.0
    shorter, longer = (na, nb) if len(na) <= len(nb) else (nb, na)
    if len(shorter) >= 6 and shorter in longer:
        return 0.85
    ba = _anchor_bigrams(na)
    bb = _anchor_bigrams(nb)
    if not ba or not bb:
        return 0.0
    return (2.0 * len(ba & bb)) / (len(ba) + len(bb))


def _row_to_anchor(row: sqlite3.Row) -> PersonaAnchorRow:
    keys = row.keys()
    return PersonaAnchorRow(
        id=int(row["id"]),
        anchor_type=str(row["anchor_type"]),
        content=str(row["content"]),
        verbatim=str(row["verbatim"]),
        source_event_id=int(row["source_event_id"]) if row["source_event_id"] is not None else None,
        branch_id=str(row["branch_id"]),
        visibility=str(row["visibility"]),
        save_id=str(row["save_id"]) if row["save_id"] is not None else None,
        target_person_id=int(row["target_person_id"]) if row["target_person_id"] is not None else None,
        status=str(row["status"]),
        note=str(row["note"]),
        created_at_ms=int(row["created_at_ms"]),
        updated_at_ms=int(row["updated_at_ms"]),
        superseded_by_id=(
            int(row["superseded_by_id"]) if "superseded_by_id" in keys and row["superseded_by_id"] is not None else None
        ),
    )


class PersonaAnchorRepo:
    """管理麦麦的跨端观点与约定条目。"""

    def __init__(self, *, clock_ms: ClockMs = now_ms) -> None:
        self._clock_ms = clock_ms

    def create(
        self,
        conn: sqlite3.Connection,
        *,
        anchor_type: str,
        content: str,
        verbatim: str,
        source_event_id: Optional[int],
        branch_id: str,
        visibility: str = "public",
        save_id: Optional[str] = None,
        target_person_id: Optional[int] = None,
        status: Optional[str] = None,
        note: str = "",
    ) -> PersonaAnchorRow:
        """创建一条新的观点或约定条目。"""
        now = int(self._clock_ms())
        resolved_status = status or ("open" if anchor_type == "promise" else "active")
        cursor = conn.execute(
            """
            INSERT INTO persona_anchors (
                anchor_type, content, verbatim, source_event_id, branch_id,
                visibility, save_id, target_person_id, status, note,
                created_at_ms, updated_at_ms
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                anchor_type,
                content,
                verbatim,
                source_event_id,
                branch_id,
                visibility,
                save_id,
                target_person_id,
                resolved_status,
                note,
                now,
                now,
            ),
        )
        assert cursor.lastrowid is not None
        created = self.get_by_id(conn, int(cursor.lastrowid))
        assert created is not None
        return created

    def get_by_id(self, conn: sqlite3.Connection, anchor_id: int) -> Optional[PersonaAnchorRow]:
        """按主键获取条目。"""
        row = conn.execute("SELECT * FROM persona_anchors WHERE id = ?", (int(anchor_id),)).fetchone()
        return _row_to_anchor(row) if row is not None else None

    def find_by_content(
        self,
        conn: sqlite3.Connection,
        *,
        anchor_type: str,
        content: str,
        statuses: Optional[Sequence[str]] = None,
    ) -> Optional[PersonaAnchorRow]:
        """按类型与内容查找同类条目，默认查活跃/待兑现项，也可显式指定状态集合用于防重。"""
        target_statuses = tuple(statuses) if statuses else ("active", "open")
        placeholders = ",".join("?" for _ in target_statuses)
        row = conn.execute(
            f"""
            SELECT * FROM persona_anchors
            WHERE anchor_type = ? AND content = ? AND status IN ({placeholders})
            ORDER BY id DESC
            LIMIT 1
            """,
            (anchor_type, content, *target_statuses),
        ).fetchone()
        return _row_to_anchor(row) if row is not None else None

    def find_similar(
        self,
        conn: sqlite3.Connection,
        *,
        anchor_type: str,
        content: str,
        statuses: Optional[Sequence[str]] = None,
        min_score: float = 0.65,
    ) -> Optional[PersonaAnchorRow]:
        """在指定状态的同类条目中查找高度相似项，防止同一约定因措辞微调重复堆积。"""
        exact = self.find_by_content(conn, anchor_type=anchor_type, content=content, statuses=statuses)
        if exact is not None:
            return exact
        target_statuses = tuple(statuses) if statuses else ("active", "open")
        placeholders = ",".join("?" for _ in target_statuses)
        rows = conn.execute(
            f"""
            SELECT * FROM persona_anchors
            WHERE anchor_type = ? AND status IN ({placeholders})
            ORDER BY updated_at_ms DESC, id DESC
            LIMIT 50
            """,
            (anchor_type, *target_statuses),
        ).fetchall()
        best_row: Optional[sqlite3.Row] = None
        best_score = 0.0
        for row in rows:
            score = _anchor_similarity(content, str(row["content"]))
            if score >= min_score and score > best_score:
                best_score = score
                best_row = row
        return _row_to_anchor(best_row) if best_row is not None else None

    def find_by_source_event(
        self,
        conn: sqlite3.Connection,
        *,
        source_event_id: int,
        anchor_type: str,
    ) -> Optional[PersonaAnchorRow]:
        """按源事件与类型查找已有观点或约定，防止同槽重跑整理重复写入同类记录。"""
        row = conn.execute(
            """
            SELECT * FROM persona_anchors
            WHERE source_event_id = ? AND anchor_type = ?
            ORDER BY id DESC
            LIMIT 1
            """,
            (int(source_event_id), anchor_type),
        ).fetchone()
        return _row_to_anchor(row) if row is not None else None

    def list_anchors(
        self,
        conn: sqlite3.Connection,
        *,
        anchor_type: Optional[str] = None,
        statuses: Optional[Sequence[str]] = None,
        visibilities: Optional[Sequence[str]] = None,
        save_id: Optional[str] = None,
        limit: int = 50,
    ) -> List[PersonaAnchorRow]:
        """按条件过滤列出条目（默认按更新时刻倒序）。"""
        clauses: List[str] = []
        params: List[Any] = []
        if anchor_type:
            clauses.append("anchor_type = ?")
            params.append(anchor_type)
        if statuses is not None:
            status_list = list(statuses)
            if not status_list:
                return []
            placeholders = ",".join("?" for _ in status_list)
            clauses.append(f"status IN ({placeholders})")
            params.extend(status_list)
        if visibilities is not None:
            vis_list = list(visibilities)
            if not vis_list:
                return []
            placeholders = ",".join("?" for _ in vis_list)
            clauses.append(f"visibility IN ({placeholders})")
            params.extend(vis_list)
        if save_id is not None:
            clauses.append("(save_id IS NULL OR save_id = ?)")
            params.append(save_id)
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = conn.execute(
            f"SELECT * FROM persona_anchors {where_sql} ORDER BY updated_at_ms DESC, id DESC LIMIT ?",
            (*params, max(1, int(limit))),
        ).fetchall()
        return [_row_to_anchor(row) for row in rows]

    def update(
        self,
        conn: sqlite3.Connection,
        anchor_id: int,
        *,
        content: Optional[str] = None,
        status: Optional[str] = None,
        note: Optional[str] = None,
        superseded_by_id: Optional[int] = None,
        target_person_id: Optional[int] = None,
    ) -> Optional[PersonaAnchorRow]:
        """部分更新条目内容、状态（如兑现 closed / 误记 void / 演化 superseded / 陈年 stale）、备注或关联对象。"""
        existing = self.get_by_id(conn, anchor_id)
        if existing is None:
            return None
        new_content = existing.content if content is None else content
        new_status = existing.status if status is None else status
        new_note = existing.note if note is None else note
        new_superseded_by = existing.superseded_by_id if superseded_by_id is None else superseded_by_id
        new_target_person_id = existing.target_person_id if target_person_id is None else int(target_person_id)
        now = int(self._clock_ms())
        conn.execute(
            """
            UPDATE persona_anchors
            SET content = ?, status = ?, note = ?, superseded_by_id = ?, target_person_id = ?, updated_at_ms = ?
            WHERE id = ?
            """,
            (new_content, new_status, new_note, new_superseded_by, new_target_person_id, now, int(anchor_id)),
        )
        return self.get_by_id(conn, anchor_id)

    def supersede(self, conn: sqlite3.Connection, old_id: int, new_id: int) -> Optional[PersonaAnchorRow]:
        """将旧观点或旧约定标记为已被新记录替代，保留观点演化链。"""
        if int(old_id) == int(new_id):
            return None
        return self.update(conn, old_id, status="superseded", superseded_by_id=int(new_id))

    def mark_stale_promises(self, conn: sqlite3.Connection, *, before_ms: int) -> int:
        """将超过阈值天数的未兑现约定自动降权为 stale，保留检索而不挤占稳定背景。"""
        now = int(self._clock_ms())
        cursor = conn.execute(
            """
            UPDATE persona_anchors
            SET status = 'stale', updated_at_ms = ?
            WHERE anchor_type = 'promise' AND status = 'open' AND created_at_ms < ?
            """,
            (now, int(before_ms)),
        )
        return int(cursor.rowcount)

    def delete(self, conn: sqlite3.Connection, anchor_id: int) -> bool:
        """物理删除指定条目。"""
        cursor = conn.execute("DELETE FROM persona_anchors WHERE id = ?", (int(anchor_id),))
        return int(cursor.rowcount) > 0

    def search(
        self,
        conn: sqlite3.Connection,
        *,
        query: str,
        visibilities: Sequence[str],
        limit: int = 10,
    ) -> List[PersonaAnchorRow]:
        """检索条目全文与子串，按可见性裁剪。"""
        vis_list = list(visibilities)
        if not vis_list:
            return []
        vis_placeholders = ",".join("?" for _ in vis_list)
        stripped = query.strip()
        if not stripped:
            return self.list_anchors(conn, visibilities=vis_list, limit=limit)
        pattern = f"%{stripped}%"
        rows = conn.execute(
            f"""
            SELECT * FROM persona_anchors
            WHERE visibility IN ({vis_placeholders})
              AND (content LIKE ? OR verbatim LIKE ? OR note LIKE ?)
            ORDER BY updated_at_ms DESC, id DESC
            LIMIT ?
            """,
            (*vis_list, pattern, pattern, pattern, max(1, int(limit))),
        ).fetchall()
        return [_row_to_anchor(row) for row in rows]
