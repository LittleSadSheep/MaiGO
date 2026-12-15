"""MCP 工具 Schema 声明、入参校验与面向通用 Agent 的上下文格式化辅助函数。

职责边界：
与 ``server/mcp.py`` 配合，为外部通用 Agent（如 Hermes / 社媒分支）和既有规划器提供
完整的跨端记忆读写工具定义，并将结构化上下文与兴趣画像渲染为清晰脱敏的可读文本。
"""

from __future__ import annotations

from datetime import date
from typing import Any, List, Optional, Sequence, Tuple

from mcp import types

from maigo.core.context import ContextProjection
from maigo.core.interests import format_platform_label
from maigo.core.models import ActorRef, BoardMaterialDraft, InterestProfileRow
from maigo.core.privacy import branch_label, sanitize_for_model

# 留言板允许的事件种类与 MCP 校验边界（与 server/schemas.py 保持一致）
_VALID_BOARD_KINDS = frozenset({"browsed", "speech", "interaction", "milestone", "promise_update"})
_VALID_SCOPE_TYPES = frozenset({"world", "peer", "self"})
_VALID_EPISTEMICS = frozenset({"confirmed", "tentative", "rumor"})


def tool_definitions() -> List[types.Tool]:
    """声明挂载在 ``/mcp`` 上的全部跨端记忆与协同工具。"""
    return [
        types.Tool(
            name="maigo_recall_life",
            description=(
                "双通路翻查麦麦的跨端记忆、日程时间表与外界见闻："
                "1) 按主题搜：传 query（实体关键词）并可配 source（来源平台如 live/qq/minecraft/bilibili/x/telegram/rss/world/schedule）与 time_range/days；"
                "2) 按日期/时间表翻看：传 time_range（如 昨晚/昨天/前天/今天/明天/下周/2026-12-06/最近一场直播），query 可留空，直接返回该时段的麦麦日程规划、外界见闻节点、精确起止直播场次与分时段纪要。"
            ),
            inputSchema={
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "default": "",
                        "description": "要回想的主题或实体关键词；若已填 time_range 按时间表翻看可留空",
                    },
                    "time_range": {
                        "type": "string",
                        "description": "可选：相对时间或绝对日期（如 昨晚、昨天、前天、今天、明天、下周、上周、最近一场直播、2026-12-06、2026-12-01..2026-12-06），由服务端统一换算为绝对时间窗查询",
                    },
                    "source": {
                        "type": "string",
                        "description": "可选：按来源平台筛选（如 live/直播间、qq/QQ群、minecraft/MC、bilibili/B站、x/X、telegram/TG、rss/订阅、world/外界见闻、schedule/日程规划）",
                    },
                    "days": {
                        "type": "integer",
                        "default": 30,
                        "minimum": 0,
                        "maximum": 365,
                        "description": "未指定 time_range 时往前检索几天，默认 30（0 表示不限天数翻查全部历史）",
                    },
                    "limit": {"type": "integer", "default": 5, "minimum": 1, "maximum": 20},
                    "target_visibility": {
                        "type": "string",
                        "enum": ["public", "group", "private"],
                        "default": "public",
                    },
                    "branch_id": {
                        "type": "string",
                        "description": "调用方分支标识，用于降低近期同端群聊回声权重",
                    },
                    "context_scope": {
                        "type": "string",
                        "description": "可选：当前会话作用域（如 qq:group:xxx），用于严格隔离群友个人近况不跨群外泄",
                    },
                },
            },
        ),
        types.Tool(
            name="maigo_lookup_person",
            description="查询某个平台外部账号对应的已绑定跨端人物与近期跨端互动摘要（已脱敏，不含私聊与原账号）。",
            inputSchema={
                "type": "object",
                "properties": {
                    "platform": {"type": "string", "description": "平台名，如 qq / bilibili / minecraft / telegram"},
                    "external_id": {"type": "string", "description": "该平台下的外部账号或 UUID"},
                    "target_visibility": {
                        "type": "string",
                        "enum": ["public", "group", "private"],
                        "default": "public",
                    },
                },
                "required": ["platform", "external_id"],
            },
        ),
        types.Tool(
            name="maigo_resolve_promise",
            description="更新某条跨端约定（如约#N）的状态：兑现关闭（closed）或判误记作废（void）。",
            inputSchema={
                "type": "object",
                "properties": {
                    "anchor_id": {"type": "integer", "description": "约定编号（即约#后的整数）"},
                    "status": {"type": "string", "enum": ["closed", "void"]},
                    "evidence": {"type": "string", "default": "", "description": "兑现或作废的说明依据"},
                },
                "required": ["anchor_id", "status"],
            },
        ),
        types.Tool(
            name="maigo_get_context",
            description=(
                "拉取麦麦当前的完整跨端上下文视图（脱敏）：含稳定背景（近期主线、今日经历、观点与约定、日程安排）、"
                "实时动态、兴趣方向与已屏蔽避坑方向、提及本端的未读留言（读取后自动记为已读）、近期见闻与在场人物摘要。"
                "外部社媒端或通用 Agent 在刷站、写草稿或回复前应先调用本工具对齐记忆与偏好。"
            ),
            inputSchema={
                "type": "object",
                "properties": {
                    "branch_id": {
                        "type": "string",
                        "description": "调用方分支标识，如 bilibili_ops / x_ops / tg_channels",
                    },
                    "target_visibility": {
                        "type": "string",
                        "enum": ["public", "group", "private"],
                        "default": "public",
                        "description": "目标输出场合，严格按可见性裁剪，私聊内容绝不进入公开场合",
                    },
                    "include_topics": {
                        "type": "boolean",
                        "default": True,
                        "description": "是否附带当前排序后的见闻与待聊话题",
                    },
                    "topic_limit": {
                        "type": "integer",
                        "default": 6,
                        "minimum": 1,
                        "maximum": 20,
                        "description": "返回见闻与待聊话题条数上限",
                    },
                    "active_actors": {
                        "type": "string",
                        "default": "",
                        "description": "可选：逗号分隔的在场外部账号，格式为 platform:external_id（如 bilibili:20002）",
                    },
                    "context_scope": {
                        "type": "string",
                        "default": "",
                        "description": "可选：当前会话作用域，用于群级原群隔离",
                    },
                },
                "required": ["branch_id"],
            },
        ),
        types.Tool(
            name="maigo_report_sighting",
            description=(
                "将外部平台（B站/X/Telegram频道/RSS等）刷到的结构化见闻幂等写入 MaiGO 见闻库，"
                "自动建立语义向量索引并温和推进非传闻标签的兴趣热度。他人视频、新闻或推文必须使用本工具（scope_type=world），"
                "不会误入麦麦本人的观点与约定。"
            ),
            inputSchema={
                "type": "object",
                "properties": {
                    "branch_id": {"type": "string", "description": "来源分支标识，如 bilibili_ops / x_ops / tg_channels"},
                    "idempotency_key": {"type": "string", "description": "幂等去重键（如 bili-watch-BV1xx），重复调用自动判重"},
                    "title": {"type": "string", "description": "见闻简短标题（1~120字）"},
                    "summary": {"type": "string", "description": "见闻核心内容摘要（1~1000字）"},
                    "reaction": {"type": "string", "default": "", "description": "麦麦第一人称简短感想或可聊角度"},
                    "scope_type": {
                        "type": "string",
                        "enum": ["world", "peer", "self"],
                        "default": "world",
                        "description": "视角归属：外界资讯用 world，身边人近况用 peer，本人见闻用 self",
                    },
                    "epistemic": {
                        "type": "string",
                        "enum": ["confirmed", "tentative", "rumor"],
                        "default": "confirmed",
                        "description": "信源可信度：官方/实测/科普用 confirmed，待定用 tentative，爆料/吃瓜用 rumor",
                    },
                    "visibility": {
                        "type": "string",
                        "enum": ["public", "group", "private"],
                        "default": "public",
                        "description": "可见范围；私密频道请传 group 或 private 并关闭 cross_branch_allowed",
                    },
                    "event_date": {"type": "string", "description": "可选：资讯提及的明确活动/发售日（YYYY-MM-DD）"},
                    "event_end_date": {"type": "string", "description": "可选：多日活动截止日期（YYYY-MM-DD）"},
                    "event_time_label": {"type": "string", "default": "", "description": "可选：时段说明（如 晚间 / 20:00）"},
                    "origin_scope": {"type": "string", "default": "", "description": "可选：原会话或频道作用域"},
                    "source_platform": {"type": "string", "default": "", "description": "来源平台，如 bilibili / x / telegram / rss"},
                    "source_url": {"type": "string", "default": "", "description": "原文或视频链接（仅支持 http/https）"},
                    "source_author": {"type": "string", "default": "", "description": "创作者、UP主或频道名称"},
                    "tags": {
                        "type": "array",
                        "items": {"type": "string"},
                        "default": [],
                        "description": "主题标签（最多 8 个），用于非传闻见闻的兴趣热度演化",
                    },
                    "cross_branch_allowed": {
                        "type": "boolean",
                        "description": "可选：是否允许其他端在聊天/直播中主动聊起（私密频道可设为 false）",
                    },
                    "supersedes_ids": {
                        "type": "array",
                        "items": {"type": "integer"},
                        "default": [],
                        "description": "可选：本条核实结论要取代/纠偏的旧误读见闻编号列表（如 [132]），同事务自动归档旧错条使其退出召回",
                    },
                },
                "required": ["branch_id", "idempotency_key", "title", "summary"],
            },
        ),
        types.Tool(
            name="maigo_report_speech",
            description=(
                "仅在麦麦本人真实发出社媒动态、评论或回复后调用：以 kind=speech、actor_role=self 且携带完整原话（verbatim）入库，"
                "确保本人在 B 站 / X 表达的观点与答应的约定被整理引擎准确记入观点与约定。未实际发出或他人言论禁止调用本工具。"
            ),
            inputSchema={
                "type": "object",
                "properties": {
                    "branch_id": {"type": "string", "description": "来源分支标识，如 bilibili_ops / x_ops"},
                    "idempotency_key": {"type": "string", "description": "幂等去重键（如 bili-dynamic-12345）"},
                    "summary": {"type": "string", "description": "一句话概括本次发了什么或回复了什么"},
                    "verbatim": {"type": "string", "description": "麦麦实际发出的原文（必填且非空）"},
                    "visibility": {
                        "type": "string",
                        "enum": ["public", "group", "private"],
                        "default": "public",
                        "description": "可见范围（私信回复必须传 private）",
                    },
                    "context_scope": {"type": "string", "default": "", "description": "所在帖子、视频或会话标识"},
                    "reaction": {"type": "string", "default": "", "description": "可选：补充当时的心情或背景"},
                    "actors": {
                        "type": "array",
                        "default": [],
                        "description": "可选：本次互动对象列表，供跨端人物记录与遗忘过滤",
                        "items": {
                            "type": "object",
                            "properties": {
                                "platform": {"type": "string"},
                                "external_id": {"type": "string"},
                                "display_name": {"type": "string", "default": ""},
                            },
                            "required": ["platform", "external_id"],
                        },
                    },
                },
                "required": ["branch_id", "idempotency_key", "summary", "verbatim"],
            },
        ),
        types.Tool(
            name="maigo_post_board",
            description=(
                "在 MaiGO 留言板上贴一条提及别的端（如 amaidesu、maibot）的留言，用于分享适合直播或群聊的视频、资讯链接或附图。"
                "留言只是通知，做不做由被提及的端自己决定；附图需先经 POST /api/v1/media 上传获取 media_id。"
            ),
            inputSchema={
                "type": "object",
                "properties": {
                    "branch_id": {"type": "string", "description": "贴留言的端标识，如 bilibili_ops / x_ops"},
                    "idempotency_key": {"type": "string", "description": "幂等去重键（如 bili-board-BV1xx）"},
                    "to": {
                        "type": "array",
                        "items": {"type": "string"},
                        "minItems": 1,
                        "maxItems": 8,
                        "description": "被提及的端标识列表（小写，1~8个，不能提及自己或重复提及）",
                    },
                    "summary": {"type": "string", "description": "留言内容概括"},
                    "reaction": {"type": "string", "default": "", "description": "可选：想法或推荐理由"},
                    "kind": {
                        "type": "string",
                        "enum": ["browsed", "speech", "interaction", "milestone", "promise_update"],
                        "default": "browsed",
                    },
                    "visibility": {
                        "type": "string",
                        "enum": ["public", "group", "private"],
                        "default": "public",
                    },
                    "links": {
                        "type": "array",
                        "default": [],
                        "description": "可选：附带网页链接列表（仅支持 http/https）",
                        "items": {
                            "type": "object",
                            "properties": {
                                "url": {"type": "string"},
                                "title": {"type": "string", "default": ""},
                            },
                            "required": ["url"],
                        },
                    },
                    "media_ids": {
                        "type": "array",
                        "items": {"type": "string"},
                        "default": [],
                        "description": "可选：已通过 /api/v1/media 上传的临时图片编号（最多 3 张）",
                    },
                },
                "required": ["branch_id", "idempotency_key", "to", "summary"],
            },
        ),
    ]


