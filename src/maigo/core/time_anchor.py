"""存储侧绝对时间锚定与客观时间格式化模块（零 IO 叶子模块）。

职责边界：
1. ``anchor_relative_time``：将整理产物里的裸相对时间词（今天/昨天/昨晚/明天等）按归属作息日
   改写为绝对中文日期（如 ``12月5日晚``），保护引号内原话不动，杜绝跨日语义漂移；
2. 客观时间展示助手：按统一本地时区与作息切日口径输出中文日期、瞬时相对距离注记（仅读取时拼装、不落库）
   及场次精确起止时间与时长（如 ``2026-12-06 22:41～次日 00:08（约 1 小时 27 分钟）``）。
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import re
from typing import Dict, List, Optional, Tuple

WEEKDAY_CN: Tuple[str, ...] = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")
SLOT_BASE_LABELS: Dict[str, str] = {
    "yesterday_carry": "前一日摘要",
    "morning": "上午",
    "afternoon": "下午",
    "evening": "晚上",
    "late_night": "深夜",
}

# 按成对引号切分文本，仅改写引号外整理正文中的相对时间词，绝不篡改原话引用或切片标题
_QUOTED_SPAN_RE = re.compile(r"(「[^」\n]*」|『[^』\n]*』|“[^”\n]*”|‘[^’\n]*’|\"[^\"\n]*\")")
# 前面紧贴绝对日期（如“2026年12月5日昨晚”）时，仅保留时段后缀避免出现“12月5日12月5日晚”叠字
_PRECEDED_BY_ABS_DATE_RE = re.compile(r"(?:\d{4}年)?\d{1,2}月\d{1,2}[日号]$")
_DUP_DATE_RE = re.compile(r"((?:\d{4}年)?\d{1,2}月\d{1,2}日)\1")

_REL_TOKEN_SPEC: Tuple[Tuple[str, int, str], ...] = (
    ("今天凌晨", 0, "凌晨"),
    ("今天清晨", 0, "清晨"),
    ("今天早上", 0, "早上"),
    ("今天上午", 0, "上午"),
    ("今天中午", 0, "中午"),
    ("今天下午", 0, "下午"),
    ("今天傍晚", 0, "傍晚"),
    ("今天晚上", 0, "晚"),
    ("今天晚间", 0, "晚"),
    ("今天深夜", 0, "深夜"),
    ("今天夜间", 0, "夜间"),
    ("今日凌晨", 0, "凌晨"),
    ("今日上午", 0, "上午"),
    ("今日下午", 0, "下午"),
    ("今日晚上", 0, "晚"),
    ("今日深夜", 0, "深夜"),
    ("今早", 0, "早上"),
    ("今晚", 0, "晚"),
    ("今夜", 0, "晚"),
    ("今天", 0, ""),
    ("今日", 0, ""),
    ("昨天凌晨", -1, "凌晨"),
    ("昨天清晨", -1, "清晨"),
    ("昨天早上", -1, "早上"),
    ("昨天上午", -1, "上午"),
    ("昨天中午", -1, "中午"),
    ("昨天下午", -1, "下午"),
    ("昨天傍晚", -1, "傍晚"),
    ("昨天晚上", -1, "晚"),
    ("昨天晚间", -1, "晚"),
    ("昨天深夜", -1, "深夜"),
    ("昨天夜间", -1, "夜间"),
    ("昨日凌晨", -1, "凌晨"),
    ("昨日上午", -1, "上午"),
    ("昨日下午", -1, "下午"),
    ("昨日晚上", -1, "晚"),
    ("昨日深夜", -1, "深夜"),
    ("昨早", -1, "早上"),
    ("昨晚", -1, "晚"),
    ("昨夜", -1, "晚"),
    ("昨天", -1, ""),
    ("昨日", -1, ""),
    ("前天早上", -2, "早上"),
    ("前天上午", -2, "上午"),
    ("前天中午", -2, "中午"),
    ("前天下午", -2, "下午"),
    ("前天晚上", -2, "晚"),
    ("前天深夜", -2, "深夜"),
    ("前晚", -2, "晚"),
    ("前天", -2, ""),
    ("前日", -2, ""),
    ("明天凌晨", 1, "凌晨"),
    ("明天早上", 1, "早上"),
    ("明天上午", 1, "上午"),
    ("明天中午", 1, "中午"),
    ("明天下午", 1, "下午"),
    ("明天傍晚", 1, "傍晚"),
    ("明天晚上", 1, "晚"),
    ("明天深夜", 1, "深夜"),
    ("明日上午", 1, "上午"),
    ("明日下午", 1, "下午"),
    ("明日晚上", 1, "晚"),
    ("明早", 1, "早上"),
    ("明晚", 1, "晚"),
    ("明天", 1, ""),
    ("明日", 1, ""),
    ("后天早上", 2, "早上"),
    ("后天上午", 2, "上午"),
    ("后天中午", 2, "中午"),
    ("后天下午", 2, "下午"),
    ("后天晚上", 2, "晚"),
    ("后天深夜", 2, "深夜"),
    ("后晚", 2, "晚"),
    ("后天", 2, ""),
    ("后日", 2, ""),
)
_REL_TOKEN_MAP: Dict[str, Tuple[int, str]] = {tok: (delta, suffix) for tok, delta, suffix in _REL_TOKEN_SPEC}
_REL_TOKEN_RE = re.compile(
    "|".join(re.escape(tok) for tok, _, _ in sorted(_REL_TOKEN_SPEC, key=lambda x: len(x[0]), reverse=True))
)


def parse_day_key(day_key: str) -> Optional[date]:
    """安全解析 ``YYYY-MM-DD`` 日期字符串，非法格式返回 ``None``。"""
    try:
        return date.fromisoformat((day_key or "").strip())
    except ValueError:
        return None


def compute_workday_date(
    timestamp_ms: int,
    *,
    day_rollover_hour: int = 4,
    timezone_offset_hours: int = 8,
) -> date:
    """按本地时区与作息切日小时计算时间戳归属的作息日期。"""
    tz = timezone(timedelta(hours=timezone_offset_hours))
    local_dt = datetime.fromtimestamp(timestamp_ms / 1000.0, tz=tz)
    return (local_dt - timedelta(hours=day_rollover_hour)).date()


def format_cn_date_label(
    day_key: str,
    *,
    include_year: bool = False,
    include_weekday: bool = False,
) -> str:
    """将 ``YYYY-MM-DD`` 渲染为直观中文日期（如 ``12月6日`` / ``2026年12月6日（周日）``）。"""
    d = parse_day_key(day_key)
    if d is None:
        return str(day_key or "").strip()
    base = f"{d.year}年{d.month}月{d.day}日" if include_year else f"{d.month}月{d.day}日"
    return f"{base}（{WEEKDAY_CN[d.weekday()]}）" if include_weekday else base


def relative_day_word(target_day: str, *, current_day: str) -> str:
    """在返回/投影瞬间计算目标作息日相对今天的口语距离词（不落库）。"""
    t = parse_day_key(target_day)
    c = parse_day_key(current_day)
    if t is None or c is None:
        return ""
    return {-2: "前天", -1: "昨天", 0: "今天", 1: "明天", 2: "后天"}.get((t - c).days, "")


def format_cn_date_with_rel(
    day_key: str,
    *,
    current_day: str,
    include_year: bool = False,
    include_weekday: bool = False,
) -> str:
    """渲染绝对日期并按当前作息日附带瞬时相对提示（如 ``12月6日（昨天）``）。"""
    t = parse_day_key(day_key)
    c = parse_day_key(current_day)
    if t is None:
        return str(day_key or "").strip()
    need_year = include_year or (c is not None and t.year != c.year)
    base = f"{t.year}年{t.month}月{t.day}日" if need_year else f"{t.month}月{t.day}日"
    tags: List[str] = []
    rel = relative_day_word(day_key, current_day=current_day)
    if rel:
        tags.append(rel)
    if include_weekday:
        tags.append(WEEKDAY_CN[t.weekday()])
    return f"{base}（{'·'.join(tags)}）" if tags else base


def format_local_datetime(ts_ms: int, *, timezone_offset_hours: int = 8) -> str:
    """将毫秒时间戳格式化为本地 ``YYYY-MM-DD HH:MM``。"""
    if ts_ms <= 0:
        return ""
    tz = timezone(timedelta(hours=timezone_offset_hours))
    return datetime.fromtimestamp(ts_ms / 1000.0, tz=tz).strftime("%Y-%m-%d %H:%M")


def format_local_hm(ts_ms: int, *, timezone_offset_hours: int = 8) -> str:
    """将毫秒时间戳格式化为本地 ``HH:MM``。"""
    if ts_ms <= 0:
        return ""
    tz = timezone(timedelta(hours=timezone_offset_hours))
    return datetime.fromtimestamp(ts_ms / 1000.0, tz=tz).strftime("%H:%M")


def format_duration_cn(duration_ms: int) -> str:
    """将毫秒时长格式化为自然的中文时长描述。"""
    if duration_ms <= 0:
        return "不足 1 分钟"
    total_minutes = int(round(duration_ms / 60_000.0))
    if total_minutes < 1:
        return "不足 1 分钟"
    hours, minutes = divmod(total_minutes, 60)
    if hours <= 0:
        return f"约 {minutes} 分钟"
    if minutes == 0:
        return f"约 {hours} 小时"
    return f"约 {hours} 小时 {minutes} 分钟"


def format_episode_time_span(
    started_at_ms: int,
    ended_at_ms: Optional[int],
    *,
    timezone_offset_hours: int = 8,
    include_date: bool = True,
) -> str:
    """格式化场次的绝对起止时间与时长（如 ``2026-12-06 22:41～次日 00:08（约 1 小时 27 分钟）``）。"""
    if started_at_ms <= 0:
        return ""
    tz = timezone(timedelta(hours=timezone_offset_hours))
    start_dt = datetime.fromtimestamp(started_at_ms / 1000.0, tz=tz)
    start_str = start_dt.strftime("%Y-%m-%d %H:%M") if include_date else start_dt.strftime("%H:%M")
    if ended_at_ms is None or ended_at_ms < started_at_ms:
        return f"{start_str} 起"
    end_dt = datetime.fromtimestamp(ended_at_ms / 1000.0, tz=tz)
    day_diff = (end_dt.date() - start_dt.date()).days
    if day_diff == 0:
        end_str = end_dt.strftime("%H:%M")
    elif day_diff == 1:
        end_str = f"次日 {end_dt.strftime('%H:%M')}"
    else:
        end_str = end_dt.strftime("%m-%d %H:%M")
    return f"{start_str}～{end_str}（{format_duration_cn(ended_at_ms - started_at_ms)}）"


def anchor_relative_time(
    text: str,
    *,
    anchor_day: str,
    preserve_quotes: bool = True,
) -> str:
    """将整理文本中的裸相对时间词锚定为基于 ``anchor_day`` 的绝对中文日期。

    触发条件：日内整理写回 ``daily_chronicles``、``life_arcs``、``persona_anchors``、``topic_seeds``
    及跨日汇总前统一调用，防止相对词跨天后发生语义漂移。
    执行顺序：按成对引号切分 -> 仅替换非引号段中的相对时间词 -> 去重相邻重复日期前缀。
    """
    raw = str(text or "")
    if not raw.strip():
        return raw
    base_date = parse_day_key(anchor_day)
    if base_date is None:
        return raw

    def _fmt_offset(delta_days: int) -> str:
        target = base_date + timedelta(days=delta_days)
        if target.year != base_date.year:
            return f"{target.year}年{target.month}月{target.day}日"
        return f"{target.month}月{target.day}日"

    def _replace_segment(seg: str) -> str:
        if not seg:
            return seg

        def _sub(match: re.Match[str]) -> str:
            token = match.group(0)
            delta, suffix = _REL_TOKEN_MAP[token]
            if _PRECEDED_BY_ABS_DATE_RE.search(seg[: match.start()]):
                return suffix
            return f"{_fmt_offset(delta)}{suffix}"

        return _DUP_DATE_RE.sub(r"\1", _REL_TOKEN_RE.sub(_sub, seg))

    if not preserve_quotes:
        return _replace_segment(raw)
    parts = _QUOTED_SPAN_RE.split(raw)
    return "".join(part if idx % 2 == 1 else _replace_segment(part) for idx, part in enumerate(parts))
