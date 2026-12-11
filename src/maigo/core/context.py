"""上下文视图投影器与跨端回忆检索服务。

职责边界：
1. 稳定背景 ``stable_brief``：只含昨日摘要 + 今日已封存时段 + 生效中的观点与约定，绝不含跳动的相对时间词，
   在未发生跨段封存或约定变动时逐字节一致，配套 ``brief_etag`` 保住接入端前缀缓存；
2. 实时动态 ``live_context``：当前跨端活动状态（如正在开播、近期刚下播）+ 当前未封存时段的实时进展；
3. 待聊话题消费附注：若某条待聊话题已在其他分支聊过（如 ``maibot``），投影给新分支时自动附带自然过渡注记。
"""

from __future__ import annotations

from datetime import date, timedelta
import hashlib
import re
import sqlite3
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, List, Optional, Sequence, Tuple

from maigo.core.digest_rules import (
    compute_day_and_slot,
    humanize_arc_title,
    is_hollow_interaction,
    normalize_yesterday_carry_text,
    slot_rank,
    strip_leading_time_slot_prefix,
)
from maigo.core.identity import ActorCardProjection, IdentityService, PersonDirectoryEntry
from maigo.core.interests import (
    InterestEngine,
    format_sighting_perspective_hint,
)
from maigo.core.board import (
    BOARD_UNREAD_LIMIT,
    BoardMessageProjection,
    render_live_lines,
    to_projection,
)
from maigo.core.content_guard import check_qq_board_share, is_safe_for_qq_projection
from maigo.core.models import (
    BoardMessageRow,
    CheckoutSessionRow,
    DailyChronicleRow,
    EpisodeRow,
    ExperienceEventRow,
    InterestProfileRow,
    LifeArcRow,
    PersonaAnchorRow,
    ScheduleOccurrence,
    SessionSignalRow,
    TopicSeedRow,
)
from maigo.core.privacy import (
    allowed_visibilities,
    branch_label,
    describe_visibility_scope,
    normalize_visibility,
    sanitize_for_model,
)
from maigo.core.schedule import (
    expand_upcoming_for_context,
    format_cn_date,
    format_time_label,
    render_schedule_brief_section,
)
from maigo.core.time_anchor import (
    SLOT_BASE_LABELS,
    WEEKDAY_CN,
    format_cn_date_label,
    format_cn_date_with_rel,
    format_episode_time_span,
    format_local_hm,
)
from maigo.runtime import ClockMs, now_ms
from maigo.storage.db import MaiGODatabase
from maigo.storage.repos import (
    BoardRepo,
    DailyChronicleRepo,
    EpisodeRepo,
    ExperienceEventRepo,
    InterestProfileRepo,
    LifeArcRepo,
    PersonaAnchorRepo,
    PersonRepo,
    ScheduleRepo,
    SessionRepo,
    SessionSignalRepo,
    TopicSeedRepo,
)

if TYPE_CHECKING:
    from maigo.core.recall import HybridRecallService, RecallResult


@dataclass(frozen=True)
class TopicProjection:
    """投影给接入端的见闻与待聊话题条目（含视角、信源可信度、事件日期与消费轨迹附注）。"""

    id: int
    title: str
    summary: str
    reaction: str
    source_branch: str
    consumed_branches: List[str]
    transition_hint: str
    scope_type: str = "world"
    epistemic: str = "confirmed"
    event_date: Optional[str] = None
    event_end_date: Optional[str] = None
    event_time_label: str = ""
    origin_scope: str = ""
    source_platform: str = ""
    source_url: str = ""
    source_author: str = ""
    tags: List[str] = field(default_factory=list)
    cross_branch_allowed: bool = True
    perspective_hint: str = ""


@dataclass(frozen=True)
class AnchorProjection:
    """投影给接入端的脱敏立场或承诺条目。"""

    id: int
    anchor_type: str
    content: str
    status: str
    source_branch: str
    save_id: Optional[str]
    target_person_id: Optional[int] = None
    target_person_name: str = ""


@dataclass(frozen=True)
class ScheduleProjection:
    """投影给接入端的脱敏日程安排条目（用于回复器精简注入与结构化消费）。"""

    item_id: int
    date_key: str
    date_label: str
    time_label: str
    category: str
    certainty: str
    title: str
    notes: str
    is_pinned_preview: bool = False


@dataclass(frozen=True)
class ContextProjection:
    """统一上下文投影结果（供流式视图与签出视图复用）。"""

    brief_etag: str
    stable_brief: Optional[str]
    stable_unchanged: bool
    live_context: str
    actor_cards: List[ActorCardProjection]
    fresh_topics: List[TopicProjection]
    open_promises: List[AnchorProjection]
    active_sessions: List[CheckoutSessionRow]
    # 进行中的非直播游戏游玩场次（如 Maicraft 服务端角色在线），与正式直播 active_sessions 严格分流
    active_game_sessions: List[CheckoutSessionRow] = field(default_factory=list)
    save_brief: str = ""
    person_directory: List[PersonDirectoryEntry] = field(default_factory=list)
    pending_outbound_signals: List[SessionSignalRow] = field(default_factory=list)
    # 提及请求方、它还没读的留言；只是读取，真正记成已读由调用它的路由决定
    board_messages: List[BoardMessageProjection] = field(default_factory=list)
    # 近期窗口内及远期预告的脱敏日程实例（与稳定背景中的排期段严格同源）
    upcoming_schedule: List[ScheduleProjection] = field(default_factory=list)
    schedule_window_start: str = ""
    schedule_window_end: str = ""