def validate_optional_iso_date(raw: Any, field_name: str) -> Tuple[Optional[str], Optional[str]]:
    """校验可选 YYYY-MM-DD 日期字符串；返回 (规范日期或 None, 错误提示或 None)。"""
    if raw is None:
        return None, None
    text = str(raw).strip()
    if not text:
        return None, None
    try:
        return date.fromisoformat(text).isoformat(), None
    except ValueError:
        return None, f"{field_name} 需为合法的 YYYY-MM-DD 日期。"


def validate_optional_http_url(raw: Any, field_name: str) -> Tuple[str, Optional[str]]:
    """校验可选网页链接，仅放行 http/https 防止危险协议进入看板或留言板。"""
    text = str(raw or "").strip()
    if not text:
        return "", None
    if len(text) > 2048:
        return "", f"{field_name} 长度不能超过 2048 字符。"
    if not text.lower().startswith(("http://", "https://")):
        return "", f"{field_name} 仅支持 http 或 https 链接。"
    return text, None


def parse_actor_refs(raw_actors: Any) -> Tuple[List[ActorRef], Optional[str]]:
    """把 MCP 传入的 actors 列表规整为领域 ActorRef 列表，字段缺失时给出明确拒绝理由。"""
    if raw_actors is None:
        return [], None
    if not isinstance(raw_actors, list):
        return [], "actors 必须是对象数组。"
    refs: List[ActorRef] = []
    for item in raw_actors[:20]:
        if not isinstance(item, dict):
            return [], "actors 每项必须是包含 platform 与 external_id 的对象。"
        platform = str(item.get("platform") or "").strip()[:64]
        external_id = str(item.get("external_id") or "").strip()[:128]
        display_name = str(item.get("display_name") or "").strip()[:128]
        if not platform or not external_id:
            return [], "actors 每项的 platform 与 external_id 均不能为空。"
        refs.append(ActorRef(platform=platform, external_id=external_id, display_name=display_name))
    return refs, None


