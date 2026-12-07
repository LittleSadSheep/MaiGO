"""兴趣热度与偏好培养仓储（interest_profiles）。

职责边界：
记录麦麦在多端见闻接触与自身聊天互动中逐渐浮现的兴趣方向与热度，
支持高阈值升格为稳定偏好，以及运营一键置顶固定（pinned）或屏蔽（muted）。
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any, List, Optional, Sequence

from maigo.core.models import InterestProfileRow
from maigo.runtime import ClockMs, now_ms

VALID_INTEREST_STATUSES: tuple[str, ...] = ("emerging", "active", "promoted", "pinned", "muted")
VALID_INTEREST_CATEGORIES: tuple[str, ...] = ("music", "game", "anime", "tech", "vtuber", "life", "general")


def normalize_interest_tag(raw: str) -> str:
    """将原始标签规整为可唯一去重的标准键（去空白、小写、截断）。"""
    cleaned = " ".join(str(raw or "").strip().split())
    return cleaned.lower()[:64]


def _row_to_interest(row: sqlite3.Row) -> InterestProfileRow:
    raw_ev = json.loads(row["evidence_event_ids_json"] or "[]")
    ev_ids = [int(x) for x in raw_ev if isinstance(x, int) or (isinstance(x, str) and x.isdigit())]
    return InterestProfileRow(
        id=int(row["id"]),
        tag=str(row["tag"]),
        display_name=str(row["display_name"]),
        category=str(row["category"]),
        heat_score=float(row["heat_score"]),
        exposure_count=int(row["exposure_count"]),
        positive_chat_count=int(row["positive_chat_count"]),
        negative_count=int(row["negative_count"]),
        status=str(row["status"]),
        last_seen_ms=int(row["last_seen_ms"]),
        last_chatted_ms=int(row["last_chatted_ms"]) if row["last_chatted_ms"] is not None else None,
        evidence_event_ids=ev_ids,
        notes=str(row["notes"]),
        created_at_ms=int(row["created_at_ms"]),
        updated_at_ms=int(row["updated_at_ms"]),
    )


class InterestProfileRepo:
    """管理麦麦的兴趣热度与偏好培养记录。"""

    def __init__(self, *, clock_ms: ClockMs = now_ms) -> None:
        self._clock_ms = clock_ms

    def get_by_id(self, conn: sqlite3.Connection, interest_id: int) -> Optional[InterestProfileRow]:
        """按主键查询单条兴趣画像。"""
        row = conn.execute("SELECT * FROM interest_profiles WHERE id = ?", (int(interest_id),)).fetchone()
        return _row_to_interest(row) if row is not None else None

    def get_by_tag(self, conn: sqlite3.Connection, tag: str) -> Optional[InterestProfileRow]:
        """按规整标签键查询兴趣画像。"""
        norm = normalize_interest_tag(tag)
        if not norm:
            return None
        row = conn.execute("SELECT * FROM interest_profiles WHERE tag = ?", (norm,)).fetchone()
        return _row_to_interest(row) if row is not None else None

    def list_all(
        self,
        conn: sqlite3.Connection,
        *,
        statuses: Optional[Sequence[str]] = None,
        limit: int = 200,
    ) -> List[InterestProfileRow]:
        """列出兴趣方向（按置顶 > 已升格 > 活跃 > 萌芽 > 已屏蔽与热度倒序排列）。"""
        clauses: List[str] = []
        params: List[Any] = []
        if statuses:
            valid = [s for s in statuses if s in VALID_INTEREST_STATUSES]
            if not valid:
                return []
            placeholders = ",".join("?" for _ in valid)
            clauses.append(f"status IN ({placeholders})")
            params.extend(valid)
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = conn.execute(
            f"""
            SELECT * FROM interest_profiles
            {where_sql}
            ORDER BY
                CASE status
                    WHEN 'pinned' THEN 0
                    WHEN 'promoted' THEN 1
                    WHEN 'active' THEN 2
                    WHEN 'emerging' THEN 3
                    WHEN 'muted' THEN 4
                    ELSE 5
                END ASC,
                heat_score DESC,
                updated_at_ms DESC,
                id DESC
            LIMIT ?
            """,
            (*params, max(1, int(limit))),
        ).fetchall()
        return [_row_to_interest(row) for row in rows]

    def list_stable_for_brief(self, conn: sqlite3.Connection, *, limit: int = 10) -> List[InterestProfileRow]:
        """查询适合写入稳定背景的长期稳定兴趣（仅限运营置顶 pinned 与高阈值升格 promoted）。"""
        # 按状态优先级与主键确定性排序，避免随浮点热度微调引起稳定背景字节抖动
        rows = conn.execute(
            """
            SELECT * FROM interest_profiles
            WHERE status IN ('pinned', 'promoted')
            ORDER BY
                CASE status WHEN 'pinned' THEN 0 ELSE 1 END ASC,
                id ASC
            LIMIT ?
            """,
            (max(1, int(limit)),),
        ).fetchall()
        return [_row_to_interest(row) for row in rows]

    def create_or_update(
        self,
        conn: sqlite3.Connection,
        *,
        tag: str,
        display_name: str = "",
        category: str = "general",
        heat_score: Optional[float] = None,
        exposure_count: Optional[int] = None,
        positive_chat_count: Optional[int] = None,
        negative_count: Optional[int] = None,
        status: Optional[str] = None,
        last_seen_ms: Optional[int] = None,
        last_chatted_ms: Optional[int] = None,
        evidence_event_ids: Optional[Sequence[int]] = None,
        notes: Optional[str] = None,
    ) -> InterestProfileRow:
        """幂等创建或覆盖更新一条兴趣画像（供演化引擎与运营手动录入共用）。"""
        norm_tag = normalize_interest_tag(tag or display_name)
        if not norm_tag:
            raise ValueError("兴趣标签不能为空")
        clean_name = " ".join(str(display_name or tag).strip().split())[:64] or norm_tag
        clean_cat = category if category in VALID_INTEREST_CATEGORIES else "general"
        now = int(self._clock_ms())
        existing = self.get_by_tag(conn, norm_tag)

        if existing is None:
            eff_status = status if status in VALID_INTEREST_STATUSES else "emerging"
            eff_heat = round(max(0.0, min(10.0, float(heat_score if heat_score is not None else 0.0))), 3)
            eff_ev = list(dict.fromkeys(int(x) for x in (evidence_event_ids or ())))[-20:]
            cursor = conn.execute(
                """
                INSERT INTO interest_profiles (
                    tag, display_name, category, heat_score,
                    exposure_count, positive_chat_count, negative_count,
                    status, last_seen_ms, last_chatted_ms,
                    evidence_event_ids_json, notes, created_at_ms, updated_at_ms
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    norm_tag,
                    clean_name,
                    clean_cat,
                    eff_heat,
                    max(0, int(exposure_count or 0)),
                    max(0, int(positive_chat_count or 0)),
                    max(0, int(negative_count or 0)),
                    eff_status,
                    int(last_seen_ms if last_seen_ms is not None else now),
                    int(last_chatted_ms) if last_chatted_ms is not None else None,
                    json.dumps(eff_ev, ensure_ascii=False),
                    str(notes or "").strip()[:300],
                    now,
                    now,
                ),
            )
            assert cursor.lastrowid is not None
            row = self.get_by_id(conn, int(cursor.lastrowid))
            assert row is not None
            return row

        eff_status = status if (status is not None and status in VALID_INTEREST_STATUSES) else existing.status
        eff_heat = round(
            max(0.0, min(10.0, float(heat_score if heat_score is not None else existing.heat_score))),
            3,
        )
        eff_ev = (
            list(dict.fromkeys(int(x) for x in evidence_event_ids))[-20:]
            if evidence_event_ids is not None
            else existing.evidence_event_ids
        )
        conn.execute(
            """
            UPDATE interest_profiles
            SET display_name = ?, category = ?, heat_score = ?,
                exposure_count = ?, positive_chat_count = ?, negative_count = ?,
                status = ?, last_seen_ms = ?, last_chatted_ms = ?,
                evidence_event_ids_json = ?, notes = ?, updated_at_ms = ?
            WHERE id = ?
            """,
            (
                clean_name if display_name.strip() else existing.display_name,
                clean_cat if category in VALID_INTEREST_CATEGORIES else existing.category,
                eff_heat,
                max(0, int(exposure_count)) if exposure_count is not None else existing.exposure_count,
                max(0, int(positive_chat_count)) if positive_chat_count is not None else existing.positive_chat_count,
                max(0, int(negative_count)) if negative_count is not None else existing.negative_count,
                eff_status,
                int(last_seen_ms) if last_seen_ms is not None else existing.last_seen_ms,
                int(last_chatted_ms) if last_chatted_ms is not None else existing.last_chatted_ms,
                json.dumps(eff_ev, ensure_ascii=False),
                str(notes).strip()[:300] if notes is not None else existing.notes,
                now,
                existing.id,
            ),
        )
        updated = self.get_by_id(conn, existing.id)
        assert updated is not None
        return updated

    def update(
        self,
        conn: sqlite3.Connection,
        interest_id: int,
        *,
        display_name: Optional[str] = None,
        category: Optional[str] = None,
        status: Optional[str] = None,
        heat_score: Optional[float] = None,
        notes: Optional[str] = None,
    ) -> Optional[InterestProfileRow]:
        """按主键局部更新兴趣方向（用于看板置顶、屏蔽、修改备注与分类）。"""
        existing = self.get_by_id(conn, interest_id)
        if existing is None:
            return None
        eff_name = (
            " ".join(display_name.strip().split())[:64]
            if display_name is not None and display_name.strip()
            else existing.display_name
        )
        eff_cat = category if (category is not None and category in VALID_INTEREST_CATEGORIES) else existing.category
        eff_status = status if (status is not None and status in VALID_INTEREST_STATUSES) else existing.status
        eff_heat = (
            round(max(0.0, min(10.0, float(heat_score))), 3)
            if heat_score is not None
            else existing.heat_score
        )
        eff_notes = notes.strip()[:300] if notes is not None else existing.notes
        now = int(self._clock_ms())
        conn.execute(
            """
            UPDATE interest_profiles
            SET display_name = ?, category = ?, status = ?, heat_score = ?, notes = ?, updated_at_ms = ?
            WHERE id = ?
            """,
            (eff_name, eff_cat, eff_status, eff_heat, eff_notes, now, int(interest_id)),
        )
        return self.get_by_id(conn, int(interest_id))

    def delete(self, conn: sqlite3.Connection, interest_id: int) -> bool:
        """删除指定兴趣方向记录。"""
        cursor = conn.execute("DELETE FROM interest_profiles WHERE id = ?", (int(interest_id),))
        return int(cursor.rowcount) > 0
