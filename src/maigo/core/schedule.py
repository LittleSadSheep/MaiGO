"""日程安排展开引擎与面向模型的排期文本渲染。

职责边界：
1. 纯函数展开单次与定期日程（none / daily / weekly / monthly），合并单次例外覆写（改期、改文案、标完成、单次取消）；
2. 为稳定背景构建严格不含跳动相对时间词的近期排期段落，窗口内无排期时显式声明“暂未排定”，杜绝模型自行编造档期；
3. 支持远期提前预告开关（``pin_preview``）：超过默认 7 天窗口但标记预告的重要规划，每条只预告下一次发生实例。
"""

from __future__ import annotations

import calendar
from datetime import date, timedelta
from typing import Dict, List, Optional, Sequence, Tuple

from maigo.core.models import ScheduleExceptionRow, ScheduleItemRow, ScheduleOccurrence
from maigo.core.privacy import sanitize_for_model

SCHEDULE_DEFAULT_WINDOW_DAYS: int = 7
SCHEDULE_PREVIEW_HORIZON_DAYS: int = 90

_WEEKDAY_SHORT: Tuple[str, ...] = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")

SCHEDULE_CATEGORY_LABELS: Dict[str, str] = {
    "live": "直播",
    "event": "活动",
    "task": "任务",
    "rest": "休息",
}

SCHEDULE_CERTAINTY_LABELS: Dict[str, str] = {
    "confirmed": "已敲定",
    "tentative": "暂定",
}

SCHEDULE_SLOT_LABELS: Dict[str, str] = {
    "morning": "上午",
    "afternoon": "下午",
    "evening": "晚上",
    "late_night": "深夜",
}

_SLOT_SORT_MINUTES: Dict[str, int] = {
    "morning": 240,
    "afternoon": 720,
    "evening": 1080,
    "late_night": 1380,
}


def parse_iso_date(day_key: str) -> date:
    """严格解析 YYYY-MM-DD 日期字符串；非法格式抛出 ValueError。"""
    cleaned = (day_key or "").strip()
    if len(cleaned) != 10 or cleaned[4] != "-" or cleaned[7] != "-":
        raise ValueError(f"日期需为 YYYY-MM-DD 格式: {day_key!r}")
    return date.fromisoformat(cleaned)


def format_cn_date(day_key: str) -> str:
    """把 YYYY-MM-DD 渲染为「M月D日（周X）」绝对日期，不含任何跳动相对词。"""
    d = parse_iso_date(day_key)
    return f"{d.month}月{d.day}日（{_WEEKDAY_SHORT[d.weekday()]}）"


def format_cn_short_date(day_key: str) -> str:
    """把 YYYY-MM-DD 渲染为「M月D日」。"""
    d = parse_iso_date(day_key)
    return f"{d.month}月{d.day}日"


def format_time_label(time_mode: str, slot_key: str, start_time: str, end_time: str) -> str:
    """按时间粒度生成可读时间段文本（全天 / 晚上 / 20:00-22:00 / 20:00）。"""
    if time_mode == "all_day":
        return "全天"
    if time_mode == "exact":
        st = (start_time or "").strip()
        et = (end_time or "").strip()
        if st and et:
            return f"{st}-{et}"
        return st or "全天"
    return SCHEDULE_SLOT_LABELS.get(slot_key, "全天")


def _sort_minute(time_mode: str, slot_key: str, start_time: str) -> int:
    """同一天内的排序键（按作息顺序：全天最前，其次精确时刻/时段）。"""
    if time_mode == "all_day":
        return -1
    if time_mode == "exact" and len(start_time) == 5 and start_time[2] == ":":
        try:
            hh = int(start_time[:2])
            mm = int(start_time[3:])
            return hh * 60 + mm
        except ValueError:
            return 0
    return _SLOT_SORT_MINUTES.get(slot_key, 720)


