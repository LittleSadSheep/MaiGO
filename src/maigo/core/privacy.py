"""模型投影出口脱敏与可见性过滤工具。

确保所有送入各端语言模型的上下文：
1. 严格遵守 ``visibility`` 分级（``private`` 绝不进入 ``public`` / ``group`` 视图）；
2. 彻底剥离原始平台账号 ID（QQ 号、B 站 UID、Minecraft UUID 与已知外部账号）。
"""

from __future__ import annotations

import re
from typing import List, Sequence, Tuple

VALID_VISIBILITIES: Tuple[str, ...] = ("public", "group", "private")

# 匹配常见的显式平台前缀账号与 UUID
_PLATFORM_ID_RE = re.compile(r"(?i)\b(?:qq|bilibili|bili|uid|gid|group|openid|mc|minecraft)\s*[:：#\-_/]?\s*\d{4,20}\b")
_UUID_RE = re.compile(r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b")
_CHINESE_PREFIX_ID_RE = re.compile(r"(?:QQ号?|群号?|账号|B站UID|UID)\s*[:：是为]?\s*\d{4,20}")
# 纯长数字串（6 位及以上常见外部账号）在面向模型的提示词里做兜底替换，保留 1-5 位常规年份/数量词
_LONG_NUMERIC_ID_RE = re.compile(r"(?<![\d.])\d{6,20}(?![\d.])")
# 剥离聊天客户端协议占位符（如 QQ [卡片消息] 小程序、[图片]、[表情] 等），避免原样污染主播记忆与稳定背景
_CHAT_PROTOCOL_PLACEHOLDER_RE = re.compile(
    r"\[(?:卡片消息|小程序|图片|表情|动画表情|语音|视频|文件|转发聊天记录|合并转发|Json卡片|XML卡片|位置|名片|戳一戳)\](?:\s*小程序)?"
)

# 公开网页链接：链接里的房间号/视频号/帖子号常是长数字串，若被当作账号脱敏就再也打不开了。
# 脱敏时先把链接整体摘出来，等其余文本处理完再原样放回（只摘取 http(s) 开头、遇到空白或中文即止）。
_URL_RE = re.compile(r"https?://[^\s\u4e00-\u9fff（）【】「」《》\"'<>]+", re.IGNORECASE)
_URL_STASH_PREFIX = "\x00url#"
_URL_STASH_SUFFIX = "#\x00"


def normalize_visibility(value: str, *, default: str = "public") -> str:
    """规范化可见性取值，未知值安全回落。"""
    cleaned = (value or "").strip().lower()
    if cleaned in VALID_VISIBILITIES:
        return cleaned
    return default


def allowed_visibilities(target_visibility: str) -> Tuple[str, ...]:
    """根据目标场合返回允许投影的事件/记忆可见性集合。

    - ``public``（公开直播 / 公开社媒）：放行 ``public`` 与脱敏后的 ``group`` 梗，严格拦截 ``private``；
    - ``group``（受控群聊）：放行 ``public`` 与 ``group``，严格拦截 ``private``；
    - ``private``（一对一私聊）：放行全部。
    """
    level = normalize_visibility(target_visibility, default="public")
    if level == "private":
        return ("public", "group", "private")
    return ("public", "group")


def sanitize_for_model(text: str, known_external_ids: Sequence[str] = ()) -> str:
    """剥离面向模型文本中的原始平台账号、群号与 UUID。

    触发时机：每次构造 ``stable_brief``、``live_context``、``actor_cards``、``person_directory``
    的提示文本以及 MCP 工具返回文本前统一调用。
    """
    if not text:
        return ""

    # 先把 http(s) 链接换成占位符摘出来，等账号脱敏做完再原样放回
    stashed_urls: List[str] = []

    def _stash(match: re.Match[str]) -> str:
        stashed_urls.append(match.group(0))
        return f"{_URL_STASH_PREFIX}{len(stashed_urls) - 1}{_URL_STASH_SUFFIX}"

    prepared = _URL_RE.sub(_stash, text)

    cleaned = _PLATFORM_ID_RE.sub("[账号已脱敏]", prepared)
    cleaned = _CHINESE_PREFIX_ID_RE.sub("[账号已脱敏]", cleaned)
    cleaned = _UUID_RE.sub("[玩家标识已脱敏]", cleaned)

    # 先按精确已知外部 ID 剥离（覆盖 5 位短测试号如 10001 / 20002 等）
    for ext_id in sorted({str(x).strip() for x in known_external_ids if str(x).strip()}, key=len, reverse=True):
        if len(ext_id) < 3:
            continue
        pattern = re.compile(rf"(?<![\w]){re.escape(ext_id)}(?![\w])")
        cleaned = pattern.sub("[账号已脱敏]", cleaned)

    # 再兜底剥离孤立的 6~20 位长数字账号串与聊天客户端协议占位符
    cleaned = _LONG_NUMERIC_ID_RE.sub("[账号已脱敏]", cleaned)
    cleaned = _CHAT_PROTOCOL_PLACEHOLDER_RE.sub("", cleaned)
    cleaned = re.sub(r"[ \t]{2,}", " ", cleaned).strip()

    # 链接原样放回
    for idx, url in enumerate(stashed_urls):
        cleaned = cleaned.replace(f"{_URL_STASH_PREFIX}{idx}{_URL_STASH_SUFFIX}", url)
    return cleaned


def describe_visibility_scope(visibility: str, *, branch_id: str) -> str:
    """将来源分支与可见性渲染成不含原始群号的自然中文出处。"""
    if visibility == "private":
        return "私聊"
    branch = branch_id.strip().lower()
    # Minecraft 端常以 group 可见性上报以供群聊共享，但事件发生地点仍是游戏内而非 QQ 群聊
    if branch == "maicraft" or "mc" in branch or "minecraft" in branch:
        return "Minecraft"
    if visibility == "group":
        return "群聊"
    if "bili" in branch:
        return "B站"
    if branch.startswith("x_") or branch == "x":
        return "X"
    if "telegram" in branch or branch.startswith("tg_") or branch == "tg":
        return "Telegram"
    if "amaidesu" in branch or "live" in branch:
        return "直播间"
    return "公开场合"


_BRANCH_LABELS = {
    "maibot": "QQ群",
    "amaidesu": "直播间",
    "bilibili_ops": "B站",
    "x_ops": "X",
    "tg_channels": "TG频道",
    "hermes_research": "后台查证",
    "mc_runner": "Minecraft",
    "maicraft": "Minecraft",
    "rss_collector": "订阅浏览",
    "daily_feeder": "日常浏览",
}


def known_branch_labels() -> List[Tuple[str, str]]:
    """按映射表定义顺序返回各接入端标识与中文名的全部条目，供看板接口透出。"""
    return list(_BRANCH_LABELS.items())


def branch_label(branch_id: str) -> str:
    """把来源分支标识渲染成自然中文出处；未收录且无法归类的分支原样返回标识。"""
    clean = branch_id.strip().lower()
    if clean in _BRANCH_LABELS:
        return _BRANCH_LABELS[clean]
    if "bili" in clean:
        return "B站"
    if "maibot" in clean or "qq" in clean:
        return "群聊"
    if "amaidesu" in clean or "live" in clean:
        return "直播间"
    return branch_id
