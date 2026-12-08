"""兴趣热度演化引擎、见闻排序与视角/信源口径格式化。

职责边界：
1. 兴趣热度演化（``InterestEngine``）：
   - 外部见闻接触（exposure）仅做温和热度累加，小道传闻（rumor）不参与反哺，运营屏蔽（muted）永不写入；
   - 仅当麦麦本人在发言中多次正向聊起（``positive_chat_count >= 3`` 且带本人原话、热度达标、无负向反感），
     才高阈值自动升格为稳定偏好（``promoted``），避免信息流噪音带偏人设；
   - 运营置顶（``pinned``）与屏蔽（``muted``）优先级最高，自动演化不得覆盖运营裁决。
2. 见闻选材排序（``rank_sightings_for_branch``）：
   - 结合新鲜度、事件日期临近度、麦麦兴趣热度、跨端新鲜感与信源可信度打分，
     并过滤命已屏蔽（``muted``）标签的条目。
3. 视角与信源标签格式化（``format_sighting_badge`` / ``format_sighting_perspective_hint``）：
   - 显式区分「外界资讯 / 群友近况 / 本人见闻」与「已证实 / 待定 / 传闻未证实」，
     从数据结构和提示词层面杜绝“知道外界活动 = 自己要参加或去过”的视角混淆。
"""

from __future__ import annotations

from datetime import date
import math
import sqlite3
from typing import Dict, List, Optional, Sequence, Tuple

from maigo.core.models import InterestProfileRow, TopicSeedRow
from maigo.core.time_anchor import format_cn_date_label, format_cn_date_with_rel
from maigo.runtime import ClockMs, now_ms
from maigo.storage.repos.interests import (
    VALID_INTEREST_CATEGORIES,
    InterestProfileRepo,
    normalize_interest_tag,
)

SCOPE_TYPE_LABELS: Dict[str, str] = {
    "world": "外界资讯",
    "peer": "群友近况",
    "self": "本人见闻",
}

EPISTEMIC_LABELS: Dict[str, str] = {
    "confirmed": "已证实",
    "tentative": "待定",
    "rumor": "传闻·未证实",
}

INTEREST_STATUS_LABELS: Dict[str, str] = {
    "pinned": "运营置顶",
    "promoted": "稳定偏好",
    "active": "活跃关注",
    "emerging": "萌芽中",
    "muted": "已屏蔽",
}

PLATFORM_LABELS: Dict[str, str] = {
    "bilibili": "B站",
    "x": "X",
    "telegram": "Telegram",
    "rss": "订阅源",
    "qq": "QQ群",
    "live": "直播间",
    "minecraft": "Minecraft",
    "daily": "日常浏览",
    "manual": "手动录入",
}

_NEGATIVE_SENTIMENT_KEYWORDS: tuple[str, ...] = (
    "不感兴趣",
    "没兴趣",
    "无感",
    "讨厌",
    "烦死了",
    "不想看",
    "不想聊",
    "太无聊",
    "避雷",
    "劝退",
    "拉黑",
)

# 兴趣热度半衰期（天）与各阶段门槛常数
_HEAT_HALF_LIFE_DAYS = 21.0
_DAY_MS = 24 * 3600 * 1000
_EXPOSURE_DELTA = 0.35
_POSITIVE_CHAT_DELTA = 1.35
_NEGATIVE_DELTA = 1.5
_ACTIVE_EXPOSURE_MIN_HEAT = 2.2
_ACTIVE_EXPOSURE_MIN_COUNT = 3
_ACTIVE_CHAT_MIN_HEAT = 1.4
_PROMOTE_MIN_CHATS = 3
_PROMOTE_MIN_HEAT = 4.0


def infer_sentiment_from_text(text: str) -> str:
    """根据麦麦的反应或原话粗判正负倾向（仅出现明确排斥/无感词时判负，避免误伤调侃）。"""
    clean = (text or "").strip()
    if not clean:
        return "positive"
    if any(kw in clean for kw in _NEGATIVE_SENTIMENT_KEYWORDS):
        return "negative"
    return "positive"


def format_platform_label(platform: str) -> str:
    """将标准平台标识转为可读中文名。"""
    clean = (platform or "").strip().lower()
    if not clean:
        return ""
    return PLATFORM_LABELS.get(clean, platform)


def format_sighting_event_date_label(
    topic: TopicSeedRow,
    *,
    current_day: str = "",
    include_weekday: bool = False,
) -> str:
    """格式化见闻自带的独立事件日期（如 ``2027年1月3日 晚间`` 或 ``12月8日（明天）``）。"""
    if not topic.event_date:
        return ""
    if current_day:
        start_label = format_cn_date_with_rel(
            topic.event_date,
            current_day=current_day,
            include_weekday=include_weekday,
        )
    else:
        start_label = format_cn_date_label(topic.event_date)
    if topic.event_end_date and topic.event_end_date != topic.event_date:
        end_label = format_cn_date_label(topic.event_end_date)
        span = f"{start_label}～{end_label}"
    else:
        span = start_label
    if topic.event_time_label.strip():
        return f"{span} {topic.event_time_label.strip()}"
    return span


