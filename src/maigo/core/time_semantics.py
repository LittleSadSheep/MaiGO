"""查询侧相对时间解析、意图识别与来源/平台筛选模块（零 IO 叶子模块）。

核心分工：
1. ``resolve_time_window`` / ``extract_time_window_from_query``：把调用端传入的相对时间
   （昨晚/昨天/前天/上周/明天/下周/最近一场直播）或绝对日期区间求值为精确毫秒上下界
   ``[start_ms, end_ms)`` 与作息日/时段清单；
2. 意图判定助手：区分“按日期翻看时间表（日程/直播起止/分时段纪要）”与“带实体关键词的主题搜”，
   并防止自动预召回在普通寒暄带“今天”时灌水；
3. ``resolve_source_filter``：将用户或模型给出的来源平台别名（直播间/QQ群/Minecraft/B站/规划等）
   统一映射为跨多表一致的筛选谓词。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
import re
from typing import Dict, List, Optional, Tuple

from maigo.core.models import (
    EpisodeRecordRow,
    EpisodeRow,
    ExperienceEventRow,
    KnowledgeRelationRow,
    LifeArcRow,
    PersonaAnchorRow,
    TopicSeedRow,
)
from maigo.core.time_anchor import (
    SLOT_BASE_LABELS,
    WEEKDAY_CN,
    anchor_relative_time,
    compute_workday_date,
    format_cn_date_label,
    format_cn_date_with_rel,
    format_duration_cn,
    format_episode_time_span,
    format_local_datetime,
    format_local_hm,
    relative_day_word,
)

__all__ = [
    "SLOT_BASE_LABELS",
    "WEEKDAY_CN",
    "ResolvedTimeWindow",
    "SourceFilter",
    "anchor_relative_time",
    "compute_workday_date",
    "extract_time_window_from_query",
    "format_cn_date_label",
    "format_cn_date_with_rel",
    "format_duration_cn",
    "format_episode_time_span",
    "format_local_datetime",
    "format_local_hm",
    "has_pre_recall_time_intent",
    "is_live_session_intent",
    "is_schedule_intent",
    "is_timetable_overview_query",
    "relative_day_word",
    "resolve_source_filter",
    "resolve_time_window",
]


@dataclass(frozen=True)
class ResolvedTimeWindow:
    """由相对时间或绝对日期表达式求值后的精确绝对时间窗口。"""

    canonical: str
    label: str
    start_ms: int
    end_ms: int
    day_keys: Tuple[str, ...]
    slot_keys: Optional[Tuple[str, ...]] = None
    includes_past: bool = True
    includes_future: bool = False
    last_live_only: bool = False
    matched_phrase: str = ""


def _slot_bounds_ms(
    day_date: date,
    slot_keys: Optional[Tuple[str, ...]],
    *,
    day_rollover_hour: int,
    timezone_offset_hours: int,
) -> Tuple[int, int]:
    """根据作息日与目标时段集合计算精确毫秒区间 ``[start_ms, end_ms)``。"""
    tz = timezone(timedelta(hours=timezone_offset_hours))
    day_start = datetime(day_date.year, day_date.month, day_date.day, day_rollover_hour, 0, 0, tzinfo=tz)
    if not slot_keys:
        return int(day_start.timestamp() * 1000), int((day_start + timedelta(hours=24)).timestamp() * 1000)

    slot_offsets: Dict[str, Tuple[int, int]] = {
        "morning": (day_rollover_hour, 12),
        "afternoon": (12, 18),
        "evening": (18, 23),
        "late_night": (23, 24 + day_rollover_hour),
    }
    bounds = [slot_offsets[sk] for sk in slot_keys if sk in slot_offsets]
    if not bounds:
        return int(day_start.timestamp() * 1000), int((day_start + timedelta(hours=24)).timestamp() * 1000)

    midnight = datetime(day_date.year, day_date.month, day_date.day, 0, 0, 0, tzinfo=tz)
    start_dt = midnight + timedelta(hours=min(b[0] for b in bounds))
    end_dt = midnight + timedelta(hours=max(b[1] for b in bounds))
    return int(start_dt.timestamp() * 1000), int(end_dt.timestamp() * 1000)


def _day_range_keys(start_d: date, end_d: date, *, max_days: int = 90) -> Tuple[str, ...]:
    if end_d < start_d:
        start_d, end_d = end_d, start_d
    span = min((end_d - start_d).days + 1, max_days)
    return tuple((start_d + timedelta(days=i)).isoformat() for i in range(span))


def _make_day_window(
    target: date,
    *,
    current_day: date,
    canonical: str,
    display_hint: str,
    slot_keys: Optional[Tuple[str, ...]] = None,
    day_rollover_hour: int = 4,
    timezone_offset_hours: int = 8,
    matched_phrase: str = "",
) -> ResolvedTimeWindow:
    start_ms, end_ms = _slot_bounds_ms(
        target, slot_keys, day_rollover_hour=day_rollover_hour, timezone_offset_hours=timezone_offset_hours
    )
    day_key = target.isoformat()
    tz = timezone(timedelta(hours=timezone_offset_hours))
    if slot_keys:
        s_dt = datetime.fromtimestamp(start_ms / 1000.0, tz=tz)
        e_dt = datetime.fromtimestamp(end_ms / 1000.0, tz=tz)
        end_tag = e_dt.strftime("%H:%M") if e_dt.date() == s_dt.date() else e_dt.strftime("%m-%d %H:%M")
        span_txt = f"{s_dt.strftime('%Y-%m-%d %H:%M')}～{end_tag}"
        label = f"{span_txt}（{display_hint}）" if display_hint else span_txt
    else:
        rel = display_hint or relative_day_word(day_key, current_day=current_day.isoformat())
        label = f"{day_key}（{rel}）" if rel else day_key
    return ResolvedTimeWindow(
        canonical=canonical,
        label=label,
        start_ms=start_ms,
        end_ms=end_ms,
        day_keys=(day_key,),
        slot_keys=slot_keys,
        includes_past=target <= current_day,
        includes_future=target >= current_day,
        matched_phrase=matched_phrase,
    )


def _make_multi_day_window(
    start_d: date,
    end_d: date,
    *,
    current_day: date,
    canonical: str,
    display_hint: str,
    day_rollover_hour: int = 4,
    timezone_offset_hours: int = 8,
    matched_phrase: str = "",
) -> ResolvedTimeWindow:
    if end_d < start_d:
        start_d, end_d = end_d, start_d
    if (end_d - start_d).days >= 90:
        end_d = start_d + timedelta(days=89)
    start_ms, _ = _slot_bounds_ms(
        start_d, None, day_rollover_hour=day_rollover_hour, timezone_offset_hours=timezone_offset_hours
    )
    _, end_ms = _slot_bounds_ms(
        end_d, None, day_rollover_hour=day_rollover_hour, timezone_offset_hours=timezone_offset_hours
    )
    span = f"{start_d.isoformat()}～{end_d.isoformat()}" if start_d != end_d else start_d.isoformat()
    label = f"{span}（{display_hint}）" if display_hint else span
    return ResolvedTimeWindow(
        canonical=canonical,
        label=label,
        start_ms=start_ms,
        end_ms=end_ms,
        day_keys=_day_range_keys(start_d, end_d),
        slot_keys=None,
        includes_past=start_d <= current_day,
        includes_future=end_d >= current_day,
        matched_phrase=matched_phrase,
    )


def _parse_single_cn_or_iso_date(raw: str, *, current_day: date) -> Optional[date]:
    text = (raw or "").strip()
    m_iso = re.fullmatch(r"(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})", text)
    if m_iso:
        try:
            return date(int(m_iso.group(1)), int(m_iso.group(2)), int(m_iso.group(3)))
        except ValueError:
            return None
    m_cn_full = re.fullmatch(r"(\d{4})年(\d{1,2})月(\d{1,2})[日号]?", text)
    if m_cn_full:
        try:
            return date(int(m_cn_full.group(1)), int(m_cn_full.group(2)), int(m_cn_full.group(3)))
        except ValueError:
            return None
    m_cn_md = re.fullmatch(r"(\d{1,2})月(\d{1,2})[日号]", text)
    if m_cn_md:
        month, day = int(m_cn_md.group(1)), int(m_cn_md.group(2))
        cands: List[date] = []
        for yr in (current_day.year - 1, current_day.year, current_day.year + 1):
            try:
                cands.append(date(yr, month, day))
            except ValueError:
                continue
        if cands:
            return min(cands, key=lambda d: abs((d - current_day).days))
    return None


_WEEKDAY_CHAR_MAP: Dict[str, int] = {"一": 0, "二": 1, "三": 2, "四": 3, "五": 4, "六": 5, "日": 6, "天": 6}
_NIGHT_SLOTS: Tuple[str, ...] = ("evening", "late_night")
_EXACT_RELATIVE_ALIASES: Dict[str, Tuple[int, Optional[Tuple[str, ...]], str, str]] = {
    "today": (0, None, "today", "今天"),
    "今天": (0, None, "today", "今天"),
    "今日": (0, None, "today", "今天"),
    "this_morning": (0, ("morning",), "this_morning", "今天上午"),
    "今早": (0, ("morning",), "this_morning", "今天上午"),
    "今天早上": (0, ("morning",), "this_morning", "今天上午"),
    "今天上午": (0, ("morning",), "this_morning", "今天上午"),
    "this_afternoon": (0, ("afternoon",), "this_afternoon", "今天下午"),
    "今天下午": (0, ("afternoon",), "this_afternoon", "今天下午"),
    "tonight": (0, _NIGHT_SLOTS, "tonight", "今晚"),
    "this_evening": (0, _NIGHT_SLOTS, "tonight", "今晚"),
    "今晚": (0, _NIGHT_SLOTS, "tonight", "今晚"),
    "今天晚上": (0, _NIGHT_SLOTS, "tonight", "今晚"),
    "今天晚间": (0, _NIGHT_SLOTS, "tonight", "今晚"),
    "今天深夜": (0, ("late_night",), "tonight", "今天深夜"),
    "yesterday": (-1, None, "yesterday", "昨天"),
    "昨天": (-1, None, "yesterday", "昨天"),
    "昨日": (-1, None, "yesterday", "昨天"),
    "last_night": (-1, _NIGHT_SLOTS, "last_night", "昨晚"),
    "yesterday_evening": (-1, _NIGHT_SLOTS, "last_night", "昨晚"),
    "昨晚": (-1, _NIGHT_SLOTS, "last_night", "昨晚"),
    "昨夜": (-1, _NIGHT_SLOTS, "last_night", "昨晚"),
    "昨天晚上": (-1, _NIGHT_SLOTS, "last_night", "昨晚"),
    "昨天晚间": (-1, _NIGHT_SLOTS, "last_night", "昨晚"),
    "昨天深夜": (-1, _NIGHT_SLOTS, "last_night", "昨晚"),
    "yesterday_morning": (-1, ("morning",), "yesterday_morning", "昨天上午"),
    "昨早": (-1, ("morning",), "yesterday_morning", "昨天上午"),
    "昨天早上": (-1, ("morning",), "yesterday_morning", "昨天上午"),
    "昨天上午": (-1, ("morning",), "yesterday_morning", "昨天上午"),
    "yesterday_afternoon": (-1, ("afternoon",), "yesterday_afternoon", "昨天下午"),
    "昨天下午": (-1, ("afternoon",), "yesterday_afternoon", "昨天下午"),
    "day_before_yesterday": (-2, None, "day_before_yesterday", "前天"),
    "前天": (-2, None, "day_before_yesterday", "前天"),
    "前日": (-2, None, "day_before_yesterday", "前天"),
    "day_before_yesterday_night": (-2, _NIGHT_SLOTS, "day_before_yesterday_night", "前晚"),
    "前晚": (-2, _NIGHT_SLOTS, "day_before_yesterday_night", "前晚"),
    "前天晚上": (-2, _NIGHT_SLOTS, "day_before_yesterday_night", "前晚"),
    "tomorrow": (1, None, "tomorrow", "明天"),
    "明天": (1, None, "tomorrow", "明天"),
    "明日": (1, None, "tomorrow", "明天"),
    "tomorrow_morning": (1, ("morning",), "tomorrow_morning", "明早"),
    "明早": (1, ("morning",), "tomorrow_morning", "明早"),
    "明天上午": (1, ("morning",), "tomorrow_morning", "明天上午"),
    "明天早上": (1, ("morning",), "tomorrow_morning", "明天早上"),
    "tomorrow_afternoon": (1, ("afternoon",), "tomorrow_afternoon", "明天下午"),
    "明天下午": (1, ("afternoon",), "tomorrow_afternoon", "明天下午"),
    "tomorrow_night": (1, _NIGHT_SLOTS, "tomorrow_night", "明晚"),
    "明晚": (1, _NIGHT_SLOTS, "tomorrow_night", "明晚"),
    "明天晚上": (1, _NIGHT_SLOTS, "tomorrow_night", "明晚"),
    "day_after_tomorrow": (2, None, "day_after_tomorrow", "后天"),
    "后天": (2, None, "day_after_tomorrow", "后天"),
    "后日": (2, None, "day_after_tomorrow", "后天"),
    "后晚": (2, _NIGHT_SLOTS, "day_after_tomorrow_night", "后晚"),
    "后天晚上": (2, _NIGHT_SLOTS, "day_after_tomorrow_night", "后晚"),
}
_LAST_LIVE_ALIASES = frozenset(
    {"last_live", "latest_live", "last_stream", "最近一场直播", "最近一次直播", "上一场直播", "上次直播", "上场直播"}
)


def resolve_time_window(
    expr: str,
    *,
    reference_ms: int,
    day_rollover_hour: int = 4,
    timezone_offset_hours: int = 8,
    matched_phrase: str = "",
) -> Optional[ResolvedTimeWindow]:
    """将显式 ``time_range`` 表达式求值为精确绝对时间窗口。"""
    raw = (expr or "").strip()
    if not raw:
        return None
    norm = raw.lower().replace(" ", "")
    current_day = compute_workday_date(
        reference_ms, day_rollover_hour=day_rollover_hour, timezone_offset_hours=timezone_offset_hours
    )
    phrase = matched_phrase or raw

    if norm in _LAST_LIVE_ALIASES or raw in _LAST_LIVE_ALIASES:
        return ResolvedTimeWindow(
            canonical="last_live",
            label="最近一场直播",
            start_ms=0,
            end_ms=int(reference_ms) + 1,
            day_keys=(),
            includes_past=True,
            includes_future=False,
            last_live_only=True,
            matched_phrase=phrase,
        )

    alias_hit = _EXACT_RELATIVE_ALIASES.get(norm) or _EXACT_RELATIVE_ALIASES.get(raw)
    if alias_hit is not None:
        delta, slots, canonical, hint = alias_hit
        return _make_day_window(
            current_day + timedelta(days=delta),
            current_day=current_day,
            canonical=canonical,
            display_hint=hint,
            slot_keys=slots,
            day_rollover_hour=day_rollover_hour,
            timezone_offset_hours=timezone_offset_hours,
            matched_phrase=phrase,
        )

    week_start = current_day - timedelta(days=current_day.weekday())
    week_presets: Dict[str, Tuple[int, int, str, str]] = {
        "this_week": (0, 6, "this_week", "本周"),
        "本周": (0, 6, "this_week", "本周"),
        "这周": (0, 6, "this_week", "本周"),
        "这星期": (0, 6, "this_week", "本周"),
        "本星期": (0, 6, "this_week", "本周"),
        "last_week": (-7, -1, "last_week", "上周"),
        "上周": (-7, -1, "last_week", "上周"),
        "上星期": (-7, -1, "last_week", "上周"),
        "next_week": (7, 13, "next_week", "下周"),
        "下周": (7, 13, "next_week", "下周"),
        "下星期": (7, 13, "next_week", "下周"),
        "this_weekend": (5, 6, "this_weekend", "本周末"),
        "weekend": (5, 6, "this_weekend", "本周末"),
        "本周末": (5, 6, "this_weekend", "本周末"),
        "这周末": (5, 6, "this_weekend", "本周末"),
        "周末": (5, 6, "this_weekend", "本周末"),
    }
    if norm in week_presets:
        s_off, e_off, canon, hint = week_presets[norm]
        return _make_multi_day_window(
            week_start + timedelta(days=s_off),
            week_start + timedelta(days=e_off),
            current_day=current_day,
            canonical=canon,
            display_hint=hint,
            day_rollover_hour=day_rollover_hour,
            timezone_offset_hours=timezone_offset_hours,
            matched_phrase=phrase,
        )

    m_wd = re.fullmatch(r"(上|本|这|下)(?:周|星期)([一二三四五六日天])", raw)
    if m_wd:
        week_offset = {"上": -7, "本": 0, "这": 0, "下": 7}[m_wd.group(1)]
        target = week_start + timedelta(days=week_offset + _WEEKDAY_CHAR_MAP[m_wd.group(2)])
        return _make_day_window(
            target,
            current_day=current_day,
            canonical=f"weekday:{target.isoformat()}",
            display_hint=raw,
            day_rollover_hour=day_rollover_hour,
            timezone_offset_hours=timezone_offset_hours,
            matched_phrase=phrase,
        )

    m_recent = re.fullmatch(r"(?:recent_|last_)(\d{1,2})d|(?:最近|近)(\d{1,2})天", norm)
    if m_recent:
        n_days = max(1, min(90, int(m_recent.group(1) or m_recent.group(2))))
        return _make_multi_day_window(
            current_day - timedelta(days=n_days - 1),
            current_day,
            current_day=current_day,
            canonical=f"recent_{n_days}d",
            display_hint=f"最近 {n_days} 天",
            day_rollover_hour=day_rollover_hour,
            timezone_offset_hours=timezone_offset_hours,
            matched_phrase=phrase,
        )

    m_next = re.fullmatch(r"next_(\d{1,2})d|(?:未来|接下来|后面)(\d{1,2})天", norm)
    if m_next:
        n_days = max(1, min(90, int(m_next.group(1) or m_next.group(2))))
        return _make_multi_day_window(
            current_day,
            current_day + timedelta(days=n_days - 1),
            current_day=current_day,
            canonical=f"next_{n_days}d",
            display_hint=f"未来 {n_days} 天",
            day_rollover_hour=day_rollover_hour,
            timezone_offset_hours=timezone_offset_hours,
            matched_phrase=phrase,
        )

    m_range = re.fullmatch(r"(.+?)(?:\.\.|~|～|到|至)(.+)", raw)
    if m_range:
        d1 = _parse_single_cn_or_iso_date(m_range.group(1), current_day=current_day)
        d2 = _parse_single_cn_or_iso_date(m_range.group(2), current_day=current_day)
        if d1 is not None and d2 is not None:
            return _make_multi_day_window(
                d1,
                d2,
                current_day=current_day,
                canonical=f"range:{d1.isoformat()}..{d2.isoformat()}",
                display_hint="",
                day_rollover_hour=day_rollover_hour,
                timezone_offset_hours=timezone_offset_hours,
                matched_phrase=phrase,
            )

    m_abs_slot = re.fullmatch(
        r"(\d{4}[-/.]\d{1,2}[-/.]\d{1,2}|\d{4}年\d{1,2}月\d{1,2}[日号]?|\d{1,2}月\d{1,2}[日号])\s*(上午|早上|下午|晚上|晚间|晚|深夜)?",
        raw,
    )
    if m_abs_slot:
        parsed_d = _parse_single_cn_or_iso_date(m_abs_slot.group(1), current_day=current_day)
        if parsed_d is not None:
            slot_word = m_abs_slot.group(2) or ""
            slot_keys = {
                "上午": ("morning",),
                "早上": ("morning",),
                "下午": ("afternoon",),
                "晚上": _NIGHT_SLOTS,
                "晚间": _NIGHT_SLOTS,
                "晚": _NIGHT_SLOTS,
                "深夜": ("late_night",),
            }.get(slot_word)
            return _make_day_window(
                parsed_d,
                current_day=current_day,
                canonical=f"date:{parsed_d.isoformat()}",
                display_hint=f"{format_cn_date_label(parsed_d.isoformat())}{slot_word}" if slot_word else "",
                slot_keys=slot_keys,
                day_rollover_hour=day_rollover_hour,
                timezone_offset_hours=timezone_offset_hours,
                matched_phrase=phrase,
            )
    return None


_QUERY_TIME_PATTERNS: Tuple[re.Pattern[str], ...] = (
    re.compile(
        r"(?:\d{4}[-/]\d{1,2}[-/]\d{1,2}|\d{4}年\d{1,2}月\d{1,2}[日号]?|\d{1,2}月\d{1,2}[日号])"
        r"(?:\.\.|~|～|到|至)"
        r"(?:\d{4}[-/]\d{1,2}[-/]\d{1,2}|\d{4}年\d{1,2}月\d{1,2}[日号]?|\d{1,2}月\d{1,2}[日号])"
    ),
    re.compile(
        r"(?:\d{4}[-/]\d{1,2}[-/]\d{1,2}|\d{4}年\d{1,2}月\d{1,2}[日号]?|\d{1,2}月\d{1,2}[日号])"
        r"(?:上午|早上|下午|晚上|晚间|深夜|晚)?"
    ),
    re.compile(r"最近一场直播|最近一次直播|上一场直播|上次直播|上场直播"),
    re.compile(r"(?:上|本|这|下)(?:周|星期)[一二三四五六日天]"),
    re.compile(r"(?:最近|近|未来|接下来|后面)\d{1,2}天"),
    re.compile(
        r"昨天晚上|昨天晚间|昨天深夜|昨天上午|昨天早上|昨天下午|"
        r"今天晚上|今天晚间|今天深夜|今天上午|今天早上|今天下午|"
        r"明天晚上|明天上午|明天早上|明天下午|前天晚上|后天晚上|"
        r"本周末|这周末|上星期|下星期|这星期|本星期|"
        r"昨晚|昨夜|昨早|今晚|今早|前晚|明晚|明早|后晚|"
        r"昨天|昨日|今天|今日|前天|前日|明天|明日|后天|后日|"
        r"上周|本周|这周|下周|周末"
    ),
)


def extract_time_window_from_query(
    query: str,
    *,
    reference_ms: int,
    day_rollover_hour: int = 4,
    timezone_offset_hours: int = 8,
) -> Tuple[Optional[ResolvedTimeWindow], str]:
    """从自然语言提问中自动识别时间表达式并剥离，返回 ``(时间窗口, 剩余查询文本)``。"""
    text = (query or "").strip()
    if not text:
        return None, ""
    for pat in _QUERY_TIME_PATTERNS:
        m = pat.search(text)
        if not m:
            continue
        phrase = m.group(0)
        window = resolve_time_window(
            phrase,
            reference_ms=reference_ms,
            day_rollover_hour=day_rollover_hour,
            timezone_offset_hours=timezone_offset_hours,
            matched_phrase=phrase,
        )
        if window is not None:
            remaining = re.sub(r"\s+", " ", (text[: m.start()] + " " + text[m.end() :]).strip())
            return window, remaining
    return None, text


_LIVE_INTENT_RE = re.compile(r"(?:直播|开播|下播|播了|播到|几点播|从几点|直播间|场次|播多久|播的|那场|这场)")
_SCHEDULE_INTENT_RE = re.compile(r"(?:日程|安排|规划|计划|档期|有播吗|会播吗|开播吗|什么时候播|几点开播|打算干|打算做)")
_TIMETABLE_GENERIC_INTENT_RE = re.compile(
    r"(?:干嘛|干了|做了|聊了|发生了|经历了|忙了|忙啥|干啥|做啥|说啥|玩啥|玩了|几点|多久|时长|什么时候|啥时候|时间表|日程|安排|规划|计划|直播|开播|下播|播到|播了)"
)
_TIMETABLE_GENERIC_TOKENS_RE = re.compile(
    r"(?:直播间|直播|开播|下播|播了多久|播多久|从几点|播到几点|几点到几点|几点播|几点开始|几点结束|几点|多久|时长|"
    r"日程|安排|规划|计划|档期|时间表|行程|活动|经历|动态|近况|情况|记录|日记|摘要|"
    r"干了什么|做了什么|聊了什么|发生了什么|忙了什么|玩了什么|说了什么|干嘛了|干嘛|干啥|做啥|聊啥|忙啥|玩啥|"
    r"有什么|有没有|有啥|哪些|什么|啥|怎么|怎么样|怎样|哪场|那场|这场|一下|吗|呢|啊|吧|呀|的|了|在|是|你|我|她|他|都|还|从|到|有|播|？|\?|！|!|，|,|。|\.|、|\s)+"
)


def is_live_session_intent(text: str) -> bool:
    """判断查询文本是否在询问直播场次、起止时刻或直播时长。"""
    return bool(_LIVE_INTENT_RE.search(text or ""))


def is_schedule_intent(text: str) -> bool:
    """判断查询文本是否在询问未来日程、排期或开播计划。"""
    return bool(_SCHEDULE_INTENT_RE.search(text or ""))


def is_timetable_overview_query(remaining_query: str) -> bool:
    """判断剥离时间词后的剩余文本是否属于泛指时间表/直播时间/日程查询（不含具体主题实体词）。"""
    clean = re.sub(r"@[^\s@]+", " ", remaining_query or "").strip()
    if not clean:
        return True
    return len(_TIMETABLE_GENERIC_TOKENS_RE.sub("", clean).strip()) <= 1


def has_pre_recall_time_intent(text: str) -> bool:
    """高置信自动预召回门槛：必须包含明确回忆/直播/日程询问意图，避免普通寒暄带“今天”就灌水。"""
    return bool(_TIMETABLE_GENERIC_INTENT_RE.search(text or ""))


@dataclass(frozen=True)
class SourceFilter:
    """跨多表一致的来源/平台筛选条件。"""

    canonical: str
    label: str
    branches: Tuple[str, ...] = ()
    game_only: bool = False
    schedule_only: bool = False
    sightings_only: bool = False
    prefer_episodes: bool = False
    platform_hint: str = ""

    def matches_event(self, ev: ExperienceEventRow) -> bool:
        if self.schedule_only or self.sightings_only:
            return False
        b = ev.branch_id.strip().lower()
        if self.game_only:
            return bool(ev.save_id) or b == "mc_runner" or "minecraft" in (ev.summary or "").lower()
        return b in self.branches if self.branches else True

    def matches_episode(self, ep: EpisodeRow) -> bool:
        if self.schedule_only or self.sightings_only:
            return False
        if self.game_only:
            return bool(ep.save_id) or ep.branch_id.strip().lower() in ("amaidesu", "mc_runner")
        if self.platform_hint and ep.platform.strip().lower() == self.platform_hint:
            return True
        return ep.branch_id.strip().lower() in self.branches if self.branches else True

    def matches_record(self, rec: EpisodeRecordRow) -> bool:
        if self.schedule_only or self.sightings_only:
            return False
        b = rec.branch_id.strip().lower()
        if self.game_only:
            return bool(rec.save_id) or b == "mc_runner" or rec.record_type in ("game_event", "work_doc", "creature")
        return b in self.branches if self.branches else True

    def matches_anchor(self, anc: PersonaAnchorRow) -> bool:
        if self.schedule_only or self.sightings_only:
            return False
        if self.game_only:
            return bool(anc.save_id) or anc.branch_id.strip().lower() == "mc_runner"
        return anc.branch_id.strip().lower() in self.branches if self.branches else True

    def matches_arc(self, arc: LifeArcRow) -> bool:
        if self.schedule_only or self.sightings_only:
            return False
        if self.game_only:
            return bool(arc.save_id) or "minecraft" in (arc.title + " " + arc.summary).lower()
        return self.prefer_episodes or not self.branches

    def matches_relation(self, rel: KnowledgeRelationRow) -> bool:
        if self.schedule_only or self.sightings_only:
            return False
        if self.game_only:
            return bool(rel.save_id) or rel.branch_id.strip().lower() in ("amaidesu", "mc_runner")
        return rel.branch_id.strip().lower() in self.branches if self.branches else True

    def matches_topic(self, topic: TopicSeedRow) -> bool:
        """判断一条见闻或待聊话题是否命中当前来源平台筛选条件。"""
        if self.schedule_only:
            return False
        if self.sightings_only:
            return topic.scope_type in ("world", "peer")
        plat = (topic.source_platform or "").strip().lower()
        b = (topic.source_branch or "").strip().lower()
        if self.game_only:
            return plat == "minecraft" or b == "mc_runner" or "minecraft" in f"{topic.title} {topic.summary}".lower()
        if self.platform_hint and plat == self.platform_hint:
            return True
        return b in self.branches if self.branches else True


_SRC_QQ = SourceFilter(canonical="qq", label="QQ群", branches=("maibot",), platform_hint="qq")
_SRC_LIVE = SourceFilter(canonical="live", label="直播间", branches=("amaidesu",), prefer_episodes=True, platform_hint="live")
_SRC_MC = SourceFilter(
    canonical="minecraft",
    label="Minecraft",
    branches=("amaidesu", "mc_runner"),
    game_only=True,
    platform_hint="minecraft",
)
_SRC_BILI = SourceFilter(canonical="bilibili", label="B站", branches=("bilibili_ops", "bilibili"), platform_hint="bilibili")
_SRC_X = SourceFilter(canonical="x", label="X", branches=("x_ops", "x", "twitter"), platform_hint="x")
_SRC_RSS = SourceFilter(canonical="rss", label="订阅浏览", branches=("rss_collector", "rss"), platform_hint="rss")
_SRC_DAILY = SourceFilter(canonical="daily", label="日常浏览", branches=("daily_feeder", "daily"), platform_hint="daily")
_SRC_MANUAL = SourceFilter(canonical="manual", label="手动录入", branches=("manual", "operator"), platform_hint="manual")
_SRC_SCHED = SourceFilter(canonical="schedule", label="日程规划", schedule_only=True)
_SRC_WORLD = SourceFilter(canonical="world", label="外界见闻", sightings_only=True)

_SOURCE_PRESETS: Dict[str, SourceFilter] = {
    "qq": _SRC_QQ,
    "maibot": _SRC_QQ,
    "qq群": _SRC_QQ,
    "群聊": _SRC_QQ,
    "live": _SRC_LIVE,
    "stream": _SRC_LIVE,
    "amaidesu": _SRC_LIVE,
    "直播": _SRC_LIVE,
    "直播间": _SRC_LIVE,
    "minecraft": _SRC_MC,
    "mc": _SRC_MC,
    "mc_runner": _SRC_MC,
    "游戏": _SRC_MC,
    "bilibili": _SRC_BILI,
    "bili": _SRC_BILI,
    "b站": _SRC_BILI,
    "bilibili_ops": _SRC_BILI,
    "x": _SRC_X,
    "twitter": _SRC_X,
    "x_ops": _SRC_X,
    "rss": _SRC_RSS,
    "rss_collector": _SRC_RSS,
    "订阅浏览": _SRC_RSS,
    "daily": _SRC_DAILY,
    "daily_feeder": _SRC_DAILY,
    "日常浏览": _SRC_DAILY,
    "manual": _SRC_MANUAL,
    "手动": _SRC_MANUAL,
    "schedule": _SRC_SCHED,
    "规划": _SRC_SCHED,
    "日程": _SRC_SCHED,
    "world": _SRC_WORLD,
    "sighting": _SRC_WORLD,
    "sightings": _SRC_WORLD,
    "见闻": _SRC_WORLD,
    "外界": _SRC_WORLD,
    "资讯": _SRC_WORLD,
}


def resolve_source_filter(source: Optional[str]) -> Optional[SourceFilter]:
    """将来源/平台字符串解析为统一过滤器；空串或 ``all`` 返回 ``None``（不过滤）。"""
    clean = (source or "").strip()
    if not clean:
        return None
    low = clean.lower()
    if low in ("all", "any", "全部", "不限"):
        return None
    preset = _SOURCE_PRESETS.get(low) or _SOURCE_PRESETS.get(clean)
    return preset if preset is not None else SourceFilter(canonical=f"branch:{low}", label=clean, branches=(low,))
