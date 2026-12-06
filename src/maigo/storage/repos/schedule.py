"""日程安排与定期重复单次例外的 SQLite 仓储。"""

from __future__ import annotations

import json
import sqlite3
from typing import List, Optional, Sequence

from maigo.core.models import ScheduleExceptionRow, ScheduleItemRow
from maigo.runtime import ClockMs, now_ms
from maigo.storage.repos._text import extract_query_terms


def _parse_weekdays(raw: str) -> List[int]:
    """解析 JSON 格式的 ISO 星期列表（1=周一 .. 7=周日），过滤非法值并去重排序。"""
    try:
        parsed = json.loads(raw or "[]")
    except ValueError:
        return []
    if not isinstance(parsed, list):
        return []
    cleaned = sorted({int(x) for x in parsed if isinstance(x, int) and 1 <= x <= 7})
    return cleaned


def _row_to_item(row: sqlite3.Row) -> ScheduleItemRow:
    return ScheduleItemRow(
        id=int(row["id"]),
        title=str(row["title"]),
        notes=str(row["notes"] or ""),
        category=str(row["category"]),
        certainty=str(row["certainty"]),
        status=str(row["status"]),
        visibility=str(row["visibility"]),
        start_date=str(row["start_date"]),
        time_mode=str(row["time_mode"]),
        slot_key=str(row["slot_key"] or ""),
        start_time=str(row["start_time"] or ""),
        end_time=str(row["end_time"] or ""),
        recurrence=str(row["recurrence"]),
        weekdays=_parse_weekdays(str(row["weekdays_json"] or "[]")),
        month_day=int(row["month_day"]) if row["month_day"] is not None else None,
        until_date=str(row["until_date"]) if row["until_date"] is not None else None,
        pin_preview=bool(row["pin_preview"]),
        created_at_ms=int(row["created_at_ms"]),
        updated_at_ms=int(row["updated_at_ms"]),
    )


def _row_to_exception(row: sqlite3.Row) -> ScheduleExceptionRow:
    return ScheduleExceptionRow(
        id=int(row["id"]),
        item_id=int(row["item_id"]),
        occurrence_date=str(row["occurrence_date"]),
        action=str(row["action"]),
        override_date=str(row["override_date"]) if row["override_date"] is not None else None,
        override_title=str(row["override_title"]) if row["override_title"] is not None else None,
        override_notes=str(row["override_notes"]) if row["override_notes"] is not None else None,
        override_time_mode=str(row["override_time_mode"]) if row["override_time_mode"] is not None else None,
        override_slot_key=str(row["override_slot_key"]) if row["override_slot_key"] is not None else None,
        override_start_time=str(row["override_start_time"]) if row["override_start_time"] is not None else None,
        override_end_time=str(row["override_end_time"]) if row["override_end_time"] is not None else None,
        override_certainty=str(row["override_certainty"]) if row["override_certainty"] is not None else None,
        created_at_ms=int(row["created_at_ms"]),
        updated_at_ms=int(row["updated_at_ms"]),
    )