def format_sighting_badge(topic: TopicSeedRow, *, current_day: str = "") -> str:
    """拼接简洁的视角、信源可信度、事件日期与来源平台标签，供召回与上下文清晰分栏。"""
    parts: List[str] = [SCOPE_TYPE_LABELS.get(topic.scope_type, "外界资讯")]
    if topic.scope_type != "self" or topic.epistemic != "confirmed":
        parts.append(EPISTEMIC_LABELS.get(topic.epistemic, topic.epistemic))
    date_label = format_sighting_event_date_label(topic, current_day=current_day)
    if date_label:
        parts.append(f"事件日 {date_label}")
    plat_label = format_platform_label(topic.source_platform)
    if plat_label:
        parts.append(f"来自{plat_label}")
    if topic.source_author.strip():
        parts.append(topic.source_author.strip())
    return " · ".join(parts)


def format_sighting_perspective_hint(topic: TopicSeedRow) -> str:
    """生成防串视角、防传谣、防串群的一句话边界提示。"""
    if topic.scope_type == "peer":
        if topic.epistemic == "tentative":
            return "他人近况且尚未确定，仅限原群知晓，聊及时保留“听你说可能…”口吻，切勿外传或当成自己的事"
        return "他人近况，仅限原群知晓，切勿跨群外传或说成自己的经历"
    if topic.epistemic == "rumor":
        return "小道消息/未证实传闻，聊时须带“刷到个瓜/听说还不保真”口吻，切勿当成官方事实播报"
    if topic.scope_type == "world":
        if topic.event_date:
            return "麦麦刷到/听说过的外界动态，并非麦麦本人的行程或参演安排，可自然聊起但不要说成自己要去或去过"
        return "麦麦刷到/听说过的外界资讯，可自然分享或评价，不要说成自己亲身参与过"
    return ""


def _decayed_heat(heat_score: float, *, last_ts_ms: int, now_ms_val: int) -> float:
    """按 21 天半衰期对历史兴趣热度做平滑时间衰减。"""
    if heat_score <= 0.0:
        return 0.0
    elapsed_days = max(0.0, (now_ms_val - last_ts_ms) / float(_DAY_MS))
    if elapsed_days <= 0.0:
        return heat_score
    return heat_score * math.exp(-math.log(2.0) * elapsed_days / _HEAT_HALF_LIFE_DAYS)