_THIRD_PERSON_LEAD_RE = re.compile(r"^(?:这|本)场直播中?[，,、\s]*主播")
_THIRD_PERSON_HOST_RE = re.compile(r"(?:这|本)场直播(?:里|中)?的主播")
_THIRD_PERSON_PRONOUN_RE = re.compile(r"(?<![其另])她")


def _to_first_person_recap(text: str) -> str:
    """将结场客观第三人称直播概览改写为第一人称自述，避免群聊模型把“主播/她”误认成他人。"""
    clean = str(text or "").strip()
    if not clean:
        return ""
    # 先替换句首“这场直播中，主播”与“这场直播的主播”，再收敛其余“主播”和第三人称“她”
    clean = _THIRD_PERSON_LEAD_RE.sub("刚才直播里我", clean)
    clean = _THIRD_PERSON_HOST_RE.sub("刚才直播里的我", clean)
    clean = clean.replace("主播", "我")
    clean = _THIRD_PERSON_PRONOUN_RE.sub("我", clean)
    return clean.replace("我我", "我")


def _topic_transition_hint(consumed_branches: Sequence[str], target_branch: str) -> str:
    """当某条待聊话题已在其他分支聊过时，生成供大模型自然过渡的消费注记。"""
    others = [branch_label(b) for b in consumed_branches if b and b != target_branch]
    if not others:
        return ""
    joined = "、".join(dict.fromkeys(others))
    target_label = branch_label(target_branch)
    return f"今天已经在{joined}提过一嘴，{target_label}这边还没细聊"


def _chronicle_body_for_visibility(row: DailyChronicleRow, target_visibility: str) -> str:
    level = normalize_visibility(target_visibility, default="public")
    if level == "public":
        return row.public_body.strip()
    if level == "group":
        return row.group_body.strip()
    return row.body.strip()