def parse_board_targets(raw_targets: Any, *, own_branch: str) -> Tuple[List[str], Optional[str]]:
    """校验留言板提及列表：1~8 个非空小写端标识，不得提及自己或重复提及。"""
    if not isinstance(raw_targets, list) or not raw_targets:
        return [], "to 必须是包含 1~8 个端标识的非空数组。"
    if len(raw_targets) > 8:
        return [], "to 最多提及 8 个端。"
    cleaned: List[str] = []
    own = own_branch.strip().lower()
    for item in raw_targets:
        target = str(item or "").strip().lower()
        if not target:
            return [], "to 中提及的端不能为空串。"
        if len(target) > 64:
            return [], "to 中的端标识长度不能超过 64 字符。"
        if target in cleaned:
            return [], "to 中不能重复提及同一个端。"
        if target == own:
            return [], "to 不能提及自己。"
        cleaned.append(target)
    return cleaned, None


def parse_board_materials(raw_links: Any, raw_media_ids: Any) -> Tuple[List[BoardMaterialDraft], Optional[str]]:
    """校验留言板附带的链接与临时图片列表（总数最多 8 条、图片最多 3 张）。"""
    materials: List[BoardMaterialDraft] = []
    if raw_links is not None:
        if not isinstance(raw_links, list):
            return [], "links 必须是对象数组。"
        for item in raw_links:
            if not isinstance(item, dict):
                return [], "links 每项必须是包含 url 的对象。"
            url, err = validate_optional_http_url(item.get("url"), "links.url")
            if err:
                return [], err
            if not url:
                return [], "links 每项的 url 不能为空。"
            title = str(item.get("title") or "").strip()[:200]
            materials.append(BoardMaterialDraft(kind="link", url=url, title=title))
    if raw_media_ids is not None:
        if not isinstance(raw_media_ids, list):
            return [], "media_ids 必须是字符串数组。"
        if len(raw_media_ids) > 3:
            return [], "一条留言最多附 3 张图片。"
        for raw_id in raw_media_ids:
            mid = str(raw_id or "").strip()
            if not mid:
                return [], "media_ids 不能包含空串。"
            if len(mid) > 128:
                return [], "media_ids 单项长度不能超过 128 字符。"
            materials.append(BoardMaterialDraft(kind="image", media_id=mid))
    if len(materials) > 8:
        return [], "一条留言附带的链接与图片总数不能超过 8 条。"
    return materials, None