class ScheduleRepo:
    """管理日程安排条目及定期规则单次例外的读写。"""

    def __init__(self, *, clock_ms: ClockMs = now_ms) -> None:
        self._clock_ms = clock_ms

    def create(
        self,
        conn: sqlite3.Connection,
        *,
        title: str,
        notes: str = "",
        category: str = "task",
        certainty: str = "confirmed",
        status: str = "planned",
        visibility: str = "public",
        start_date: str,
        time_mode: str = "slot",
        slot_key: str = "evening",
        start_time: str = "",
        end_time: str = "",
        recurrence: str = "none",
        weekdays: Sequence[int] = (),
        month_day: Optional[int] = None,
        until_date: Optional[str] = None,
        pin_preview: bool = False,
    ) -> ScheduleItemRow:
        """创建一条一次性或定期日程规划并返回落库记录。"""
        now = int(self._clock_ms())
        clean_days = sorted({int(d) for d in weekdays if 1 <= int(d) <= 7})
        cur = conn.execute(
            """
            INSERT INTO schedule_items (
                title, notes, category, certainty, status, visibility,
                start_date, time_mode, slot_key, start_time, end_time,
                recurrence, weekdays_json, month_day, until_date, pin_preview,
                created_at_ms, updated_at_ms
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                title.strip(),
                notes.strip(),
                category,
                certainty,
                status,
                visibility,
                start_date,
                time_mode,
                slot_key if time_mode == "slot" else "",
                start_time if time_mode == "exact" else "",
                end_time if time_mode == "exact" else "",
                recurrence,
                json.dumps(clean_days),
                month_day if recurrence == "monthly" else None,
                until_date if recurrence != "none" else None,
                1 if pin_preview else 0,
                now,
                now,
            ),
        )
        conn.commit()
        item = self.get_by_id(conn, int(cur.lastrowid))
        assert item is not None
        return item

    def get_by_id(self, conn: sqlite3.Connection, item_id: int) -> Optional[ScheduleItemRow]:
        row = conn.execute("SELECT * FROM schedule_items WHERE id = ?", (item_id,)).fetchone()
        return _row_to_item(row) if row is not None else None

    def list_items(
        self,
        conn: sqlite3.Connection,
        *,
        statuses: Optional[Sequence[str]] = None,
        visibilities: Optional[Sequence[str]] = None,
        limit: int = 500,
    ) -> List[ScheduleItemRow]:
        """按状态与可见范围列出日程规划规则（按起始日期升序、编号升序）。"""
        clauses: List[str] = []
        params: List[object] = []
        if statuses:
            marks = ",".join("?" for _ in statuses)
            clauses.append(f"status IN ({marks})")
            params.extend(statuses)
        if visibilities:
            marks = ",".join("?" for _ in visibilities)
            clauses.append(f"visibility IN ({marks})")
            params.extend(visibilities)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(limit)
        rows = conn.execute(
            f"SELECT * FROM schedule_items {where} ORDER BY start_date ASC, id ASC LIMIT ?",
            params,
        ).fetchall()
        return [_row_to_item(r) for r in rows]

    def update(
        self,
        conn: sqlite3.Connection,
        item_id: int,
        *,
        title: Optional[str] = None,
        notes: Optional[str] = None,
        category: Optional[str] = None,
        certainty: Optional[str] = None,
        status: Optional[str] = None,
        visibility: Optional[str] = None,
        start_date: Optional[str] = None,
        time_mode: Optional[str] = None,
        slot_key: Optional[str] = None,
        start_time: Optional[str] = None,
        end_time: Optional[str] = None,
        recurrence: Optional[str] = None,
        weekdays: Optional[Sequence[int]] = None,
        month_day: Optional[int] = None,
        clear_month_day: bool = False,
        until_date: Optional[str] = None,
        clear_until_date: bool = False,
        pin_preview: Optional[bool] = None,
    ) -> Optional[ScheduleItemRow]:
        """局部更新一条日程规划；时间粒度或重复模式变更时同步清理无关字段保持一致。"""
        existing = self.get_by_id(conn, item_id)
        if existing is None:
            return None

        next_title = existing.title if title is None else title.strip()
        next_notes = existing.notes if notes is None else notes.strip()
        next_cat = existing.category if category is None else category
        next_cert = existing.certainty if certainty is None else certainty
        next_status = existing.status if status is None else status
        next_vis = existing.visibility if visibility is None else visibility
        next_start = existing.start_date if start_date is None else start_date
        next_tmode = existing.time_mode if time_mode is None else time_mode
        next_slot = existing.slot_key if slot_key is None else slot_key
        next_stime = existing.start_time if start_time is None else start_time
        next_etime = existing.end_time if end_time is None else end_time
        next_rec = existing.recurrence if recurrence is None else recurrence
        next_wd = list(existing.weekdays) if weekdays is None else sorted({int(d) for d in weekdays if 1 <= int(d) <= 7})
        next_mday = None if clear_month_day else (existing.month_day if month_day is None else month_day)
        next_until = None if clear_until_date else (existing.until_date if until_date is None else until_date)
        next_pin = existing.pin_preview if pin_preview is None else bool(pin_preview)

        if next_tmode != "slot":
            next_slot = ""
        if next_tmode != "exact":
            next_stime = ""
            next_etime = ""
        if next_rec == "none":
            next_wd = []
            next_mday = None
            next_until = None
        elif next_rec != "weekly":
            next_wd = []
        if next_rec != "monthly":
            next_mday = None

        now = int(self._clock_ms())
        conn.execute(
            """
            UPDATE schedule_items
            SET title = ?, notes = ?, category = ?, certainty = ?, status = ?, visibility = ?,
                start_date = ?, time_mode = ?, slot_key = ?, start_time = ?, end_time = ?,
                recurrence = ?, weekdays_json = ?, month_day = ?, until_date = ?, pin_preview = ?,
                updated_at_ms = ?
            WHERE id = ?
            """,
            (
                next_title,
                next_notes,
                next_cat,
                next_cert,
                next_status,
                next_vis,
                next_start,
                next_tmode,
                next_slot,
                next_stime,
                next_etime,
                next_rec,
                json.dumps(next_wd),
                next_mday,
                next_until,
                1 if next_pin else 0,
                now,
                item_id,
            ),
        )
        conn.commit()
        return self.get_by_id(conn, item_id)

    def delete(self, conn: sqlite3.Connection, item_id: int) -> bool:
        cur = conn.execute("DELETE FROM schedule_items WHERE id = ?", (item_id,))
        conn.commit()
        return cur.rowcount > 0

    def list_exceptions(
        self,
        conn: sqlite3.Connection,
        *,
        item_ids: Optional[Sequence[int]] = None,
    ) -> List[ScheduleExceptionRow]:
        """列出指定规划条目（或全部）的单次例外记录。"""
        if item_ids is not None:
            ids = [int(i) for i in item_ids]
            if not ids:
                return []
            marks = ",".join("?" for _ in ids)
            rows = conn.execute(
                f"SELECT * FROM schedule_exceptions WHERE item_id IN ({marks}) ORDER BY occurrence_date ASC",
                ids,
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM schedule_exceptions ORDER BY item_id ASC, occurrence_date ASC"
            ).fetchall()
        return [_row_to_exception(r) for r in rows]

    def upsert_exception(
        self,
        conn: sqlite3.Connection,
        *,
        item_id: int,
        occurrence_date: str,
        action: str,
        override_date: Optional[str] = None,
        override_title: Optional[str] = None,
        override_notes: Optional[str] = None,
        override_time_mode: Optional[str] = None,
        override_slot_key: Optional[str] = None,
        override_start_time: Optional[str] = None,
        override_end_time: Optional[str] = None,
        override_certainty: Optional[str] = None,
    ) -> ScheduleExceptionRow:
        """为定期规划的某个发生日写入或更新单次例外（改期、改文案/时间、标完成或取消）。"""
        now = int(self._clock_ms())
        clean_title = override_title.strip() if override_title is not None and override_title.strip() else None
        clean_notes = override_notes.strip() if override_notes is not None else None
        conn.execute(
            """
            INSERT INTO schedule_exceptions (
                item_id, occurrence_date, action, override_date, override_title, override_notes,
                override_time_mode, override_slot_key, override_start_time, override_end_time,
                override_certainty, created_at_ms, updated_at_ms
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(item_id, occurrence_date) DO UPDATE SET
                action = excluded.action,
                override_date = excluded.override_date,
                override_title = excluded.override_title,
                override_notes = excluded.override_notes,
                override_time_mode = excluded.override_time_mode,
                override_slot_key = excluded.override_slot_key,
                override_start_time = excluded.override_start_time,
                override_end_time = excluded.override_end_time,
                override_certainty = excluded.override_certainty,
                updated_at_ms = excluded.updated_at_ms
            """,
            (
                item_id,
                occurrence_date,
                action,
                override_date,
                clean_title,
                clean_notes,
                override_time_mode,
                override_slot_key,
                override_start_time,
                override_end_time,
                override_certainty,
                now,
                now,
            ),
        )
        conn.commit()
        row = conn.execute(
            "SELECT * FROM schedule_exceptions WHERE item_id = ? AND occurrence_date = ?",
            (item_id, occurrence_date),
        ).fetchone()
        assert row is not None
        return _row_to_exception(row)

    def delete_exception(self, conn: sqlite3.Connection, *, item_id: int, occurrence_date: str) -> bool:
        cur = conn.execute(
            "DELETE FROM schedule_exceptions WHERE item_id = ? AND occurrence_date = ?",
            (item_id, occurrence_date),
        )
        conn.commit()
        return cur.rowcount > 0

    def search(
        self,
        conn: sqlite3.Connection,
        *,
        query: str,
        visibilities: Sequence[str],
        limit: int = 8,
    ) -> List[ScheduleItemRow]:
        """按中文关键词拆词检索有效日程规划，供 recall_life 翻查远期活动与安排。"""
        terms = extract_query_terms(query)
        cleaned = (query or "").strip()
        if not terms and not cleaned:
            return []
        marks = ",".join("?" for _ in visibilities)
        like_terms = terms if terms else [cleaned]
        or_clauses = " OR ".join("(title LIKE ? OR notes LIKE ?)" for _ in like_terms)
        params: List[object] = list(visibilities)
        for term in like_terms:
            pattern = f"%{term}%"
            params.extend([pattern, pattern])
        params.append(limit)
        rows = conn.execute(
            f"""
            SELECT * FROM schedule_items
            WHERE status = 'planned'
              AND visibility IN ({marks})
              AND ({or_clauses})
            ORDER BY start_date ASC, id ASC
            LIMIT ?
            """,
            params,
        ).fetchall()
        return [_row_to_item(r) for r in rows]
