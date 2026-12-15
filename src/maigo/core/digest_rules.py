"""整理引擎的作息时段划分、LLM 接口协议与确定性规则草稿生成器。"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional, Protocol, Sequence, Tuple

import httpx

from maigo.core.models import DailyChronicleRow, ExperienceEventRow, LifeArcRow, PersonaAnchorRow
from maigo.core.privacy import describe_visibility_scope, sanitize_for_model
from maigo.core.time_anchor import (
    SLOT_BASE_LABELS,
    anchor_relative_time,
    format_cn_date_label,
    format_local_datetime,
)
from maigo.runtime import get_logger

logger = get_logger("services.synthesizer.rules")

SLOT_ORDER: Tuple[str, ...] = ("yesterday_carry", "morning", "afternoon", "evening", "late_night")
SLOT_LABELS: Dict[str, str] = {
    "yesterday_carry": "昨日摘要",
    "morning": "今天上午",
    "afternoon": "今天下午",
    "evening": "今天晚上",
    "late_night": "今天深夜",
}

_PROMISE_KEYWORDS = (
    "答应",
    "约定",
    "今晚直播",
    "明天直播",
    "下次直播",
    "直播里去",
    "一定带",
    "帮你放",
    "下次接着",
    "建新",
    "补发",
    "发动态",
)
_STANCE_KEYWORDS = ("喜欢", "讨厌", "最爱", "不吃", "超爱", "觉得", "看好", "坚持")
_MOOD_RULES: Tuple[Tuple[Tuple[str, ...], str], ...] = (
    (("累", "困", "折腾", "翻车", "加班"), "略累但有劲"),
    (("得意", "点亮", "竣工", "建成", "通关", "搞定"), "很有成就感"),
    (("好笑", "哈哈", "呆呆", "有趣", "可爱", "搞笑"), "轻松惬意"),
    (("热闹", "讨论", "聊到", "约定", "直播"), "兴致不错"),
)
_HOLLOW_INTERACTION_RE = re.compile(r"发生游戏互动（(?:greet|gift|spar|helped|together|interaction)）")
_LIVE_GAME_BRANCHES = frozenset({"amaidesu", "minecraft", "live"})
_GAMEPLAY_ARC_KEYWORDS = ("minecraft", "mc", "模组", "格雷", "机械动力", "存档", "熔炉", "箱式加工站")
_HASH_SAVE_TITLE_RE = re.compile(r"^(?:存档\s*)?[0-9a-fA-F]{12,}(?:\s*近况)?$")
_HEX_HASH_RE = re.compile(r"[0-9a-fA-F]{16,}")
_LEADING_TIME_SLOT_RE = re.compile(
    r"^(?:(?:\d{4}年)?\d{1,2}月\d{1,2}[日号](?:凌晨|早上|清晨|上午|中午|下午|傍晚|晚上|晚间|深夜|夜间|晚)?[：:，,\s]*|"
    r"(?:今天|昨天|昨日|今日)(?:凌晨|早上|清晨|上午|中午|下午|傍晚|晚上|深夜|夜间)[：:，,\s]*|"
    r"(?:凌晨|早上|清晨|上午|中午|下午|傍晚|晚上|深夜|夜间)(?![茶点班餐])[：:，,\s]*)+"
)
_DUP_CARRY_PREFIX_RE = re.compile(
    r"昨天(凌晨|上午|中午|下午|傍晚|晚上|深夜|夜间)"
    r"(?:[：:，,\s]*(?:(?:今天|昨天|昨日|今日)(?:凌晨|早上|清晨|上午|中午|下午|傍晚|晚上|深夜|夜间)|"
    r"(?:凌晨|早上|清晨|上午|中午|下午|傍晚|晚上|深夜|夜间)(?![茶点班餐]))[：:，,\s]*)+"
)
_CHAT_WINDOW_DUMP_RE = re.compile(r"^(?:在[^，。；\n]{0,20}聊了一段（\d+轮）|\[[^\]]{1,40}说「)")
_META_DEV_RE = re.compile(
    r"(?i)(?:\b(?:pr|commit|git|pytest|ruff|repo|api|mcp|ci|cd|bug|fix|schema|prompt)\b|"
    r"(?:改代码|修\s*bug|提\s*pr|合入(?:主线|分支|dev|master)|代码审查|跑测试|回归测试|"
    r"配置迁移|提示词|日志排查|服务端重启|数据库迁移|热更|上线发布|版本号|提交记录|代码仓库))"
)


def strip_leading_time_slot_prefix(text: str) -> str:
    """剥离文本开头重复出现的时段标签，防止拼接昨日或今日摘要时出现前缀叠字。"""
    cleaned = str(text or "").strip()
    while cleaned:
        stripped = _LEADING_TIME_SLOT_RE.sub("", cleaned, count=1).lstrip()
        if stripped == cleaned:
            break
        cleaned = stripped
    return cleaned


def normalize_yesterday_carry_text(text: str) -> str:
    """规整已落库的昨日摘要，消除历史遗留的「昨天上午今天上午」类重叠时段前缀。"""
    cleaned = str(text or "").strip()
    if not cleaned:
        return ""
    return _DUP_CARRY_PREFIX_RE.sub(r"昨天\1", cleaned)


def is_meta_dev_discussion(text: str, ev: Optional[ExperienceEventRow] = None) -> bool:
    """识别开发协作、代码调试与运维部署类元讨论，避免混入公开人设观点。"""
    del ev
    if not text:
        return False
    return bool(_META_DEV_RE.search(text))


def is_chat_window_dump(text: str) -> bool:
    """识别多轮群聊汇总或原始引用串，避免被误存为独立的长期观点或待兑现约定。"""
    cleaned = str(text or "").strip()
    if not cleaned:
        return False
    return bool(_CHAT_WINDOW_DUMP_RE.search(cleaned))


def is_live_or_game_host_event(ev: ExperienceEventRow) -> bool:
    """判断事件是否源自真实直播或游戏客户端宿主（用于区分实机游玩与群聊口头回顾）。

    触发条件：日内整理构建上下文硬规则或落库持续主线校验时调用；
    判断顺序：优先检查实机分支标识（amaidesu / minecraft / live）、非空 save_id 以及里程碑类型，
    避免纯聊天分支的口头回顾反过来推进“正在玩游戏”的假主线。
    """
    branch = str(ev.branch_id or "").strip().lower()
    if branch in _LIVE_GAME_BRANCHES:
        return True
    if bool(str(ev.save_id or "").strip()):
        return True
    return ev.kind == "milestone"


def is_gameplay_arc_text(text: str) -> bool:
    """判断主线标题或摘要是否属于实机游玩/模组调试类进程。"""
    low = str(text or "").lower()
    if not low.strip():
        return False
    return any(kw in low for kw in _GAMEPLAY_ARC_KEYWORDS)


def humanize_arc_title(
    title: str,
    *,
    save_id: Optional[str] = None,
    summary: str = "",
) -> str:
    """将含长哈希 save_id 的技术性主线标题改写为自然的人类可读标题。

    触发条件：规则抽取主线、LLM 输出主线或稳定背景渲染主线标题时调用；
    处理顺序：若标题本身形如「存档 <十六进制哈希>」或夹带长哈希串，
    按摘要关键词归类为可读名称，避免向模型暴露无意义的内部哈希 ID。
    """
    clean = str(title or "").strip()
    sid = str(save_id or "").strip()
    has_raw_hash = (
        not clean
        or bool(_HASH_SAVE_TITLE_RE.match(clean))
        or bool(_HEX_HASH_RE.search(clean))
        or (len(sid) >= 12 and sid in clean)
    )
    if not has_raw_hash:
        return clean[:64]
    low_sum = (summary or "").lower()
    if "minecraft" in low_sum or "mc" in low_sum:
        return "Minecraft 存档主线"
    return "游戏存档主线"


_KIND_PRIORITY = {
    "milestone": 0,
    "promise_update": 1,
    "browsed": 2,
    "speech": 3,
    "interaction": 4,
}


def is_hollow_interaction(ev: ExperienceEventRow) -> bool:
    """判断是否为无具体剧情细节的空壳游戏互动（如纯 greet/gift），防止其淹没主时间线。"""
    if ev.kind != "interaction":
        return False
    if ev.verbatim.strip() or ev.reaction.strip():
        return False
    return bool(_HOLLOW_INTERACTION_RE.search(ev.summary))


def prioritize_slot_events(
    events: Sequence[ExperienceEventRow],
    *,
    max_events: int = 40,
) -> List[ExperienceEventRow]:
    """整理前先剥离空壳游戏互动并按信息价值分层截断，避免长时段撑爆外部整理模型超时。"""
    non_hollow = [ev for ev in events if not is_hollow_interaction(ev)]
    pool = non_hollow if non_hollow else list(events[:5])
    if len(pool) <= max_events:
        return sorted(pool, key=lambda ev: (ev.occurred_at_ms, ev.id))
    # 优先保住场次总览、高光里程碑与公开约定，再按最新顺序保留余量，最后恢复时间正序
    ranked = sorted(
        pool,
        key=lambda ev: (
            0 if ev.metadata.get("session_overview") or ev.metadata.get("highlight") else 1,
            _KIND_PRIORITY.get(ev.kind, 9),
            -ev.occurred_at_ms,
        ),
    )
    selected = ranked[:max_events]
    return sorted(selected, key=lambda ev: (ev.occurred_at_ms, ev.id))


@dataclass(frozen=True)
class AnchorCandidate:
    """整理产物中的候选观点与约定（必须经过代码硬校验才可入账）。"""

    anchor_type: str  # stance | promise
    content: str
    source_event_id: int
    status: str = "active"  # active | open | closed | void
    note: str = ""
    save_id: Optional[str] = None
    target_person_id: Optional[int] = None
    supersedes_id: Optional[int] = None


@dataclass(frozen=True)
class TopicCandidate:
    """整理产物中的候选见闻与待聊话题（含视角、信源可信度、事件日期与兴趣标签）。"""

    title: str
    summary: str
    reaction: str
    source_event_id: int
    consumed_branches: Tuple[str, ...] = ()
    scope_type: str = "world"
    epistemic: str = "confirmed"
    event_date: Optional[str] = None
    event_end_date: Optional[str] = None
    event_time_label: str = ""
    source_platform: str = ""
    source_url: str = ""
    source_author: str = ""
    tags: Tuple[str, ...] = ()
    cross_branch_allowed: Optional[bool] = None


@dataclass(frozen=True)
class ArcCandidate:
    """整理产物中的候选近期持续主线（连续几天在做的事）。"""

    title: str
    summary: str
    public_summary: str = ""
    status: str = "active"
    visibility: str = "public"
    save_id: Optional[str] = None
    mood_hint: str = ""
    source_event_id: Optional[int] = None


@dataclass(frozen=True)
class SlotSynthesisDraft:
    """单时段整理草稿（供 LLM 客户端或内置规则引擎共同输出）。"""

    body: str
    public_body: str
    group_body: str
    mood_tag: str = ""
    unfinished_thread: str = ""
    anchors: List[AnchorCandidate] = field(default_factory=list)
    topics: List[TopicCandidate] = field(default_factory=list)
    arcs: List[ArcCandidate] = field(default_factory=list)


class SynthesisLLMClient(Protocol):
    """可替换的整理模型客户端协议（便于真模型接入与离线确定性测试）。"""

    async def summarize_slot(
        self,
        *,
        day_key: str,
        slot_key: str,
        events: Sequence[ExperienceEventRow],
    ) -> Optional[SlotSynthesisDraft]: ...


class OpenAISynthesisClient:
    """基于 OpenAI Chat Completions 兼容接口的异步整理模型客户端。"""

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str,
        model: str,
        timeout_ms: int = 15_000,
        timezone_offset_hours: int = 8,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._api_key = api_key
        self._model = model
        self._timeout_s = max(1.0, timeout_ms / 1000.0)
        self._tz_offset = timezone_offset_hours

    async def summarize_slot(
        self,
        *,
        day_key: str,
        slot_key: str,
        events: Sequence[ExperienceEventRow],
    ) -> Optional[SlotSynthesisDraft]:
        """兼容简单 Protocol 的单时段整理入口。"""
        return await self.summarize_slot_with_context(day_key=day_key, slot_key=slot_key, events=events)

    async def summarize_slot_with_context(
        self,
        *,
        day_key: str,
        slot_key: str,
        events: Sequence[ExperienceEventRow],
        existing_stances: Sequence[PersonaAnchorRow] = (),
        existing_arcs: Sequence[LifeArcRow] = (),
        persona_name: str = "麦麦",
        timezone_offset_hours: Optional[int] = None,
    ) -> Optional[SlotSynthesisDraft]:
        """调用外部模型将多渠道碎片整理成带绝对日期、情绪与因果线索的第一人称纪要，失败回落规则兜底。"""
        if not self._base_url or not self._model:
            return None
        tz_offset = self._tz_offset if timezone_offset_hours is None else timezone_offset_hours
        # 裁剪单条事件的摘要与原话长度，并强制附带每条事件的本地绝对日期时刻，避免模型抄写原话中的相对时间词
        lines = [
            (
                f"[id={ev.id}][time={format_local_datetime(ev.occurred_at_ms, timezone_offset_hours=tz_offset) or day_key}]"
                f"[branch={ev.branch_id}][role={ev.actor_role}][vis={ev.visibility}]"
                f"[kind={ev.kind}][save={ev.save_id or '-'}] {ev.summary[:280]}"
                f" | verbatim={ev.verbatim[:360]} | reaction={ev.reaction[:200]}"
            )
            for ev in events
        ]
        # 构造本时段对应的绝对日期基准，供整理模型把原话里的“昨晚/今天/明天”直接转写为具体日期
        try:
            anchor_dt = datetime.strptime(day_key, "%Y-%m-%d").date()
            prev_day_label = format_cn_date_label((anchor_dt - timedelta(days=1)).isoformat())
            curr_day_label = format_cn_date_label(day_key)
            next_day_label = format_cn_date_label((anchor_dt + timedelta(days=1)).isoformat())
            date_anchor_hint = (
                f"绝对日期基准：本时段作息日={day_key}（{curr_day_label}，时段={SLOT_BASE_LABELS.get(slot_key, slot_key)}）；"
                f"前一天={prev_day_label}，后一天={next_day_label}。\n"
            )
        except ValueError:
            curr_day_label = day_key
            date_anchor_hint = f"作息日={day_key} 时段={SLOT_BASE_LABELS.get(slot_key, slot_key)}\n"

        stance_hint = "\n".join(f"- #{s.id}: {s.content}" for s in existing_stances[:10]) or "（暂无）"
        arc_hint = "\n".join(f"- [{a.status}] {a.title}: {a.summary}" for a in existing_arcs[:6]) or "（暂无）"
        has_game_event = any(is_live_or_game_host_event(ev) for ev in events)
        # 无实机/直播事件时注入强防幻觉约束，防止把群聊口头回顾旧 bug 写成“正在继续调模组”
        game_host_rule = (
            "端归属与实机在场硬规则：branch=maibot 的 speech 事件仅代表在聊天软件里打字闲聊或口头回顾往事，"
            "绝不代表本时段正在运行游戏客户端或开直播；同时若事件只是麦麦本人在群聊（branch=maibot, role=self）中"
            "复述或讨论已知的外界新闻/视频，严禁再次提取无链接的二手 world 见闻。\n"
        )
        if not has_game_event:
            game_host_rule += (
                "【本时段无直播/游戏实机事件】事件列表中没有任何直播或游戏客户端事件！"
                "严禁在 body/public_body/group_body/unfinished_thread 中写成“继续在 Minecraft(MC) 里调试/游玩/截图…”，"
                "若群里提到往期游戏 bug 必须如实写为“在群里和大家聊起之前游戏里遇到的…”；"
                "同时严禁在 arcs 中推进或改写任何游戏/模组主线！\n"
            )
        prompt = (
            f"你是虚拟主播「{persona_name}」的 24 小时跨端日内时间线整理器。\n"
            f"请只根据下面「事件列表」中本时段新发生的多端碎片，梳理成连贯、有因果和口语生活感的 JSON：\n"
            f"{date_anchor_hint}"
            f"时间硬规则：本整理结果会跨日持久化保存，正文（body/public_body/group_body）、unfinished_thread、"
            f"anchors、topics、arcs 中提到任何时间时，必须全部写成绝对日期（如「{curr_day_label}下午」或前一日具体日期），"
            f"严禁留下“今天/昨天/昨晚/今晚/明天/明早/前天/后天”等相对时间词（若原话里提到“昨晚”，请根据事件 [time=...] 换算成实际日期再写）。\n"
            "视角与见闻硬规则：刷到的外界新闻、演出/发售公告或群友提到的个人近况，在日记里必须明确写成“看到/听说某事”，"
            "严禁写成麦麦自己要参加或自己去过；并在 topics 中按多维语义提取：\n"
            "- scope_type: 'world'（B站/X/RSS 公开新闻与热梗，或群友转发的公共消息）、'peer'（群友个人私事与近况，如明天可能去医院）、'self'（麦麦自身经历衍生谈资）；\n"
            "- epistemic: 'confirmed'（官方公告或明确事实）、'tentative'（群友口述/尚未确定/可能发生）、'rumor'（小道消息/吃瓜传闻/未证实）；\n"
            "- event_date / event_end_date: 若见闻提到具体发生日期（过去或未来，如演唱会日期、群友去医院日期），必须换算为绝对 YYYY-MM-DD，否则 null；\n"
            "- tags: 提取 1~4 个简短主题词（如乐队名、游戏名、模组名），用于兴趣热度积累（小道传闻可留空）。\n"
            f"{game_host_rule}"
            f"当前已有观点（仅作去重与演化对照，如有明确改变可填 supersedes_id，严禁当成本时段新事件写进日记）：\n{stance_hint}\n"
            f"近期进行中主线（仅作标题延续与完结对照，严禁把未出现在事件列表里的旧主线改写成本时段经历）：\n{arc_hint}\n"
            "输出字段：\n"
            '{"body": "第一人称本时段主线+插曲日记（含私聊，严禁把旧背景写成此刻刚发生，严禁相对时间词）", '
            '"public_body": "去掉所有private并把群聊趣事自然改写为公开口吻的本时段日记", '
            '"group_body": "去掉private事件的群聊可见本时段日记", '
            '"mood_tag": "2~6字当前情绪标注", '
            '"unfinished_thread": "15~30字未完事项或还没聊透的事（无则空串）", '
            '"anchors": [{"anchor_type": "stance|promise", "content": "...", "source_event_id": 1, "status": "active|open|closed|void", "supersedes_id": null}], '
            '"topics": [{"title": "...", "summary": "...", "reaction": "...", "source_event_id": 1, '
            '"scope_type": "world|peer|self", "epistemic": "confirmed|tentative|rumor", '
            '"event_date": "YYYY-MM-DD或null", "event_end_date": null, "event_time_label": "", '
            '"source_author": "", "tags": ["标签1"]}], '
            '"arcs": [{"title": "...", "summary": "...", "public_summary": "...", "status": "active|paused|completed", "save_id": null, "mood_hint": "...", "source_event_id": 1}]}\n'
            "硬约束：anchors 只能从 actor_role=self 的事件提取，严禁把 peer 的话或整段多轮群聊记录当成自己的观点或约定；"
            "arcs 如属上方已有主线的推进或完结，必须原样沿用已有标题并在结束时将 status 设为 completed，不要换词另建重复主线；"
            "arcs.title 必须使用简短自然的人类可读标题（如“Minecraft 营地建设”），严禁把 save_id 哈希串写进标题。\n"
            "事件列表：\n" + "\n".join(lines)
        )
        headers = {"Content-Type": "application/json"}
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"
        payload = {
            "model": self._model,
            "messages": [{"role": "user", "content": prompt}],
            "temperature": 0.25,
            "response_format": {"type": "json_object"},
        }
        try:
            async with httpx.AsyncClient(timeout=self._timeout_s) as client:
                resp = await client.post(f"{self._base_url}/chat/completions", headers=headers, json=payload)
                resp.raise_for_status()
                content = str(resp.json()["choices"][0]["message"]["content"])
            data = json.loads(content)
            anchors = [
                AnchorCandidate(
                    anchor_type=str(a.get("anchor_type", "stance")),
                    content=str(a.get("content", "")).strip(),
                    source_event_id=int(a["source_event_id"]),
                    status=str(a.get("status", "active")),
                    note=str(a.get("note", "")),
                    supersedes_id=int(a["supersedes_id"]) if a.get("supersedes_id") is not None else None,
                )
                for a in (data.get("anchors") or [])
                if isinstance(a, dict) and a.get("source_event_id") is not None
            ]
            topics = [
                TopicCandidate(
                    title=str(t.get("title", "")).strip(),
                    summary=str(t.get("summary", "")).strip(),
                    reaction=str(t.get("reaction", "")).strip(),
                    source_event_id=int(t["source_event_id"]),
                    scope_type=(
                        str(t.get("scope_type") or "world").strip().lower()
                        if str(t.get("scope_type") or "world").strip().lower() in ("world", "peer", "self")
                        else "world"
                    ),
                    epistemic=(
                        str(t.get("epistemic") or "confirmed").strip().lower()
                        if str(t.get("epistemic") or "confirmed").strip().lower() in ("confirmed", "tentative", "rumor")
                        else "confirmed"
                    ),
                    event_date=str(t["event_date"]).strip() if t.get("event_date") else None,
                    event_end_date=str(t["event_end_date"]).strip() if t.get("event_end_date") else None,
                    event_time_label=str(t.get("event_time_label") or "").strip(),
                    source_author=str(t.get("source_author") or "").strip(),
                    tags=tuple(str(x).strip() for x in (t.get("tags") or []) if str(x).strip())[:6],
                )
                for t in (data.get("topics") or [])
                if isinstance(t, dict) and t.get("source_event_id") is not None
            ]
            arcs = [
                ArcCandidate(
                    title=humanize_arc_title(
                        str(ar.get("title", "")).strip(),
                        save_id=str(ar["save_id"]) if ar.get("save_id") else None,
                        summary=str(ar.get("summary", "")).strip(),
                    ),
                    summary=str(ar.get("summary", "")).strip(),
                    public_summary=str(ar.get("public_summary", "")).strip(),
                    status=(
                        str(ar.get("status") or "active").strip().lower()
                        if str(ar.get("status") or "active").strip().lower() in ("active", "paused", "completed")
                        else "active"
                    ),
                    save_id=str(ar["save_id"]) if ar.get("save_id") else None,
                    mood_hint=str(ar.get("mood_hint", "")).strip(),
                    source_event_id=int(ar["source_event_id"]) if ar.get("source_event_id") is not None else None,
                )
                for ar in (data.get("arcs") or [])
                if isinstance(ar, dict) and str(ar.get("title", "")).strip()
            ]
            return SlotSynthesisDraft(
                body=str(data.get("body", "")).strip(),
                public_body=str(data.get("public_body", "")).strip(),
                group_body=str(data.get("group_body", "")).strip(),
                mood_tag=str(data.get("mood_tag", "")).strip(),
                unfinished_thread=str(data.get("unfinished_thread", "")).strip(),
                anchors=anchors,
                topics=topics,
                arcs=arcs,
            )
        except Exception as exc:
            detail = f"{type(exc).__name__}: {exc}".strip(": ")
            logger.warning(f"调用外部整理模型失败，自动回落规则整理: {detail}")
            return None


def compute_day_and_slot(
    timestamp_ms: int,
    *,
    day_rollover_hour: int = 4,
    timezone_offset_hours: int = 8,
) -> Tuple[str, str]:
    """根据毫秒时间戳、时区偏移与作息切日小时计算作息日 ``day_key`` 与时段 ``slot_key``。"""
    tz = timezone(timedelta(hours=timezone_offset_hours))
    local_dt = datetime.fromtimestamp(timestamp_ms / 1000.0, tz=tz)
    shifted = local_dt - timedelta(hours=day_rollover_hour)
    day_key = shifted.strftime("%Y-%m-%d")

    hour = local_dt.hour
    if 4 <= hour < 12:
        slot_key = "morning"
    elif 12 <= hour < 18:
        slot_key = "afternoon"
    elif 18 <= hour < 23:
        slot_key = "evening"
    else:
        slot_key = "late_night"
    return day_key, slot_key


def compute_day_window_ms(
    day_key: str,
    *,
    day_rollover_hour: int = 4,
    timezone_offset_hours: int = 8,
) -> Tuple[int, int]:
    """计算某个作息日的起止毫秒时间窗口 ``[start_ms, end_ms)``。

    触发条件：看板时间线与日内整理需要按作息日圈定事件范围时调用；
    处理顺序：与 ``compute_day_and_slot`` 共用同一套"本地时区 + 作息切日小时"的口径，
    窗口起点即该 ``day_key`` 当地日期在切日小时整点的时刻，终点为起点加 24 小时。
    时区偏移为固定值（无夏令时），加 24 小时即可保证与逐条事件划分口径严格一致，
    避免两处各自推算日期导致漂移。
    """
    clean = (day_key or "").strip()
    tz = timezone(timedelta(hours=timezone_offset_hours))
    start_dt = datetime.strptime(clean, "%Y-%m-%d").replace(
        hour=day_rollover_hour, minute=0, second=0, microsecond=0, tzinfo=tz
    )
    end_dt = start_dt + timedelta(hours=24)
    return int(start_dt.timestamp() * 1000), int(end_dt.timestamp() * 1000)


def slot_rank(slot_key: str) -> int:
    """返回作息时段顺序权重。"""
    try:
        return SLOT_ORDER.index(slot_key)
    except ValueError:
        return 99


def _infer_rule_mood(events: Sequence[ExperienceEventRow]) -> str:
    combined = " ".join(f"{e.summary} {e.reaction} {e.verbatim}" for e in events if e.visibility != "private")
    for kws, mood in _MOOD_RULES:
        if any(k in combined for k in kws):
            return mood
    return ""


def _extract_rule_arcs(
    ev: ExperienceEventRow,
    out: List[ArcCandidate],
    known_external_ids: Sequence[str],
) -> None:
    """仅当事件带显式 arc_title 或含 save_id 的重要里程碑时，抽取跨日的持续主线。"""
    if ev.visibility == "private":
        return
    explicit_title = str(ev.metadata.get("arc_title") or "").strip()
    readable_save = str(ev.metadata.get("save_name") or ev.metadata.get("world_name") or "").strip()
    is_highlight_save = bool(ev.save_id and ev.kind == "milestone" and ev.metadata.get("highlight"))
    if not explicit_title and not is_highlight_save:
        return
    clean_sum = sanitize_for_model(ev.summary, known_external_ids)[:200]
    raw_title = explicit_title or (f"{readable_save} 近况" if readable_save else f"存档 {ev.save_id} 近况")
    title = humanize_arc_title(
        sanitize_for_model(raw_title, known_external_ids),
        save_id=ev.save_id,
        summary=clean_sum,
    )[:60]
    out.append(
        ArcCandidate(
            title=title,
            summary=clean_sum,
            public_summary=clean_sum,
            visibility=ev.visibility,
            save_id=ev.save_id,
            source_event_id=ev.id,
        )
    )


def build_rule_draft(
    events: Sequence[ExperienceEventRow],
    *,
    known_external_ids: Sequence[str],
) -> SlotSynthesisDraft:
    """确定性规则整理器：在无外部 LLM 或接口故障时稳定产出三档可见性纪要、情绪与候选。"""
    body_lines: List[str] = []
    public_lines: List[str] = []
    group_lines: List[str] = []
    anchors: List[AnchorCandidate] = []
    topics: List[TopicCandidate] = []
    arcs: List[ArcCandidate] = []
    unfinished_thread = ""

    # 规则拼接前先剔除空壳游戏互动噪音，避免 10 条 greet/gift 把真正的主线剧情挤到截断区外
    focused_events = prioritize_slot_events(events, max_events=30)
    for ev in focused_events:
        where = describe_visibility_scope(ev.visibility, branch_id=ev.branch_id)
        base = sanitize_for_model(ev.summary.strip(), known_external_ids)
        if ev.reaction.strip():
            base = f"{base}（想法：{sanitize_for_model(ev.reaction.strip(), known_external_ids)}）"
        elif ev.verbatim.strip() and ev.actor_role == "self" and ev.kind in ("browsed", "speech"):
            short_quote = sanitize_for_model(ev.verbatim.strip()[:60], known_external_ids)
            if short_quote and short_quote not in base:
                base = f"{base}，当时说道「{short_quote}」"

        line = base if where in base[: len(where) + 4] else f"在{where}{base}"
        if line not in body_lines:
            body_lines.append(line)
        if ev.visibility != "private":
            if line not in group_lines:
                group_lines.append(line)
            if line not in public_lines:
                public_lines.append(line)
            if ev.reaction.strip():
                unfinished_thread = sanitize_for_model(ev.reaction.strip()[:48], known_external_ids)

        if ev.actor_role == "self" and ev.kind in ("speech", "promise_update", "browsed"):
            _extract_rule_anchors(ev, anchors)
        _extract_rule_topics(ev, topics, known_external_ids)
        _extract_rule_arcs(ev, arcs, known_external_ids)

    return SlotSynthesisDraft(
        body="；".join(body_lines) + ("。" if body_lines else ""),
        public_body="；".join(public_lines) + ("。" if public_lines else ""),
        group_body="；".join(group_lines) + ("。" if group_lines else ""),
        mood_tag=_infer_rule_mood(events),
        unfinished_thread=unfinished_thread,
        anchors=anchors,
        topics=topics,
        arcs=arcs,
    )


def _extract_rule_anchors(ev: ExperienceEventRow, out: List[AnchorCandidate]) -> None:
    """从单条 ``self`` 事件提取约定或观点候选。"""
    meta = ev.metadata
    if ev.kind == "promise_update" or meta.get("promise_action"):
        action = str(meta.get("promise_action") or "open").strip().lower()
        status = action if action in ("open", "closed", "void") else "open"
        content = str(meta.get("promise_content") or ev.summary).strip()
        if content:
            out.append(
                AnchorCandidate(
                    anchor_type="promise",
                    content=content,
                    source_event_id=ev.id,
                    status=status,
                    note=str(meta.get("note") or ""),
                    save_id=ev.save_id,
                )
            )
        return

    # 多轮群聊汇总窗口（无显式 promise_content）包含多方闲聊上下文，不直接走关键词规则抽取，避免把整段聊天记录记成约定或观点
    if ev.kind == "speech" and not meta.get("promise_content") and is_chat_window_dump(ev.summary):
        return

    text = f"{ev.summary} {ev.verbatim}".strip()
    if ev.kind == "speech" and ev.verbatim.strip() and any(kw in text for kw in _PROMISE_KEYWORDS):
        content = str(meta.get("promise_content") or ev.summary or ev.verbatim).strip()[:100]
        out.append(
            AnchorCandidate(
                anchor_type="promise",
                content=content,
                source_event_id=ev.id,
                status="open",
                save_id=ev.save_id,
            )
        )
    elif ev.verbatim.strip() and any(kw in text for kw in _STANCE_KEYWORDS):
        content = (ev.reaction.strip() or ev.verbatim.strip() or ev.summary.strip())[:100]
        if is_meta_dev_discussion(f"{text} {content}", ev):
            return
        out.append(
            AnchorCandidate(
                anchor_type="stance",
                content=content,
                source_event_id=ev.id,
                status="active",
                save_id=ev.save_id,
            )
        )


def _extract_rule_topics(
    ev: ExperienceEventRow,
    out: List[TopicCandidate],
    known_external_ids: Sequence[str],
) -> None:
    """从刷到的社媒内容、带有主观感想的事件、携带见闻元数据的事件或高光节点提取多维见闻。"""
    if ev.visibility == "private":
        return
    meta = ev.metadata
    is_highlight = bool(meta.get("highlight"))
    has_sighting_meta = bool(meta.get("scope_type") or meta.get("event_date") or meta.get("epistemic"))
    should_seed = (
        ev.kind == "browsed"
        or bool(ev.reaction.strip())
        or (ev.kind == "milestone" and is_highlight)
        or has_sighting_meta
    )
    if not should_seed:
        return
    raw_title = str(meta.get("topic_title") or meta.get("source_title") or ev.summary).strip()
    # 去掉脱敏标记与从句尾巴，保留紧凑直观的主题短标题
    clean_title = sanitize_for_model(raw_title, known_external_ids)
    clean_title = re.sub(r"\[[^\]]*已脱敏\]", "", clean_title)
    clean_title = re.split(r"[，。！？；\n]", clean_title)[0].strip()[:48]
    summary = sanitize_for_model(ev.summary, known_external_ids)[:180]
    reaction = sanitize_for_model(ev.reaction or ev.verbatim, known_external_ids)[:160]
    consumed: Tuple[str, ...] = ()
    if ev.kind == "speech" and ev.branch_id:
        consumed = (ev.branch_id,)

    # 推断视角归属：优先尊重显式 metadata，否则 browsed 归外界资讯、peer 互动归群友近况、其余归本人见闻
    raw_scope = str(meta.get("scope_type") or "").strip().lower()
    if raw_scope in ("world", "peer", "self"):
        scope_type = raw_scope
    elif ev.kind == "browsed":
        scope_type = "world"
    elif ev.actor_role == "peer":
        scope_type = "peer"
    else:
        scope_type = "self"

    raw_epi = str(meta.get("epistemic") or "").strip().lower()
    if raw_epi in ("confirmed", "tentative", "rumor"):
        epistemic = raw_epi
    elif any(kw in f"{ev.summary} {ev.verbatim}" for kw in ("小道消息", "传闻", "听说还不保真", "爆料", "瓜")):
        epistemic = "rumor"
    elif scope_type == "peer" and any(kw in f"{ev.summary} {ev.verbatim}" for kw in ("可能", "大概", "不确定", "打算")):
        epistemic = "tentative"
    else:
        epistemic = "confirmed"

    raw_tags = meta.get("tags")
    tags: Tuple[str, ...] = (
        tuple(str(x).strip() for x in raw_tags if str(x).strip())[:6]
        if isinstance(raw_tags, (list, tuple))
        else ()
    )
    raw_cross = meta.get("cross_branch_allowed")
    cross_allowed = bool(raw_cross) if isinstance(raw_cross, bool) else None

    out.append(
        TopicCandidate(
            title=clean_title or "今日见闻",
            summary=summary,
            reaction=reaction,
            source_event_id=ev.id,
            consumed_branches=consumed,
            scope_type=scope_type,
            epistemic=epistemic,
            event_date=str(meta.get("event_date") or "").strip() or None,
            event_end_date=str(meta.get("event_end_date") or "").strip() or None,
            event_time_label=str(meta.get("event_time_label") or "").strip(),
            source_platform=str(meta.get("source_platform") or "").strip(),
            source_url=str(meta.get("source_url") or meta.get("url") or "").strip(),
            source_author=str(meta.get("source_author") or meta.get("author") or "").strip(),
            tags=tags,
            cross_branch_allowed=cross_allowed,
        )
    )


def compress_yesterday(
    rows: Sequence[DailyChronicleRow],
    attr: str,
    *,
    day_key: Optional[str] = None,
) -> str:
    """将前一日各已封存时段的纪要拼接为已换算绝对日期的前日摘要（杜绝相对时间跨日漂移）。

    触发条件：跨日切日写入 ``yesterday_carry`` 时调用；
    执行顺序：按每条纪要自身的 ``day_key`` 换算正文残留的相对时间词为绝对日期 -> 剥离重复时段前缀
    -> 统一冠以绝对日期与时段标签（如 ``12月6日上午``），不再把“今天”机械改写成“昨天”。
    """
    parts: List[str] = []
    for row in rows:
        if row.slot_key == "yesterday_carry":
            continue
        raw_text = str(getattr(row, attr, "") or "").strip()
        if not raw_text:
            continue
        row_day = (row.day_key or day_key or "").strip()
        text = strip_leading_time_slot_prefix(raw_text)
        if row_day:
            text = anchor_relative_time(text, anchor_day=row_day)
            text = strip_leading_time_slot_prefix(text)
        if not text:
            continue
        slot_base = SLOT_BASE_LABELS.get(row.slot_key, "")
        if row_day:
            date_prefix = format_cn_date_label(row_day)
            prefix = f"{date_prefix}{slot_base}" if slot_base else date_prefix
        else:
            prefix = slot_base
        parts.append(f"{prefix}{text}" if prefix else text)
    return " ".join(parts).strip()