def _item_matches_date(item: ScheduleItemRow, target: date, start_d: date) -> bool:
    """判断一条规划的原始规律是否命中目标日期。"""
    if target < start_d:
        return False
    if item.until_date:
        until_d = parse_iso_date(item.until_date)
        if target > until_d:
            return False
    if item.recurrence == "none":
        return target == start_d
    if item.recurrence == "daily":
        return True
    if item.recurrence == "weekly":
        # Python date.isoweekday(): 1=周一 .. 7=周日；未显式勾星期时默认跟随起始日星期
        allowed = item.weekdays or [start_d.isoweekday()]
        return target.isoweekday() in allowed
    if item.recurrence == "monthly":
        # 遇小月（例如设定每月 31 号遇到 2 月或 4 月）自动夹到当月最后一天
        wanted = item.month_day if item.month_day is not None else start_d.day
        last_dom = calendar.monthrange(target.year, target.month)[1]
        return target.day == min(max(1, wanted), last_dom)
    return False


def _materialize_occurrence(
    item: ScheduleItemRow,
    *,
    occurrence_date: str,
    exc: Optional[ScheduleExceptionRow],
    is_pinned_preview: bool = False,
) -> ScheduleOccurrence:
    """将母规划与该日可选的单次例外合并为一个具体的日程实例。"""
    eff_date = occurrence_date
    eff_title = item.title
    eff_notes = item.notes
    eff_tmode = item.time_mode
    eff_slot = item.slot_key
    eff_stime = item.start_time
    eff_etime = item.end_time
    eff_cert = item.certainty
    eff_status = item.status
    has_exception = exc is not None

    if exc is not None:
        if exc.action == "cancelled":
            eff_status = "cancelled"
        elif exc.action == "done":
            eff_status = "done"
        if exc.override_date:
            eff_date = exc.override_date
        if exc.override_title is not None:
            eff_title = exc.override_title
        if exc.override_notes is not None:
            eff_notes = exc.override_notes
        if exc.override_time_mode is not None:
            eff_tmode = exc.override_time_mode
            if eff_tmode != "slot":
                eff_slot = ""
            if eff_tmode != "exact":
                eff_stime = ""
                eff_etime = ""
        if exc.override_slot_key is not None and eff_tmode == "slot":
            eff_slot = exc.override_slot_key
        if exc.override_start_time is not None and eff_tmode == "exact":
            eff_stime = exc.override_start_time
        if exc.override_end_time is not None and eff_tmode == "exact":
            eff_etime = exc.override_end_time
        if exc.override_certainty is not None:
            eff_cert = exc.override_certainty

    return ScheduleOccurrence(
        item_id=item.id,
        date_key=eff_date,
        original_date=occurrence_date,
        title=eff_title,
        notes=eff_notes,
        category=item.category,
        certainty=eff_cert,
        status=eff_status,
        visibility=item.visibility,
        time_mode=eff_tmode,
        slot_key=eff_slot,
        start_time=eff_stime,
        end_time=eff_etime,
        recurrence=item.recurrence,
        is_recurring=item.recurrence != "none",
        has_exception=has_exception,
        pin_preview=item.pin_preview,
        is_pinned_preview=is_pinned_preview,
    )