class InterestEngine:
    """兴趣热度渐进演化与多维见闻排序服务。"""

    def __init__(
        self,
        *,
        interests_repo: Optional[InterestProfileRepo] = None,
        clock_ms: ClockMs = now_ms,
    ) -> None:
        self._repo = interests_repo or InterestProfileRepo(clock_ms=clock_ms)
        self._clock_ms = clock_ms

    def record_exposure(
        self,
        conn: sqlite3.Connection,
        tags: Sequence[str],
        *,
        event_id: Optional[int] = None,
        epistemic: str = "confirmed",
        category: str = "general",
        now_ms_val: Optional[int] = None,
    ) -> List[InterestProfileRow]:
        """登记一次非传闻见闻的标签接触（温和升温，绝不单靠刷到就升格为稳定人设偏好）。"""
        # 小道传闻不反哺兴趣，避免吃瓜噪音污染麦麦长期关注方向
        if epistemic == "rumor" or not tags:
            return []
        now = int(self._clock_ms()) if now_ms_val is None else int(now_ms_val)
        clean_cat = category if category in VALID_INTEREST_CATEGORIES else "general"
        updated_rows: List[InterestProfileRow] = []
        seen: set[str] = set()

        for raw_tag in tags:
            norm = normalize_interest_tag(raw_tag)
            if not norm or norm in seen or len(norm) < 2:
                continue
            seen.add(norm)
            display = " ".join(str(raw_tag).strip().split())[:64] or norm
            existing = self._repo.get_by_tag(conn, norm)
            if existing is None:
                row = self._repo.create_or_update(
                    conn,
                    tag=norm,
                    display_name=display,
                    category=clean_cat,
                    heat_score=_EXPOSURE_DELTA,
                    exposure_count=1,
                    positive_chat_count=0,
                    negative_count=0,
                    status="emerging",
                    last_seen_ms=now,
                    evidence_event_ids=[event_id] if event_id is not None else [],
                )
                updated_rows.append(row)
                continue

            # 运营已屏蔽的方向永不自动回温
            if existing.status == "muted":
                continue

            base_heat = _decayed_heat(existing.heat_score, last_ts_ms=existing.last_seen_ms, now_ms_val=now)
            new_heat = min(10.0, base_heat + _EXPOSURE_DELTA)
            new_exp = existing.exposure_count + 1
            new_status = existing.status
            if existing.status == "emerging" and new_exp >= _ACTIVE_EXPOSURE_MIN_COUNT and new_heat >= _ACTIVE_EXPOSURE_MIN_HEAT:
                new_status = "active"
            ev_ids = list(existing.evidence_event_ids)
            if event_id is not None and event_id not in ev_ids:
                ev_ids.append(int(event_id))
            row = self._repo.create_or_update(
                conn,
                tag=norm,
                display_name=existing.display_name,
                category=existing.category if existing.category != "general" else clean_cat,
                heat_score=new_heat,
                exposure_count=new_exp,
                status=new_status,
                last_seen_ms=max(existing.last_seen_ms, now),
                evidence_event_ids=ev_ids,
            )
            updated_rows.append(row)
        return updated_rows

    def record_self_engagement(
        self,
        conn: sqlite3.Connection,
        tags: Sequence[str],
        *,
        sentiment: str = "positive",
        event_id: Optional[int] = None,
        has_self_verbatim: bool = False,
        category: str = "general",
        now_ms_val: Optional[int] = None,
    ) -> List[InterestProfileRow]:
        """登记麦麦本人聊起某主题后的正向/负向反馈，满足高阈值时缓慢升格为稳定偏好。"""
        if not tags:
            return []
        now = int(self._clock_ms()) if now_ms_val is None else int(now_ms_val)
        clean_cat = category if category in VALID_INTEREST_CATEGORIES else "general"
        is_neg = sentiment == "negative"
        updated_rows: List[InterestProfileRow] = []
        seen: set[str] = set()

        for raw_tag in tags:
            norm = normalize_interest_tag(raw_tag)
            if not norm or norm in seen or len(norm) < 2:
                continue
            seen.add(norm)
            display = " ".join(str(raw_tag).strip().split())[:64] or norm
            existing = self._repo.get_by_tag(conn, norm)
            if existing is None:
                if is_neg:
                    row = self._repo.create_or_update(
                        conn,
                        tag=norm,
                        display_name=display,
                        category=clean_cat,
                        heat_score=0.0,
                        exposure_count=1,
                        positive_chat_count=0,
                        negative_count=1,
                        status="emerging",
                        last_seen_ms=now,
                        last_chatted_ms=now,
                        evidence_event_ids=[event_id] if event_id is not None else [],
                    )
                else:
                    init_heat = _POSITIVE_CHAT_DELTA
                    row = self._repo.create_or_update(
                        conn,
                        tag=norm,
                        display_name=display,
                        category=clean_cat,
                        heat_score=init_heat,
                        exposure_count=1,
                        positive_chat_count=1,
                        negative_count=0,
                        status="active" if init_heat >= _ACTIVE_CHAT_MIN_HEAT else "emerging",
                        last_seen_ms=now,
                        last_chatted_ms=now,
                        evidence_event_ids=[event_id] if event_id is not None else [],
                    )
                updated_rows.append(row)
                continue

            if existing.status == "muted":
                continue

            ref_ts = max(existing.last_seen_ms, existing.last_chatted_ms or 0)
            base_heat = _decayed_heat(existing.heat_score, last_ts_ms=ref_ts, now_ms_val=now)
            ev_ids = list(existing.evidence_event_ids)
            if event_id is not None and event_id not in ev_ids:
                ev_ids.append(int(event_id))

            if is_neg:
                new_heat = max(0.0, base_heat - _NEGATIVE_DELTA)
                new_neg = existing.negative_count + 1
                new_pos = existing.positive_chat_count
                new_status = existing.status
                # 负向反馈可回落自动升格状态，但绝不覆盖运营手动 pinned
                if existing.status == "promoted":
                    new_status = "active" if new_heat >= _ACTIVE_CHAT_MIN_HEAT else "emerging"
                elif existing.status == "active" and new_heat < 0.8:
                    new_status = "emerging"
            else:
                new_heat = min(10.0, base_heat + _POSITIVE_CHAT_DELTA)
                new_pos = existing.positive_chat_count + 1
                new_neg = existing.negative_count
                new_status = existing.status
                if existing.status != "pinned":
                    if (
                        has_self_verbatim
                        and new_pos >= _PROMOTE_MIN_CHATS
                        and new_heat >= _PROMOTE_MIN_HEAT
                        and new_neg == 0
                    ):
                        new_status = "promoted"
                    elif existing.status == "emerging" and new_heat >= _ACTIVE_CHAT_MIN_HEAT:
                        new_status = "active"

            row = self._repo.create_or_update(
                conn,
                tag=norm,
                display_name=existing.display_name,
                category=existing.category if existing.category != "general" else clean_cat,
                heat_score=new_heat,
                positive_chat_count=new_pos,
                negative_count=new_neg,
                status=new_status,
                last_seen_ms=max(existing.last_seen_ms, now),
                last_chatted_ms=now,
                evidence_event_ids=ev_ids,
            )
            updated_rows.append(row)
        return updated_rows

    def rank_sightings_for_branch(
        self,
        conn: sqlite3.Connection,
        topics: Sequence[TopicSeedRow],
        *,
        target_branch: str,
        current_day: str,
        now_ms_val: Optional[int] = None,
        limit: int = 6,
    ) -> List[TopicSeedRow]:
        """综合新鲜度、事件临近度、兴趣热度与跨端新鲜感排序候选见闻，并剔除命中已屏蔽标签的条目。"""
        if not topics:
            return []
        now = int(self._clock_ms()) if now_ms_val is None else int(now_ms_val)
        profiles = self._repo.list_all(conn, limit=300)
        by_tag: Dict[str, InterestProfileRow] = {p.tag: p for p in profiles}
        muted_tags = {p.tag for p in profiles if p.status == "muted"}

        cur_date: Optional[date] = None
        if current_day:
            try:
                cur_date = date.fromisoformat(current_day)
            except ValueError:
                cur_date = None

        scored: List[Tuple[float, int, TopicSeedRow]] = []
        clean_branch = (target_branch or "").strip().lower()
        for topic in topics:
            # 命中任一运营屏蔽标签或正文包含已屏蔽关键词时，不主动推给模型去聊
            topic_norm_tags = [normalize_interest_tag(t) for t in topic.tags]
            if any(nt in muted_tags for nt in topic_norm_tags if nt):
                continue
            haystack = f"{topic.title} {topic.summary}".lower()
            if any(len(mt) >= 2 and mt in haystack for mt in muted_tags):
                continue

            # 1. 新鲜度得分（72 小时平滑衰减，保留基础下限）
            age_hours = max(0.0, (now - topic.created_at_ms) / 3_600_000.0)
            freshness = math.exp(-age_hours / 72.0)

            # 2. 事件日期临近度加权：当天/次日强浮出，群友昨日事项触发自然回访关心
            proximity = 0.0
            if cur_date is not None and topic.event_date:
                try:
                    ev_d = date.fromisoformat(topic.event_date)
                    delta = (ev_d - cur_date).days
                    if 0 <= delta <= 1:
                        proximity = 2.2
                    elif 2 <= delta <= 3:
                        proximity = 1.5
                    elif 4 <= delta <= 7:
                        proximity = 0.9
                    elif 8 <= delta <= 14:
                        proximity = 0.4
                    elif delta == -1 and topic.scope_type == "peer":
                        proximity = 1.4
                except ValueError:
                    pass

            # 3. 兴趣亲和加权：运营置顶 > 高阈值稳定偏好 > 活跃关注
            affinity = 0.0
            for nt in topic_norm_tags:
                prof = by_tag.get(nt)
                if prof is None:
                    continue
                if prof.status == "pinned":
                    affinity = max(affinity, 1.8)
                elif prof.status == "promoted":
                    affinity = max(affinity, 1.3)
                elif prof.status == "active":
                    affinity = max(affinity, min(0.95, 0.35 + prof.heat_score * 0.1))
                elif prof.status == "emerging":
                    affinity = max(affinity, 0.15)
            if affinity == 0.0:
                # 未显式打 tag 的存量见闻，也允许按置顶/稳定偏好词命中获得轻微加权
                for prof in profiles:
                    if prof.status in ("pinned", "promoted") and len(prof.tag) >= 2 and prof.tag in haystack:
                        affinity = max(affinity, 1.2 if prof.status == "pinned" else 0.8)

            # 4. 跨端搬运新鲜感与信源阻尼
            cross_bonus = 0.0
            if topic.scope_type == "world" and clean_branch and topic.source_branch.strip().lower() != clean_branch:
                cross_bonus = 0.35
            if topic.consumed_branches:
                cross_bonus -= 0.15
            epistemic_adj = -0.4 if topic.epistemic == "rumor" else (0.15 if topic.epistemic == "confirmed" else 0.0)

            total = freshness + proximity + affinity + cross_bonus + epistemic_adj
            scored.append((total, topic.updated_at_ms, topic))

        scored.sort(key=lambda item: (item[0], item[1]), reverse=True)
        return [item[2] for item in scored[: max(1, int(limit))]]