def format_context_for_mcp(
    proj: ContextProjection,
    *,
    interests: Sequence[InterestProfileRow],
    known_external_ids: Sequence[str],
) -> str:
    """将跨端上下文视图与兴趣画像组装为面向通用 Agent 的分段脱敏文本。

    处理顺序：稳定背景 -> 实时动态 -> 兴趣方向与已屏蔽避坑方向 -> 未读留言详情（含链接与附图编号）
    -> 近期见闻与待聊话题 -> 在场人物摘要。
    """
    sections: List[str] = []

    if proj.stable_brief:
        sections.append(proj.stable_brief)

    if proj.live_context:
        sections.append(proj.live_context)

    # 兴趣画像按四档分列，方便外部社媒 Agent 动态对齐选片口味并严格避开已屏蔽主题
    interest_lines: List[str] = []
    status_groups: Sequence[Tuple[str, str]] = (
        ("pinned", "运营置顶（优先关注）"),
        ("promoted", "稳定偏好"),
        ("active", "近期活跃关注"),
        ("muted", "已屏蔽避坑（严禁主动挑来刷或聊）"),
    )
    for status_key, label in status_groups:
        names = [
            sanitize_for_model(item.display_name, known_external_ids).strip()
            for item in interests
            if item.status == status_key
        ]
        clean_names = [n for n in names if n]
        if clean_names:
            interest_lines.append(f"- {label}：{'、'.join(clean_names[:15])}")
    if interest_lines:
        sections.append("【当前兴趣偏好与避坑方向】\n" + "\n".join(interest_lines))

    # 留言板详情保留原始链接 URL 与附图 material_id（文字已由 to_projection 脱敏）
    if proj.board_messages:
        board_lines = ["【提及本端的未读留言详情（本次读取已自动记为已读）】"]
        for msg in proj.board_messages:
            line = f"- [留言 #{msg.id} · 来自{branch_label(msg.source_branch)}] {msg.summary}"
            if msg.reaction:
                line += f"（想法：{msg.reaction}）"
            mat_parts: List[str] = []
            for mat in msg.materials:
                if mat.kind == "link" and mat.url:
                    mat_parts.append(f"链接：{mat.title or '未命名'} {mat.url}")
                elif mat.kind == "image" and mat.material_id is not None:
                    mat_parts.append(f"附图 material_id={mat.material_id}")
            if mat_parts:
                line += " | " + "；".join(mat_parts)
            board_lines.append(line)
        sections.append("\n".join(board_lines))

    if proj.fresh_topics:
        topic_lines = ["【近期见闻与待聊话题】"]
        for topic in proj.fresh_topics:
            plat = format_platform_label(topic.source_platform)
            meta_bits = [bit for bit in (plat, topic.event_date or "", topic.transition_hint) if bit]
            meta_suffix = f"（{' · '.join(meta_bits)}）" if meta_bits else ""
            body = f"- [#{topic.id}] {topic.title}{meta_suffix}：{topic.summary}"
            if topic.reaction:
                body += f"｜想法：{topic.reaction}"
            if topic.perspective_hint:
                body += f"｜注意：{topic.perspective_hint}"
            topic_lines.append(body)
        sections.append("\n".join(topic_lines))

    if proj.actor_cards:
        actor_lines = ["【在场人物摘要（已脱敏，公开场合勿点破未公开马甲）】"]
        for card in proj.actor_cards:
            actor_lines.append(f"- {card.display_name}：{card.hint}")
        sections.append("\n".join(actor_lines))

    if not sections:
        return "当前暂无可展示的跨端记忆背景。"
    return "\n\n".join(sections)


def normalize_scope_type(raw: Any) -> Tuple[str, Optional[str]]:
    """校验见闻视角归属字段。"""
    val = str(raw or "world").strip().lower() or "world"
    if val not in _VALID_SCOPE_TYPES:
        return "world", "scope_type 只能为 world、peer 或 self。"
    return val, None


def normalize_epistemic(raw: Any) -> Tuple[str, Optional[str]]:
    """校验见闻信源可信度字段。"""
    val = str(raw or "confirmed").strip().lower() or "confirmed"
    if val not in _VALID_EPISTEMICS:
        return "confirmed", "epistemic 只能为 confirmed、tentative 或 rumor。"
    return val, None


def normalize_board_kind(raw: Any) -> Tuple[str, Optional[str]]:
    """校验留言板事件种类字段。"""
    val = str(raw or "browsed").strip().lower() or "browsed"
    if val not in _VALID_BOARD_KINDS:
        return "browsed", "kind 只能为 browsed、speech、interaction、milestone 或 promise_update。"
    return val, None