def expand_schedule_range(
    items: Sequence[ScheduleItemRow],
    exceptions: Sequence[ScheduleExceptionRow],
    *,
    start_date: str,
    end_date: str,
    include_cancelled: bool = False,
    include_done: bool = True,
) -> List[ScheduleOccurrence]:
    """将一组规划规则在闭区间 ``[start_date, end_date]`` 内展开为按时间排好序的具体日程实例。

    处理顺序：
    1. 按 ``(item_id, occurrence_date)`` 索引例外记录，并收集改期落入目标区间内的跨区例外；
    2. 逐日展开命中母规律的实例，应用对应例外；若该例把日期挪到区间外则不收入，挪到区间内则按新日期收入；
    3. 补齐“原定日期在区间外、但通过例外改期进了区间内”的实例，最后按日期、日内时段与编号排序。
    """
    range_start = parse_iso_date(start_date)
    range_end = parse_iso_date(end_date)
    if range_end < range_start:
        return []

    exc_map: Dict[Tuple[int, str], ScheduleExceptionRow] = {
        (exc.item_id, exc.occurrence_date): exc for exc in exceptions
    }
    rescheduled_in: Dict[int, List[ScheduleExceptionRow]] = {}
    for exc in exceptions:
        if exc.override_date and start_date <= exc.override_date <= end_date:
            rescheduled_in.setdefault(exc.item_id, []).append(exc)

    results: List[ScheduleOccurrence] = []
    seen_keys: set[Tuple[int, str]] = set()

    for item in items:
        if not include_cancelled and item.status == "cancelled":
            continue
        if not include_done and item.status == "done":
            continue
        item_start = parse_iso_date(item.start_date)
        scan_start = max(range_start, item_start)
        scan_end = range_end
        if item.until_date:
            scan_end = min(scan_end, parse_iso_date(item.until_date))

        if scan_start <= scan_end:
            cursor = scan_start
            while cursor <= scan_end:
                if _item_matches_date(item, cursor, item_start):
                    occ_key = cursor.isoformat()
                    exc = exc_map.get((item.id, occ_key))
                    occ = _materialize_occurrence(item, occurrence_date=occ_key, exc=exc)
                    if start_date <= occ.date_key <= end_date:
                        if (include_cancelled or occ.status != "cancelled") and (include_done or occ.status != "done"):
                            results.append(occ)
                            seen_keys.add((item.id, occ_key))
                cursor += timedelta(days=1)

        # 补收：原定日期在窗口外、但改期落入本窗口内的例外实例
        for exc in rescheduled_in.get(item.id, ()):
            if (item.id, exc.occurrence_date) in seen_keys:
                continue
            occ = _materialize_occurrence(item, occurrence_date=exc.occurrence_date, exc=exc)
            if start_date <= occ.date_key <= end_date:
                if (include_cancelled or occ.status != "cancelled") and (include_done or occ.status != "done"):
                    results.append(occ)
                    seen_keys.add((item.id, exc.occurrence_date))

    results.sort(key=lambda o: (o.date_key, _sort_minute(o.time_mode, o.slot_key, o.start_time), o.item_id))
    return results


def expand_upcoming_for_context(
    items: Sequence[ScheduleItemRow],
    exceptions: Sequence[ScheduleExceptionRow],
    *,
    current_day: str,
    window_days: int = SCHEDULE_DEFAULT_WINDOW_DAYS,
    preview_horizon_days: int = SCHEDULE_PREVIEW_HORIZON_DAYS,
) -> Tuple[str, str, List[ScheduleOccurrence]]:
    """为上下文投影展开未来窗口内排期与远期提前预告项（返回窗口起止日期与有序实例列表）。

    触发条件：生成稳定背景、各端上下文响应或签出快照时调用；
    规则：
    1. 展开 ``[current_day, current_day + window_days - 1]`` 内所有仍处于 ``planned`` 状态的安排；
    2. 对勾选了 ``pin_preview`` 且超出常规窗口的规划，在 ``preview_horizon_days`` 内只取其最近一次
       未取消、未完成的预告实例，防止远期周期规划撑爆提示词。
    """
    base = parse_iso_date(current_day)
    win_days = max(1, int(window_days))
    win_end = base + timedelta(days=win_days - 1)
    win_end_key = win_end.isoformat()

    regular = expand_schedule_range(
        items,
        exceptions,
        start_date=current_day,
        end_date=win_end_key,
        include_cancelled=False,
        include_done=False,
    )

    pinned_items = [item for item in items if item.pin_preview and item.status == "planned"]
    pinned_extra: List[ScheduleOccurrence] = []
    if pinned_items and preview_horizon_days > win_days:
        after_start = (win_end + timedelta(days=1)).isoformat()
        horizon_end = (base + timedelta(days=preview_horizon_days)).isoformat()
        already_in_window = {occ.item_id for occ in regular}
        future_all = expand_schedule_range(
            pinned_items,
            exceptions,
            start_date=after_start,
            end_date=horizon_end,
            include_cancelled=False,
            include_done=False,
        )
        seen_pinned: set[int] = set()
        for occ in future_all:
            if occ.item_id in already_in_window or occ.item_id in seen_pinned:
                continue
            seen_pinned.add(occ.item_id)
            pinned_extra.append(
                ScheduleOccurrence(
                    item_id=occ.item_id,
                    date_key=occ.date_key,
                    original_date=occ.original_date,
                    title=occ.title,
                    notes=occ.notes,
                    category=occ.category,
                    certainty=occ.certainty,
                    status=occ.status,
                    visibility=occ.visibility,
                    time_mode=occ.time_mode,
                    slot_key=occ.slot_key,
                    start_time=occ.start_time,
                    end_time=occ.end_time,
                    recurrence=occ.recurrence,
                    is_recurring=occ.is_recurring,
                    has_exception=occ.has_exception,
                    pin_preview=occ.pin_preview,
                    is_pinned_preview=True,
                )
            )

    combined = [*regular, *pinned_extra]
    combined.sort(key=lambda o: (o.date_key, _sort_minute(o.time_mode, o.slot_key, o.start_time), o.item_id))
    return current_day, win_end_key, combined


