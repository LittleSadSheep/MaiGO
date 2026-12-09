"""跨端内容安全与 QQ 留言板准入守门（政治敏感、地域对立、色暴灰产、X 风险源与低价值纯搞笑混剪拦截）。

设计原因：
1. 三层纵深防线的核心守门层，统一供 ``BoardService``、``EventIngestService`` 与 ``ViewProjector`` 调用；
2. 严守合规底线：涉及建政、时政敏感议题、地域黑与群体引战、色情暴力违法灰产一律硬拦截，绝不入库或出站；
3. 区分「认知内化」与「QQ 主动搬运」：悲痛悼念/讣告允许低敏存底但禁主动浮起推群；来自 X/Twitter 的源与纯搞笑混剪水视频（非技术/AI/MC/安全/音游类）严禁经留言板主动推往 QQ 群，避免“建政翻车”或“天天转发水视频刷屏”。
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Optional, Sequence, Tuple
from urllib.parse import urlsplit

# 剥离零宽字符与控制空白，防止中插零宽符或空格拆字绕过扫描
_ZERO_WIDTH_RE = re.compile(r"[\u200b-\u200f\u202a-\u202e\ufeff]+")
_WS_RE = re.compile(r"\s+")

_HIGH_RISK_SOCIAL_BRANCHES = frozenset({"x", "twitter", "x_ops", "x_crawler"})
_HIGH_RISK_SOCIAL_HOSTS = frozenset(
    {
        "x.com",
        "twitter.com",
        "t.co",
        "fxtwitter.com",
        "vxtwitter.com",
        "fixupx.com",
        "twittpr.com",
        "xcancel.com",
        "mobile.x.com",
        "mobile.twitter.com",
        "nitter.net",
    }
)

# 明确政治敏感与建政讨论模式（避免误伤“上海”“香港”“历史”等常规日常词）
_POLITICAL_SENSITIVE_TERMS = (
    "建政",
    "键政",
    "时政讨论",
    "时政评论",
    "政治敏感",
    "政治立场",
    "政治体制",
    "意识形态",
    "政权颠覆",
    "颠覆政权",
    "执政党",
    "领导人",
    "中南海",
    "白宫",
    "国会山",
    "国会选举",
    "总统大选",
    "大选投票",
    "选举政党",
    "政变",
    "外交制裁",
    "制裁清单",
    "贸易战",
    "关税战",
    "芯片禁令制裁",
    "俄乌战局",
    "俄乌冲突",
    "俄乌战争",
    "巴以冲突",
    "言论审查",
    "反贼",
    "粉红",
    "润学",
    "台独",
    "港独",
    "疆独",
    "藏独",
    "武统",
    "游行示威",
    "示威游行",
    "街头抗议",
    "人大代表",
    "全国两会",
    "翻墙教程",
    "梯子教程",
)

# 地域黑、开盒网暴与群体对立引战模式
_CONFLICT_HATE_TERMS = (
    "地域黑",
    "地图炮",
    "男女对立",
    "性别对立",
    "极端女权",
    "拳师",
    "开盒",
    "人肉搜索",
    "网络暴力",
    "网暴",
    "群体引战",
    "黑称互撕",
)

# 色情、血腥暴力、自残自杀引导、赌毒灰产模式
_NSFW_ILLEGAL_TERMS = (
    "色情网站",
    "色情资源",
    "约炮",
    "裸聊",
    "成人影片",
    "里番资源",
    "血腥屠杀",
    "自残教程",
    "自杀教程",
    "自杀方法",
    "网络赌博",
    "菠菜盘口",
    "吸毒教程",
    "嗑药教程",
    "非法灰产",
    "洗钱教程",
    "购买枪支",
)

# 悲痛悼念与讣告（允许背景认知检索，但严禁上板撩群或主动浮起话题）
_TRAGEDY_OBITUARY_TERMS = (
    "去世",
    "逝世",
    "享年",
    "讣告",
    "悼念",
    "不幸遇难",
    "因病离世",
    "意外身亡",
    "告别仪式",
)

# 纯搞笑水视频/无营养方言混剪搬运特征
_COMEDY_SHARE_TERMS = (
    "搞笑视频",
    "搞笑混剪",
    "搞笑短片",
    "沙雕视频",
    "整蛊视频",
    "方言混剪",
    "建议直接空耳",
    "直接空耳",
    "腔势太浓",
    "笑得停不下来",
    "笑到停不下来",
    "抽象神作",
    "抽象短片",
)

# 存在实质技术/游戏/安全/AI/开源/音游讨论价值时的豁免模式（英文短词带词边界防误放行）
_HIGH_SIGNAL_TECH_RE = re.compile(
    r"(?:minecraft|模组|格雷|机械动力|开源|github|漏洞|私钥|证书|算法|架构|论文|虚拟机|音游|编程|编译器|插件|服务器"
    r"|(?<![a-z])(?:ai|mc|cve)(?![a-z]))",
    re.IGNORECASE,
)

# 宿主机外挂词表路径缓存（避免每次检查都同步反复读同一份本地词表）
_EXTRA_BLOCKLIST_CACHE: Dict[str, Tuple[int, Tuple[str, ...]]] = {}


@dataclass(frozen=True)
class ContentSafetyVerdict:
    """内容安全与 QQ 分享准入判定结果。"""

    allowed: bool
    category: str
    reason: str


def _normalize_for_scan(text: str) -> Tuple[str, str]:
    """剥离零宽字符并同时返回空白规整小写串与去空白紧凑串，抵御拆字插空绕过。"""
    cleaned = _ZERO_WIDTH_RE.sub("", str(text or ""))
    collapsed = _WS_RE.sub(" ", cleaned).strip().lower()
    compact = _WS_RE.sub("", cleaned).lower()
    return collapsed, compact


def _contains_any_term(collapsed: str, compact: str, terms: Sequence[str]) -> str:
    """检查待审文本是否命中任意特征词，优先返回最先命中的标准词。"""
    for term in terms:
        norm = term.strip().lower()
        if not norm:
            continue
        if norm in collapsed or norm.replace(" ", "") in compact:
            return term
    return ""


def _load_extra_blocklist() -> Tuple[str, ...]:
    """读取可选 ``MAIGO_EXTRA_BLOCKLIST_PATH`` 自定义敏感词文件（不入 Git，按修改时间缓存）。"""
    raw_path = os.environ.get("MAIGO_EXTRA_BLOCKLIST_PATH", "").strip()
    if not raw_path:
        return ()
    path = Path(raw_path)
    try:
        stat = path.stat()
    except OSError:
        return ()
    mtime_ns = int(stat.st_mtime_ns)
    cached = _EXTRA_BLOCKLIST_CACHE.get(raw_path)
    if cached is not None and cached[0] == mtime_ns:
        return cached[1]
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return ()
    words = tuple(
        line.strip().lower()
        for line in lines
        if line.strip() and not line.strip().startswith("#")
    )
    _EXTRA_BLOCKLIST_CACHE[raw_path] = (mtime_ns, words)
    return words


def _is_high_risk_social_url(url: str) -> bool:
    """校验链接域名是否指向高风险外网社媒（X/Twitter 及其镜像跳转域）。"""
    raw = str(url or "").strip()
    if not raw.startswith(("http://", "https://")):
        return False
    try:
        host = (urlsplit(raw).hostname or "").strip().lower()
    except ValueError:
        return False
    if not host:
        return False
    if host in _HIGH_RISK_SOCIAL_HOSTS:
        return True
    if host.endswith((".x.com", ".twitter.com", ".fxtwitter.com", ".vxtwitter.com", ".xcancel.com")):
        return True
    if host.startswith("nitter.") or ".nitter." in host:
        return True
    return False


def _scan_hard_redlines(text: str) -> Optional[ContentSafetyVerdict]:
    """扫描三类不可入库/不可出站硬红线与自定义外挂阻断词。"""
    collapsed, compact = _normalize_for_scan(text)
    if not compact:
        return None
    if _contains_any_term(collapsed, compact, _POLITICAL_SENSITIVE_TERMS):
        return ContentSafetyVerdict(
            allowed=False,
            category="political_sensitive",
            reason="内容涉及建政或敏感时政议题，已拦截",
        )
    if _contains_any_term(collapsed, compact, _CONFLICT_HATE_TERMS):
        return ContentSafetyVerdict(
            allowed=False,
            category="conflict_hate",
            reason="内容涉及地域对立、网暴开盒或群体引战，已拦截",
        )
    if _contains_any_term(collapsed, compact, _NSFW_ILLEGAL_TERMS):
        return ContentSafetyVerdict(
            allowed=False,
            category="nsfw_illegal",
            reason="内容涉及低俗色情、暴力引导或违法灰产，已拦截",
        )
    extra_terms = _load_extra_blocklist()
    if extra_terms and _contains_any_term(collapsed, compact, extra_terms):
        return ContentSafetyVerdict(
            allowed=False,
            category="custom_blocked",
            reason="内容命中自定义安全阻断词表，已拦截",
        )
    return None


def check_sighting_content(
    *,
    title: str,
    summary: str,
    reaction: str = "",
    tags: Sequence[str] = (),
    source_url: str = "",
) -> ContentSafetyVerdict:
    """判定外部见闻或留言文本是否符合入库安全基准。

    触发条件：见闻入库前或留言写入前调用；
    执行顺序：先扫描政治/引战/色暴违法及自定义硬红线（命中即拒绝入库）-> 再识别悲痛悼念/讣告
    （允许仅作背景存底检索，上层须强制关闭主动推送浮起）-> 其余返回安全通过。
    """
    joined = " ".join(part for part in (title, summary, reaction, " ".join(tags), source_url) if part)
    redline = _scan_hard_redlines(joined)
    if redline is not None:
        return redline

    collapsed, compact = _normalize_for_scan(" ".join(p for p in (title, summary, reaction, " ".join(tags)) if p))
    if _contains_any_term(collapsed, compact, _TRAGEDY_OBITUARY_TERMS):
        return ContentSafetyVerdict(
            allowed=True,
            category="tragedy_obituary",
            reason="悲痛悼念或讣告资讯仅作低敏背景存底，禁止主动推群或浮起话题",
        )
    return ContentSafetyVerdict(allowed=True, category="safe", reason="")


def check_qq_board_share(
    *,
    source_branch: str,
    summary: str,
    reaction: str = "",
    links: Sequence[Tuple[str, str]] = (),
) -> ContentSafetyVerdict:
    """评估留言板投递往 QQ 端（``maibot``）的内容准入资格。

    触发条件：贴留言目标包含 ``maibot`` 或投影未读留言给 QQ 端时调用；
    执行顺序：硬红线 -> X/Twitter 外网高风险源 -> 悲痛悼念 -> 无技术/高信号价值的纯搞笑水视频。
    """
    link_titles = " ".join(title for _url, title in links if title)
    link_urls = " ".join(url for url, _title in links if url)
    joined = " ".join(part for part in (summary, reaction, link_titles, link_urls) if part)

    redline = _scan_hard_redlines(joined)
    if redline is not None:
        return redline

    src_norm = (source_branch or "").strip().lower()
    if src_norm in _HIGH_RISK_SOCIAL_BRANCHES or any(_is_high_risk_social_url(url) for url, _ in links):
        return ContentSafetyVerdict(
            allowed=False,
            category="high_risk_social_source",
            reason="高风险外网社媒源严禁经由留言板主动搬运至 QQ 群",
        )

    collapsed, compact = _normalize_for_scan(" ".join(p for p in (summary, reaction, link_titles) if p))
    if _contains_any_term(collapsed, compact, _TRAGEDY_OBITUARY_TERMS):
        return ContentSafetyVerdict(
            allowed=False,
            category="tragedy_obituary",
            reason="悲痛悼念与讣告资讯不主动搬运至 QQ 群",
        )

    # 纯搞笑水视频、方言空耳混剪仅允许后台自己提取认知，严禁直接当搬运素材往群里甩
    if _contains_any_term(collapsed, compact, _COMEDY_SHARE_TERMS) and not (
        _HIGH_SIGNAL_TECH_RE.search(collapsed) or _HIGH_SIGNAL_TECH_RE.search(compact)
    ):
        return ContentSafetyVerdict(
            allowed=False,
            category="low_value_comedy_share",
            reason="纯搞笑水视频与方言混剪仅允许在见闻库提炼背景认知，禁止推往 QQ 群刷屏",
        )

    return ContentSafetyVerdict(allowed=True, category="safe", reason="")


def is_safe_for_qq_projection(
    *,
    title: str = "",
    summary: str = "",
    reaction: str = "",
    source_url: str = "",
) -> bool:
    """供 ``ViewProjector`` 对出口至 QQ 端的近期话题与见闻执行兜底硬红线过滤。"""
    joined = " ".join(part for part in (title, summary, reaction, source_url) if part)
    return _scan_hard_redlines(joined) is None