class ViewProjector:
    """按目标分支、可见性与在场人物构建脱敏记忆投影。"""

    def __init__(
        self,
        db: MaiGODatabase,
        *,
        identity: IdentityService,
        day_rollover_hour: int = 4,
        timezone_offset_hours: int = 8,
        recent_window_ms: int = 1_800_000,
        clock_ms: ClockMs = now_ms,
        retrieval: HybridRecallService,
        wake_hint_enabled: bool = True,
    ) -> None:
        self._db = db
        self._identity = identity
        self._rollover_hour = day_rollover_hour
        self._tz_offset = timezone_offset_hours
        self._recent_window_ms = recent_window_ms
        self._clock_ms = clock_ms
        self._retrieval = retrieval
        self._wake_hint_enabled = wake_hint_enabled
        self._chronicle = DailyChronicleRepo(clock_ms=clock_ms)
        self._anchors = PersonaAnchorRepo(clock_ms=clock_ms)
        self._topics = TopicSeedRepo(clock_ms=clock_ms)
        self._interests = InterestProfileRepo(clock_ms=clock_ms)
        self._interest_engine = InterestEngine(interests_repo=self._interests, clock_ms=clock_ms)
        self._events = ExperienceEventRepo(clock_ms=clock_ms)
        self._persons = PersonRepo(clock_ms=clock_ms)
        self._sessions = SessionRepo(clock_ms=clock_ms)
        self._signals = SessionSignalRepo(clock_ms=clock_ms)
        self._arcs = LifeArcRepo(clock_ms=clock_ms)
        self._episodes = EpisodeRepo(clock_ms=clock_ms)
        self._board = BoardRepo(clock_ms=clock_ms)
        self._schedule = ScheduleRepo(clock_ms=clock_ms)

    async def build_context(
        self,
        *,
        branch_id: str,
        target_visibility: str = "public",
        save_id: Optional[str] = None,
        active_actors: Sequence[Tuple[str, str]] = (),
        if_brief_etag: Optional[str] = None,
        include_topics: bool = True,
        include_directory: bool = False,
        topic_limit: int = 6,
        context_scope: str = "",
    ) -> ContextProjection:
        """为流式分支或场次签出分支渲染稳定背景与实时动态。"""
        vis_level = normalize_visibility(target_visibility, default="public")
        vis_allowed = allowed_visibilities(vis_level)
        now = int(self._clock_ms())
        current_day, current_slot = compute_day_and_slot(
            now, day_rollover_hour=self._rollover_hour, timezone_offset_hours=self._tz_offset
        )

        def _op(conn: sqlite3.Connection) -> ContextProjection:
            all_ext_ids = [item.external_id for item in self._persons.list_all_identities(conn)]

            # 1. 稳定背景组装：近期持续主线 + 昨日摘要 + 今日已封存时段 + 固定作息留白 + 生效中的观点与约定
            all_today = self._chronicle.list_by_day(conn, day_key=current_day)
            sealed_rows = [row for row in all_today if row.status == "sealed"]
            arcs = self._arcs.list_arcs(conn, statuses=["active"], visibilities=vis_allowed, save_id=save_id, limit=3)
            stances = self._anchors.list_anchors(
                conn, anchor_type="stance", statuses=["active"], visibilities=vis_allowed, save_id=save_id, limit=12
            )
            is_chat_only_branch = branch_id.strip().lower() == "maibot" and not (save_id or "").strip()
            promises = self._anchors.list_anchors(
                conn,
                anchor_type="promise",
                statuses=["open"],
                visibilities=vis_allowed,
                save_id=save_id,
                limit=32 if is_chat_only_branch else 12,
            )
            stable_interests = self._interests.list_stable_for_brief(conn, limit=10)
            # 拉取当前场合可见的近期排期与远期预告（按当前作息日展开，同日无增改时稳定背景逐字节一致）
            schedule_items = self._schedule.list_items(
                conn, statuses=("planned",), visibilities=vis_allowed, limit=200
            )
            schedule_excs = (
                self._schedule.list_exceptions(conn, item_ids=[item.id for item in schedule_items])
                if schedule_items
                else []
            )
            sched_start, sched_end, upcoming_occs = expand_upcoming_for_context(
                schedule_items,
                schedule_excs,
                current_day=current_day,
            )
            wake_hint = self._build_morning_wake_hint(
                conn,
                current_day=current_day,
                current_slot=current_slot,
                all_today=all_today,
                target_visibility=vis_level,
            )
            recent_episodes = self._collect_recent_episodes(
                conn,
                current_day=current_day,
                vis_allowed=vis_allowed,
            )
            # 纯群聊分支不把个人约定全局摊进系统提示词，避免对着全群循环惦记某一个人的事
            stable_text = self._render_stable_brief(
                current_day=current_day,
                arcs=arcs,
                sealed_rows=sealed_rows,
                recent_episodes=recent_episodes,
                wake_hint=wake_hint,
                stances=stances,
                promises=promises,
                include_promises=not is_chat_only_branch,
                stable_interests=stable_interests,
                upcoming_schedule=upcoming_occs,
                schedule_window_start=sched_start,
                schedule_window_end=sched_end,
                target_visibility=vis_level,
                known_external_ids=all_ext_ids,
            )
            etag = hashlib.sha256(stable_text.encode("utf-8")).hexdigest()[:16]
            unchanged = bool(if_brief_etag and if_brief_etag.strip() == etag)

            # 2. 实时动态组装：在线正式直播状态、在线非直播游戏状态、4 小时内刚下播余温与当前未封存窗口近期动态
            active_sessions = self._sessions.list_active_checkouts(conn)
            active_game_sessions = self._sessions.list_active_game_sessions(
                conn,
                stale_before_ms=now - 5 * 60 * 1000,
            )
            just_ended: List[Tuple[CheckoutSessionRow, Optional[EpisodeRow]]] = []
            if not any(s.branch_id != branch_id for s in active_sessions):
                recent_cutoff = now - 4 * 3600 * 1000
                for sess in self._sessions.list_recent_checkouts(conn, limit=5):
                    if sess.active or sess.branch_id == branch_id:
                        continue
                    if sess.ended_at_ms is not None and sess.ended_at_ms >= recent_cutoff:
                        ep = self._episodes.get_by_external(
                            conn, branch_id=sess.branch_id, external_episode_id=sess.external_session_id
                        )
                        just_ended.append((sess, ep))
                        break
            open_rows = self._chronicle.list_by_day(conn, day_key=current_day, status="open")
            recent_events = self._events.list_recent(
                conn,
                since_ms=now - self._recent_window_ms,
                visibilities=vis_allowed,
                limit=15,
            )
            # 拉取活跃场次下可见的实时托付事项（严格按 vis_allowed 隔离 private，避免私聊事项泄露到群聊/公开场合）
            session_signals_map: dict[str, List[SessionSignalRow]] = {}
            for sess in active_sessions:
                sigs = self._signals.list_signals(
                    conn,
                    checkout_id=sess.checkout_id,
                    direction="to_live",
                    visibilities=vis_allowed,
                    limit=12,
                )
                if sigs:
                    session_signals_map[sess.checkout_id] = sigs[-8:]
            pending_outbound = self._signals.list_pending_outbound(conn, branch_id=branch_id, limit=15)
            # 提及请求方的留言同样按它的目标场合过滤：私聊场合的留言不进公开的端。
            # 提及时端标识统一存成小写，这里也照样归一，大小写不同的写法才对得上
            board_rows = self._board.list_unread_for_branch(
                conn,
                target_branch=branch_id.strip().lower(),
                visibilities=vis_allowed,
                limit=BOARD_UNREAD_LIMIT,
            )
            is_qq_branch = branch_id.strip().lower() == "maibot"
            if is_qq_branch and board_rows:
                # 出口二次兜底：拦截历史残留或外部直接写库的高风险外网源与搞笑水视频留言，绝不送往 QQ 端
                board_rows = [
                    row
                    for row in board_rows
                    if check_qq_board_share(
                        source_branch=row.source_branch,
                        summary=row.summary,
                        reaction=row.reaction,
                        links=[(m.url, m.title) for m in row.materials if m.kind == "link"],
                    ).allowed
                ]
            live_text = self._render_live_context(
                current_day=current_day,
                branch_id=branch_id,
                active_sessions=active_sessions,
                active_game_sessions=active_game_sessions,
                just_ended=just_ended,
                open_rows=open_rows,
                recent_events=recent_events,
                session_signals_map=session_signals_map,
                board_messages=board_rows,
                target_visibility=vis_level,
                known_external_ids=all_ext_ids,
                now_ms=now,
            )

            # 3. 在场人物摘要与全量目录（已脱敏、已排除遗忘名单）
            actor_cards = (
                self._identity.build_actor_cards_sync(conn, actors=active_actors, target_visibility=vis_level)
                if active_actors
                else []
            )
            directory = (
                self._identity.build_person_directory_sync(conn, target_visibility=vis_level)
                if include_directory
                else []
            )

            # 4. 见闻与待聊话题列表（结合新鲜度、事件临近度与兴趣热度排序，严格执行原群与传闻护栏）
            topics_proj: List[TopicProjection] = []
            if include_topics:
                raw_topics = self._topics.list_available_for_branch(
                    conn,
                    branch_id=branch_id,
                    visibilities=vis_allowed,
                    now_override_ms=now,
                    limit=max(topic_limit * 4, 24),
                    target_visibility=vis_level,
                    context_scope=context_scope,
                    strict_scope=bool(context_scope.strip()),
                    current_day=current_day,
                )
                ranked_topics = self._interest_engine.rank_sightings_for_branch(
                    conn,
                    raw_topics,
                    target_branch=branch_id,
                    current_day=current_day,
                    now_ms_val=now,
                    limit=topic_limit,
                )
                if is_qq_branch:
                    ranked_topics = [
                        item
                        for item in ranked_topics
                        if is_safe_for_qq_projection(
                            title=item.title,
                            summary=item.summary,
                            reaction=item.reaction,
                            source_url=item.source_url,
                        )
                    ]
                for item in ranked_topics:
                    topics_proj.append(self._to_topic_projection(item, branch_id=branch_id, all_ext_ids=all_ext_ids))

            active_person_ids = (
                self._identity.resolve_active_person_ids_sync(conn, active_actors)
                if active_actors
                else set()
            )
            person_names = self._identity.person_name_map_sync(conn)
            # 纯群聊分支仅向当前在场当事人投放绑定于其本人名下的约定，其余人不在场时自动保持沉默
            visible_promises = (
                [
                    p
                    for p in promises
                    if p.target_person_id is not None and p.target_person_id in active_person_ids
                ][:12]
                if is_chat_only_branch
                else promises
            )
            promise_projs = [
                AnchorProjection(
                    id=p.id,
                    anchor_type=p.anchor_type,
                    content=sanitize_for_model(p.content, all_ext_ids),
                    status=p.status,
                    source_branch=p.branch_id,
                    save_id=p.save_id,
                    target_person_id=p.target_person_id,
                    target_person_name=(
                        sanitize_for_model(person_names.get(p.target_person_id, ""), all_ext_ids)
                        if p.target_person_id is not None
                        else ""
                    ),
                )
                for p in visible_promises
            ]

            save_brief = ""
            if save_id:
                save_row = self._sessions.get_save_state(conn, save_id)
                if save_row is not None and save_row.summary:
                    clean_save = sanitize_for_model(save_row.summary, all_ext_ids)
                    src_label = branch_label(save_row.last_branch_id) if save_row.last_branch_id else "此前"
                    save_brief = f"当前存档最近记录（来自{src_label}）：{clean_save}"

            schedule_projs = [
                ScheduleProjection(
                    item_id=occ.item_id,
                    date_key=occ.date_key,
                    date_label=format_cn_date(occ.date_key),
                    time_label=format_time_label(occ.time_mode, occ.slot_key, occ.start_time, occ.end_time),
                    category=occ.category,
                    certainty=occ.certainty,
                    title=sanitize_for_model(occ.title, all_ext_ids),
                    notes=sanitize_for_model(occ.notes, all_ext_ids),
                    is_pinned_preview=occ.is_pinned_preview,
                )
                for occ in upcoming_occs[:20]
            ]

            return ContextProjection(
                brief_etag=etag,
                stable_brief=None if unchanged else stable_text,
                stable_unchanged=unchanged,
                live_context=live_text,
                actor_cards=actor_cards,
                fresh_topics=topics_proj,
                open_promises=promise_projs,
                active_sessions=active_sessions,
                active_game_sessions=active_game_sessions,
                save_brief=save_brief,
                person_directory=directory,
                pending_outbound_signals=pending_outbound,
                board_messages=[to_projection(row, all_ext_ids) for row in board_rows],
                upcoming_schedule=schedule_projs,
                schedule_window_start=sched_start,
                schedule_window_end=sched_end,
            )

        return await self._db.run(_op)

    def _collect_recent_episodes(
        self,
        conn: sqlite3.Connection,
        *,
        current_day: str,
        vis_allowed: Sequence[str],
    ) -> List[Tuple[str, EpisodeRow]]:
        """筛选前一日与当日已结束且非空壳的客观场次，为稳定背景提供精确起止时刻与时长。"""
        try:
            cur_d = date.fromisoformat(current_day)
            prev_day = (cur_d - timedelta(days=1)).isoformat()
        except ValueError:
            prev_day = ""
        target_days = {d for d in (prev_day, current_day) if d}
        rows = self._episodes.list_recent_episodes(conn, visibilities=vis_allowed, limit=8)
        picked: List[Tuple[str, EpisodeRow]] = []
        for ep in rows:
            if ep.ended_at_ms is None:
                continue
            # 跳过无概览且不足 2 分钟的测试闪断场次，保留真实有效场次
            if not ep.overview.strip() and (ep.ended_at_ms - ep.started_at_ms) < 120_000:
                continue
            ep_day, _ = compute_day_and_slot(
                ep.started_at_ms,
                day_rollover_hour=self._rollover_hour,
                timezone_offset_hours=self._tz_offset,
            )
            if ep_day in target_days:
                picked.append((ep_day, ep))
        picked.sort(key=lambda item: item[1].started_at_ms)
        return picked[-3:]

    def _build_morning_wake_hint(
        self,
        conn: sqlite3.Connection,
        *,
        current_day: str,
        current_slot: str,
        all_today: Sequence[DailyChronicleRow],
        target_visibility: str,
    ) -> str:
        """若今日已有其它生活记录但上午完全空白且已过中午，结合前一日深夜是否收工较晚补充绝对日期留白。"""
        if not self._wake_hint_enabled or slot_rank(current_slot) < slot_rank("afternoon"):
            return ""
        has_morning = any(
            r.slot_key == "morning" and bool(_chronicle_body_for_visibility(r, target_visibility)) for r in all_today
        )
        if has_morning:
            return ""
        has_any_history = bool(all_today)
        prev_days = [d for d in self._chronicle.list_recent_days(conn, limit_days=3) if d < current_day]
        late_yesterday = False
        late_day_label = ""
        if prev_days:
            has_any_history = True
            late_row = self._chronicle.get_slot(conn, day_key=prev_days[0], slot_key="late_night")
            if late_row is not None and bool(_chronicle_body_for_visibility(late_row, target_visibility)):
                late_yesterday = True
                late_day_label = format_cn_date_label(prev_days[0])
        if not has_any_history:
            return ""
        cur_cn = format_cn_date_label(current_day)
        if late_yesterday:
            return f"{late_day_label}深夜收工较晚，{cur_cn}上午一直在补觉休息"
        return f"{cur_cn}上午宅家摸鱼休息，没有在外头冒泡"

    def _render_stable_brief(
        self,
        *,
        current_day: str,
        arcs: Sequence[LifeArcRow],
        sealed_rows: Sequence[DailyChronicleRow],
        recent_episodes: Sequence[Tuple[str, EpisodeRow]],
        wake_hint: str,
        stances: Sequence[PersonaAnchorRow],
        promises: Sequence[PersonaAnchorRow],
        include_promises: bool = True,
        stable_interests: Sequence[InterestProfileRow] = (),
        upcoming_schedule: Sequence[ScheduleOccurrence],
        schedule_window_start: str,
        schedule_window_end: str,
        target_visibility: str,
        known_external_ids: Sequence[str],
    ) -> str:
        """渲染以绝对日期为骨架的稳定背景（同作息日内逐字节一致，保住接入端前缀缓存）。"""
        sections: List[str] = []
        try:
            cur_date = date.fromisoformat(current_day)
            weekday_cn = WEEKDAY_CN[cur_date.weekday()]
            prev_day = (cur_date - timedelta(days=1)).isoformat()
            sections.append(f"【当前日期基准】{current_day}（{weekday_cn}）")
        except ValueError:
            prev_day = ""
            if current_day:
                sections.append(f"【当前日期基准】{current_day}")

        cur_cn = format_cn_date_label(current_day)
        prev_cn = format_cn_date_label(prev_day) if prev_day else ""

        if arcs:
            arc_lines: List[str] = []
            for arc in arcs:
                raw_sum = (arc.public_summary or arc.summary) if target_visibility == "public" else arc.summary
                clean_sum = sanitize_for_model(raw_sum, known_external_ids)
                clean_title = humanize_arc_title(
                    sanitize_for_model(arc.title, known_external_ids),
                    save_id=arc.save_id,
                    summary=clean_sum,
                )
                mood = f"（状态：{arc.mood_hint}）" if arc.mood_hint else ""
                arc_lines.append(f"- {clean_title}{mood}：{clean_sum}")
            sections.append("【近期一直在忙的主线】\n" + "\n".join(arc_lines))

        chronicle_lines: List[str] = []
        if wake_hint:
            chronicle_lines.append(f"- {cur_cn}（今天）上午：{wake_hint}")
        for ep_day, ep in recent_episodes:
            span = format_episode_time_span(
                ep.started_at_ms,
                ep.ended_at_ms,
                timezone_offset_hours=self._tz_offset,
            )
            day_tag = format_cn_date_with_rel(ep_day, current_day=current_day)
            if ep.kind == "live":
                ep_title = sanitize_for_model(ep.title or ep.external_episode_id, known_external_ids)
                chronicle_lines.append(f"- {day_tag}直播场次《{ep_title}》：{span}")
            elif ep.kind == "game":
                # 服务端离线游玩场次按游戏口径渲染，缺标题时回落到来源端名而非原始 UUID
                ep_label = (
                    sanitize_for_model(ep.title, known_external_ids)
                    if ep.title.strip()
                    else branch_label(ep.branch_id)
                )
                chronicle_lines.append(f"- {day_tag}游戏游玩（{ep_label}）：{span}")
            else:
                ep_label = (
                    sanitize_for_model(ep.title, known_external_ids)
                    if ep.title.strip()
                    else branch_label(ep.branch_id)
                )
                chronicle_lines.append(f"- {day_tag}活动场次（{ep_label}）：{span}")
        for row in sealed_rows:
            body = _chronicle_body_for_visibility(row, target_visibility)
            if not body:
                continue
            clean_body = sanitize_for_model(body, known_external_ids)
            if row.slot_key == "yesterday_carry":
                clean_body = normalize_yesterday_carry_text(clean_body)
                label = f"{prev_cn}（昨日摘要）" if prev_cn else "昨日摘要"
            else:
                clean_body = strip_leading_time_slot_prefix(clean_body)
                slot_base = SLOT_BASE_LABELS.get(row.slot_key, row.slot_key)
                label = f"{cur_cn}（今天）{slot_base}" if cur_cn else slot_base
            mood_part = f"（状态：{row.mood_tag}）" if row.mood_tag and row.slot_key != "yesterday_carry" else ""
            thread_part = (
                f"；待续：{sanitize_for_model(row.unfinished_thread, known_external_ids)}"
                if row.unfinished_thread and row.slot_key != "yesterday_carry"
                else ""
            )
            chronicle_lines.append(f"- {label}{mood_part}：{clean_body}{thread_part}")
        if chronicle_lines:
            sections.append("【麦麦今天的经历】\n" + "\n".join(chronicle_lines))

        if stances:
            stance_lines = [
                f"- {sanitize_for_model(item.content, known_external_ids)}（来自{branch_label(item.branch_id)}）"
                for item in stances
            ]
            sections.append("【近期观点与偏好】\n" + "\n".join(stance_lines))

        if include_promises and promises:
            promise_lines = [
                f"- [约#{item.id}] {sanitize_for_model(item.content, known_external_ids)}"
                f"（在{branch_label(item.branch_id)}答应）"
                for item in promises
            ]
            sections.append("【跨端还惦记的约定】\n" + "\n".join(promise_lines))

        # 仅写入运营置顶或高阈值稳定偏好，不含跳动浮点热度，保住稳定背景逐字节一致
        if stable_interests:
            names = [sanitize_for_model(item.display_name, known_external_ids) for item in stable_interests]
            clean_names = [n for n in names if n]
            if clean_names:
                sections.append(
                    "【近期关注与兴趣方向】\n"
                    f"- 平时比较留意的方向：{'、'.join(clean_names)}（刷到或聊起相关话题时更容易有感而发）"
                )

        # 无论窗口内有无排期都输出显式排期段，明确区分已定档与尚未排定
        if schedule_window_start and schedule_window_end:
            sections.append(
                render_schedule_brief_section(
                    upcoming_schedule,
                    window_start=schedule_window_start,
                    window_end=schedule_window_end,
                    known_external_ids=known_external_ids,
                )
            )

        return "\n\n".join(sections)

    def _render_live_context(
        self,
        *,
        current_day: str,
        branch_id: str,
        active_sessions: Sequence[CheckoutSessionRow],
        active_game_sessions: Sequence[CheckoutSessionRow] = (),
        just_ended: Sequence[Tuple[CheckoutSessionRow, Optional[EpisodeRow]]] = (),
        open_rows: Sequence[DailyChronicleRow],
        recent_events: Sequence[ExperienceEventRow],
        session_signals_map: Optional[dict[str, List[SessionSignalRow]]] = None,
        board_messages: Sequence[BoardMessageRow] = (),
        target_visibility: str,
        known_external_ids: Sequence[str],
        now_ms: int = 0,
    ) -> str:
        """渲染面向请求尾部的实时动态（含在播态与实时游戏近况、待办回执、提及本端的留言、刚下播态与高信号近期事件）。"""
        parts: List[str] = []
        sig_map = session_signals_map or {}
        status_labels = {
            "pending": "待处理",
            "delivered": "已收到待动手",
            "accepted": "正在去办",
            "done": "已完成",
            "deferred": "暂缓",
            "expired": "已延至下场",
        }

        other_active = [s for s in active_sessions if s.branch_id != branch_id]
        own_active = [s for s in active_sessions if s.branch_id == branch_id]
        if other_active:
            for sess in other_active:
                plat = sess.platform or "直播平台"
                title_part = f"《{sanitize_for_model(sess.title, known_external_ids)}》" if sess.title else ""
                seg_part = f"，当前环节：{sess.segment_title}" if sess.segment_title else ""
                phase = str(getattr(sess, "phase", "live") or "live").strip().lower()
                if phase == "prelive":
                    # 候场倒计时：直播端还没正式开演，其他端应当知道她正在做准备、观众尚未入场
                    remaining_text = ""
                    ends_ms = getattr(sess, "countdown_ends_at_ms", None)
                    if isinstance(ends_ms, int) and ends_ms > 0 and now_ms > 0:
                        remaining_min = max(0, round((ends_ms - now_ms) / 60_000))
                        remaining_text = f"，还有约 {remaining_min} 分钟正式开播" if remaining_min > 0 else "，即将正式开播"
                    parts.append(
                        f"你此刻正在{plat}候场倒计时、准备开播{title_part}{seg_part}{remaining_text}，"
                        "正边做准备边看副屏消息。"
                    )
                elif phase == "maintenance":
                    # 直播中临时维护：直播没结束，只是暂时离开正式画面处理技术问题
                    parts.append(
                        f"你此刻正在{plat}开直播{title_part}{seg_part}，眼下临时切到维护调整状态"
                        "（在处理技术问题），观众还在等，稍后会回到正式画面。"
                    )
                else:
                    parts.append(f"你此刻正在{plat}开直播（你自己是主播）{title_part}{seg_part}，正边播边看副屏消息。")
                live_st = sess.live_status if isinstance(sess.live_status, dict) else {}
                cur_act = sanitize_for_model(str(live_st.get("current_activity") or "").strip(), known_external_ids)
                if cur_act:
                    parts.append(f"手头正在做的事：{cur_act}")
                speaking_now = bool(live_st.get("speaking"))
                hands_busy_now = bool(live_st.get("hands_busy"))
                att_load = str(live_st.get("attention_load") or "").strip().lower()
                load_notes: List[str] = []
                if hands_busy_now:
                    load_notes.append("双手正在游戏操作中")
                if speaking_now:
                    load_notes.append("正在对着直播间开口说话")
                if load_notes or att_load == "high":
                    # 将单核具身负荷直接透传给常驻端模型，使回复节奏和长度贴合真人分神极限
                    detail_txt = "、".join(load_notes) if load_notes else "手脑占用较高"
                    parts.append(f"当前身体负荷：{detail_txt}，只能趁间隙瞄一眼副屏回消息。")
                raw_hl = live_st.get("recent_highlights")
                if isinstance(raw_hl, list):
                    clean_hl = [
                        sanitize_for_model(str(h).strip(), known_external_ids) for h in raw_hl[-5:] if str(h).strip()
                    ]
                    if clean_hl:
                        parts.append("刚才直播实时进展：" + "；".join(clean_hl))
                sigs = sig_map.get(sess.checkout_id) or []
                action_sigs = [s for s in sigs if s.kind == "action"]
                if action_sigs:
                    sig_lines = ["【刚才答应要在直播里办的实时事项】"]
                    for sig in action_sigs:
                        st_word = status_labels.get(sig.status, sig.status)
                        clean_c = sanitize_for_model(sig.content, known_external_ids)
                        req_part = (
                            f"（{sanitize_for_model(sig.requester, known_external_ids)}拜托）" if sig.requester else ""
                        )
                        note_part = (
                            f" -> {sanitize_for_model(sig.reply_note, known_external_ids)}" if sig.reply_note else ""
                        )
                        sig_lines.append(f"- [#{sig.id} · {st_word}] {clean_c}{req_part}{note_part}")
                    parts.append("\n".join(sig_lines))
        elif just_ended:
            for sess, ep in just_ended:
                plat = sess.platform or "直播平台"
                title_part = f"《{sanitize_for_model(sess.title, known_external_ids)}》" if sess.title else ""
                raw_ov = sanitize_for_model(ep.overview, known_external_ids) if (ep and ep.overview) else ""
                ov_text = _to_first_person_recap(raw_ov)[:240]
                ov_part = f"刚才直播回顾：{ov_text}" if ov_text else ""
                parts.append(f"你刚刚结束了{plat}直播{title_part}（你是这场直播的主播）。{ov_part}".strip())

        # 非直播游戏游玩态单独告知其他端：让 QQ 麦麦知道自己此刻已在 MC 服务器里，但不与直播混淆
        other_game_active = [
            s for s in active_game_sessions if s.branch_id.strip().lower() != branch_id.strip().lower()
        ]
        if other_game_active:
            parts.append(
                "你此刻正在 Minecraft 服务器里游玩（非直播，玩累了随时可以在游戏里自己下线；"
                "若群里有人喊你上号，你已经在服里了，直接叫对方进服一起玩即可）。"
            )

        if own_active:
            for sess in own_active:
                open_sigs = [
                    s
                    for s in (sig_map.get(sess.checkout_id) or [])
                    if s.kind == "action" and s.status in ("pending", "delivered", "accepted")
                ]
                if open_sigs:
                    sig_lines = ["【你刚才在群里答应、还没结案的事】"]
                    for sig in open_sigs:
                        st_word = status_labels.get(sig.status, sig.status)
                        clean_c = sanitize_for_model(sig.content, known_external_ids)
                        req_part = (
                            f"（{sanitize_for_model(sig.requester, known_external_ids)}拜托）" if sig.requester else ""
                        )
                        sig_lines.append(f"- [#{sig.id} · {st_word}] {clean_c}{req_part}")
                    parts.append("\n".join(sig_lines))

        if board_messages:
            parts.extend(render_live_lines(board_messages, known_external_ids))

        cur_cn = format_cn_date_label(current_day)
        open_lines: List[str] = []
        for row in open_rows:
            body = _chronicle_body_for_visibility(row, target_visibility)
            if not body:
                continue
            slot_base = SLOT_BASE_LABELS.get(row.slot_key, "刚才")
            label = f"{cur_cn}（今天）{slot_base}" if cur_cn else slot_base
            clean_open = strip_leading_time_slot_prefix(sanitize_for_model(body, known_external_ids))
            open_lines.append(f"- {label}进行中：{clean_open}")

        # 优先过滤空壳游戏互动，仅展示真正高信号的近期动态（附精确发生时刻）
        signal_events = [ev for ev in recent_events if not is_hollow_interaction(ev)]
        if not open_lines and signal_events:
            for ev in signal_events[:4]:
                where = describe_visibility_scope(ev.visibility, branch_id=ev.branch_id)
                clean = sanitize_for_model(ev.summary, known_external_ids)
                hm = format_local_hm(ev.occurred_at_ms, timezone_offset_hours=self._tz_offset)
                time_part = f"[{hm}] " if hm else ""
                open_lines.append(f"- {time_part}近期在{where}：{clean}")

        if open_lines:
            parts.append("【刚刚的动态】\n" + "\n".join(open_lines))
        return "\n".join(parts)

    def to_topic_projection(
        self,
        item: TopicSeedRow,
        *,
        branch_id: str,
        all_ext_ids: Sequence[str],
    ) -> TopicProjection:
        """将存储层见闻行脱敏并投影为携带视角与信源边界的视图对象。"""
        return TopicProjection(
            id=item.id,
            title=sanitize_for_model(item.title, all_ext_ids),
            summary=sanitize_for_model(item.summary, all_ext_ids),
            reaction=sanitize_for_model(item.reaction, all_ext_ids),
            source_branch=item.source_branch,
            consumed_branches=list(item.consumed_branches),
            transition_hint=_topic_transition_hint(item.consumed_branches, branch_id),
            scope_type=item.scope_type,
            epistemic=item.epistemic,
            event_date=item.event_date,
            event_end_date=item.event_end_date,
            event_time_label=item.event_time_label,
            origin_scope=item.origin_scope,
            source_platform=item.source_platform,
            source_url=item.source_url,
            source_author=sanitize_for_model(item.source_author, all_ext_ids),
            tags=[sanitize_for_model(t, all_ext_ids) for t in item.tags if t.strip()],
            cross_branch_allowed=item.cross_branch_allowed,
            perspective_hint=format_sighting_perspective_hint(item),
        )

    def _to_topic_projection(
        self,
        item: TopicSeedRow,
        *,
        branch_id: str,
        all_ext_ids: Sequence[str],
    ) -> TopicProjection:
        """兼容内部调用的脱敏见闻投影别名。"""
        return self.to_topic_projection(item, branch_id=branch_id, all_ext_ids=all_ext_ids)

    async def list_proactive_sightings(
        self,
        *,
        branch_id: str,
        target_visibility: str = "public",
        context_scope: str = "",
        mode: str = "fresh",
        limit: int = 8,
    ) -> List[TopicProjection]:
        """为主动杂谈与跨端起话头供材：按新鲜度、事件临近度与兴趣热度返回脱敏见闻候选。"""
        vis_level = normalize_visibility(target_visibility, default="public")
        vis_allowed = allowed_visibilities(vis_level)
        now = int(self._clock_ms())
        current_day, _ = compute_day_and_slot(
            now, day_rollover_hour=self._rollover_hour, timezone_offset_hours=self._tz_offset
        )

        def _op(conn: sqlite3.Connection) -> List[TopicProjection]:
            all_ext_ids = [item.external_id for item in self._persons.list_all_identities(conn)]
            if mode == "upcoming":
                try:
                    cur_d = date.fromisoformat(current_day)
                    end_d = (cur_d + timedelta(days=30)).isoformat()
                except ValueError:
                    end_d = current_day
                pool = self._topics.list_by_event_date_range(
                    conn,
                    start_date=current_day,
                    end_date=end_d,
                    visibilities=vis_allowed,
                    target_visibility=vis_level,
                    branch_id=branch_id,
                    context_scope=context_scope,
                    strict_scope=True,
                    limit=max(limit * 4, 24),
                )
            else:
                pool = self._topics.list_available_for_branch(
                    conn,
                    branch_id=branch_id,
                    visibilities=vis_allowed,
                    now_override_ms=now,
                    limit=max(limit * 4, 24),
                    target_visibility=vis_level,
                    context_scope=context_scope,
                    strict_scope=True,
                    current_day=current_day,
                    upcoming_window_days=30 if mode == "all" else 14,
                )
            ranked = self._interest_engine.rank_sightings_for_branch(
                conn,
                pool,
                target_branch=branch_id,
                current_day=current_day,
                now_ms_val=now,
                limit=limit,
            )
            return [self._to_topic_projection(item, branch_id=branch_id, all_ext_ids=all_ext_ids) for item in ranked]

        return await self._db.run(_op)

    async def recall_life(
        self,
        *,
        query: str = "",
        days: int = 30,
        limit: int = 5,
        target_visibility: str = "public",
        exclude_branch: Optional[str] = None,
        high_confidence_only: bool = False,
        time_range: Optional[str] = None,
        source: Optional[str] = None,
        reference_time_ms: Optional[int] = None,
        context_scope: str = "",
    ) -> str:
        """双通路检索：支持按主题（向量+全文+平台筛选）与按日期时间表翻看。"""
        return await self._retrieval.recall(
            query=query,
            days=days,
            limit=limit,
            target_visibility=target_visibility,
            exclude_branch=exclude_branch,
            high_confidence_only=high_confidence_only,
            time_range=time_range,
            source=source,
            reference_time_ms=reference_time_ms,
            context_scope=context_scope,
        )

    async def recall_life_structured(
        self,
        *,
        query: str = "",
        days: int = 30,
        limit: int = 5,
        target_visibility: str = "public",
        exclude_branch: Optional[str] = None,
        high_confidence_only: bool = False,
        time_range: Optional[str] = None,
        source: Optional[str] = None,
        reference_time_ms: Optional[int] = None,
        context_scope: str = "",
    ) -> RecallResult:
        """返回带强命中判定的结构化召回结果（供高置信度自动预召回与双通路检索使用）。"""
        return await self._retrieval.recall_structured(
            query=query,
            days=days,
            limit=limit,
            target_visibility=target_visibility,
            exclude_branch=exclude_branch,
            high_confidence_only=high_confidence_only,
            time_range=time_range,
            source=source,
            reference_time_ms=reference_time_ms,
            context_scope=context_scope,
        )


def parse_active_actors(raw: str) -> List[Tuple[str, str]]:
    """解析逗号分隔的 ``platform:external_id`` 在场人物列表，跳过空段与非法格式。

    供上下文视图查询与看板预览把请求参数转成投影器使用的 ``(平台, 外部标识)`` 二元组。
    """
    result: List[Tuple[str, str]] = []
    for chunk in (raw or "").split(","):
        item = chunk.strip()
        if ":" not in item:
            continue
        platform, external_id = item.split(":", 1)
        if platform.strip() and external_id.strip():
            result.append((platform.strip(), external_id.strip()))
    return result