def next_occurrence_label(
    item: ScheduleItemRow,
    exceptions: Sequence[ScheduleExceptionRow],
    *,
    current_day: str,
    horizon_days: int = 180,
) -> str:
    """为 recall_life 查找某条规划从今天起的最近一次有效排期标签；已过或未命中时回落起始日期。"""
    base = parse_iso_date(current_day)
    end_key = (base + timedelta(days=horizon_days)).isoformat()
    occs = expand_schedule_range(
        [item],
        exceptions,
        start_date=current_day,
        end_date=end_key,
        include_cancelled=False,
        include_done=False,
    )
    if occs:
        first = occs[0]
        t_label = format_time_label(first.time_mode, first.slot_key, first.start_time, first.end_time)
        return f"{format_cn_date(first.date_key)} {t_label}"
    t_label = format_time_label(item.time_mode, item.slot_key, item.start_time, item.end_time)
    return f"{format_cn_date(item.start_date)} {t_label}"


def format_occurrence_line(
    occ: ScheduleOccurrence,
    *,
    known_external_ids: Sequence[str] = (),
) -> str:
    """将单条日程实例渲染为脱敏、无相对时间词的单行文本，供稳定背景与回复器复用。"""
    date_part = format_cn_date(occ.date_key)
    time_part = format_time_label(occ.time_mode, occ.slot_key, occ.start_time, occ.end_time)
    cat_part = SCHEDULE_CATEGORY_LABELS.get(occ.category, occ.category)
    cert_part = SCHEDULE_CERTAINTY_LABELS.get(occ.certainty, occ.certainty)
    tag_parts = [cert_part]
    if occ.is_pinned_preview:
        tag_parts.append("远期预告")
    tag_parts.append(cat_part)
    clean_title = sanitize_for_model(occ.title, known_external_ids)
    clean_notes = sanitize_for_model(occ.notes, known_external_ids)
    note_suffix = f"：{clean_notes}" if clean_notes else ""
    return f"- {date_part} {time_part} [{'·'.join(tag_parts)}] {clean_title}{note_suffix}"


def render_schedule_brief_section(
    occurrences: Sequence[ScheduleOccurrence],
    *,
    window_start: str,
    window_end: str,
    known_external_ids: Sequence[str] = (),
) -> str:
    """渲染写入稳定背景的【近期日程与未来安排】段落。

    无论窗口内有无排期，都输出显式事实段，确保模型明确区分“已定档”与“尚未排定”，
    避免因空白缺省而自行猜测或许诺开播时间与活动。
    """
    range_label = f"{format_cn_short_date(window_start)}至{format_cn_short_date(window_end)}"
    if not occurrences:
        return (
            "【近期日程与未来安排】\n"
            f"- {range_label}目前暂未排定具体日程或开播时间"
            "（未排定的未来时间、开播档期与活动均属尚未确定，被问及时如实说还没定好，不自行定档）。"
        )
    lines = [
        "【近期日程与未来安排】",
        f"以下为 {range_label} 期间及提前预告的已录入安排"
        "（未列出的日期与活动均属尚未定档，被问及时如实说还没定好，不自行定档）：",
    ]
    for occ in occurrences[:20]:
        lines.append(format_occurrence_line(occ, known_external_ids=known_external_ids))
    return "\n".join(lines)
