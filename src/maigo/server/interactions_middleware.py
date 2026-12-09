"""服务最外层的往来记录 ASGI 中间件：按路径决定记不记、记成哪种，补状态码与耗时。

纯 ASGI 类实现（不用 BaseHTTPMiddleware，它会影响流式响应）。请求开始时把要点容器放进
ContextVar 供路由补齐，请求结束后取出要点、兜底被拒的请求，并交给记录器排队落库。
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple
from urllib.parse import parse_qs

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from maigo.core.interactions import (
    KIND_OPERATOR,
    KIND_OTHER,
    STATUS_FAILED,
    STATUS_OK,
    STATUS_REJECTED,
    InteractionEntry,
    InteractionHints,
    InteractionLog,
    MonotonicFn,
    bind_request_hints,
    reset_request_hints,
)
from maigo.runtime import ClockMs, get_logger, now_ms

logger = get_logger("server.interactions_middleware")


def _status_label(status_code: Optional[int]) -> str:
    """按状态码归类往来结果：小于 400 成功，400 到 499 被拒，500 及以上失败。"""
    if status_code is None or status_code < 400:
        return STATUS_OK
    if status_code < 500:
        return STATUS_REJECTED
    return STATUS_FAILED


# 端接口路由表：(方法, 路径段序列, 往来种类)；"{*}" 匹配任意非空段
_API_ROUTES: List[Tuple[str, Tuple[str, ...], str]] = [
    ("GET", ("api", "v1", "views", "context"), "pull"),
    ("POST", ("api", "v1", "events"), "events"),
    ("POST", ("api", "v1", "archive", "ingest"), "archive"),
    ("POST", ("api", "v1", "knowledge", "ingest"), "knowledge"),
    ("POST", ("api", "v1", "topics", "{*}", "consume"), "topic"),
    ("POST", ("api", "v1", "sightings"), "topic"),
    ("GET", ("api", "v1", "views", "sightings"), "pull"),
    ("POST", ("api", "v1", "sessions", "checkout"), "checkout"),
    ("POST", ("api", "v1", "sessions", "{*}", "heartbeat"), "heartbeat"),
    ("POST", ("api", "v1", "sessions", "{*}", "checkin"), "checkin"),
    ("POST", ("api", "v1", "sessions", "active", "signals"), "signal"),
    ("POST", ("api", "v1", "sessions", "{*}", "signals"), "signal"),
    ("GET", ("api", "v1", "sessions", "{*}", "signals"), "signal"),
    ("PATCH", ("api", "v1", "sessions", "{*}", "signals", "{*}"), "signal"),
    ("POST", ("api", "v1", "promises", "{*}", "resolve"), "promise"),
    ("GET", ("api", "v1", "views", "recall"), "recall"),
    ("POST", ("api", "v1", "media"), "media"),
    ("GET", ("api", "v1", "media", "{*}"), "media"),
    ("POST", ("api", "v1", "board", "messages"), "board"),
    ("GET", ("api", "v1", "board", "materials", "{*}"), "media"),
    ("POST", ("api", "v1", "branches", "{*}", "commands"), "signal"),
    ("POST", ("api", "v1", "branches", "{*}", "commands", "{*}", "ack"), "signal"),
]


def match_api_kind(method: str, path: str) -> str:
    """按（方法，路径）查端接口路由表返回往来种类；没对上的返回 other。"""
    segments = tuple(seg for seg in path.split("/") if seg)
    for route_method, route_segments, kind in _API_ROUTES:
        if route_method != method or len(route_segments) != len(segments):
            continue
        if all(seg == "{*}" or seg == actual for seg, actual in zip(route_segments, segments, strict=False)):
            return kind
    return KIND_OTHER


def normalize_path_ids(path: str) -> str:
    """把路径里的数字段与日期段分别换成 {id} / {date}，供运营操作动作名查表。"""
    normalized = re.sub(r"/\d{4}-\d{2}-\d{2}(?=/|$)", "/{date}", path)
    return re.sub(r"/\d+(?=/|$)", "/{id}", normalized)


# 运营操作动作名表（方法, 归一化路径）-> 动作名；动态要点由个别路由自行补齐
_OPERATOR_SUMMARIES: Dict[Tuple[str, str], str] = {
    ("POST", "/api/v1/dashboard/backup"): "手动备份",
    ("POST", "/api/v1/dashboard/quick-note"): "快捷录入",
    ("POST", "/api/v1/dashboard/arcs"): "新建持续主线",
    ("PATCH", "/api/v1/dashboard/arcs/{id}"): "修改持续主线",
    ("DELETE", "/api/v1/dashboard/arcs/{id}"): "删除持续主线",
    ("POST", "/api/v1/dashboard/synthesize"): "手动整理",
    ("POST", "/api/v1/dashboard/anchors"): "新建观点或约定",
    ("PATCH", "/api/v1/dashboard/anchors/{id}"): "修改观点或约定",
    ("DELETE", "/api/v1/dashboard/anchors/{id}"): "删除一条观点或约定",
    ("POST", "/api/v1/dashboard/topics"): "录入待聊话题",
    ("PATCH", "/api/v1/dashboard/topics/{id}"): "修改待聊话题",
    ("DELETE", "/api/v1/dashboard/topics/{id}"): "删除待聊话题",
    ("POST", "/api/v1/dashboard/interests"): "新增兴趣方向",
    ("PATCH", "/api/v1/dashboard/interests/{id}"): "调整兴趣方向",
    ("DELETE", "/api/v1/dashboard/interests/{id}"): "删除兴趣方向",
    ("POST", "/api/v1/dashboard/persons"): "新建人物档案",
    ("DELETE", "/api/v1/dashboard/persons/{id}"): "删除人物档案",
    ("POST", "/api/v1/dashboard/persons/bind"): "绑定平台账号",
    ("POST", "/api/v1/dashboard/persons/unbind"): "解除绑定",
    ("POST", "/api/v1/dashboard/persons/bind-tokens"): "签发自助绑定口令",
    ("POST", "/api/v1/dashboard/persons/bind-tokens/redeem"): "核销自助绑定口令",
    ("POST", "/api/v1/dashboard/persons/candidates/{id}/approve"): "批准疑似同人候选",
    ("POST", "/api/v1/dashboard/persons/candidates/{id}/reject"): "驳回疑似同人候选",
    ("POST", "/api/v1/dashboard/persons/forget"): "跨端遗忘",
    ("POST", "/api/v1/dashboard/simulate-event"): "投递模拟事件",
    ("POST", "/api/v1/dashboard/schedule"): "新增日程规划",
    ("PATCH", "/api/v1/dashboard/schedule/{id}"): "修改日程规划",
    ("DELETE", "/api/v1/dashboard/schedule/{id}"): "删除日程规划",
    ("PUT", "/api/v1/dashboard/schedule/{id}/exceptions/{date}"): "调整定期日程单次例外",
    ("DELETE", "/api/v1/dashboard/schedule/{id}/exceptions/{date}"): "恢复定期日程单次安排",
}

# 归一化路径查不到时的兜底动作名
_OPERATOR_FALLBACK_SUMMARY = "看板操作"


def operator_summary(method: str, path: str) -> str:
    """按（方法，归一化路径）给出运营操作动作名。"""
    return _OPERATOR_SUMMARIES.get((method.upper(), normalize_path_ids(path)), _OPERATOR_FALLBACK_SUMMARY)


def branch_id_from_query(scope: Scope) -> str:
    """从查询参数里取端标识；没有就返回空串。"""
    raw = scope.get("query_string") or b""
    if isinstance(raw, str):
        raw = raw.encode("latin-1")
    query = parse_qs(bytes(raw).decode("latin-1"))
    for key in ("branch_id", "source_branch"):
        values = query.get(key)
        if values and values[0].strip():
            return values[0].strip()
    return ""


def branch_id_from_body(body: object) -> str:
    """从已经解析好的请求体里找端标识，供被拒的请求兜底。

    只看顶层的 branch_id / source_branch；批量上报时看这批事件是不是都来自同一个端。
    只取这一个字段，别的一概不看；取不到就返回空串，不去猜。
    """
    if not isinstance(body, dict):
        return ""
    for key in ("branch_id", "source_branch"):
        value = body.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    events = body.get("events")
    if isinstance(events, list) and events:
        branches = {
            item["branch_id"].strip() for item in events if isinstance(item, dict) and isinstance(item.get("branch_id"), str)
        }
        branches.discard("")
        if len(branches) == 1:
            return branches.pop()
    return ""


@dataclass
class _Decision:
    """单个请求的记录决定：mode 是 api（端接口）/ operator（看板的写操作）/ mcp，kind 是默认的往来种类。"""

    mode: str
    kind: str = ""


def decide_recording(method: str, path: str) -> Optional[_Decision]:
    """按（方法，路径）判断这个请求要不要在服务入口记录、记成哪种。

    不记的：SSE 通知流、健康检查、看板的 GET（否则往来页自己查记录又产生新记录）、
    不属于接口的路径（静态文件与页面回退）。
    """
    clean_path = path.rstrip("/") or path
    if clean_path.startswith("/api/v1/stream/") or clean_path == "/health":
        return None
    # 目标端轮询待处理指令属于高频心跳兜底，不记进往来记录避免刷屏
    if method.upper() == "GET" and clean_path.startswith("/api/v1/branches/") and clean_path.endswith("/commands/pending"):
        return None
    if clean_path == "/mcp" or clean_path.startswith("/mcp/"):
        # MCP 请求只有没进工具分发、状态码不小于 400 时才在入口记一条；工具调用自己记
        return _Decision(mode="mcp", kind="mcp")
    if not clean_path.startswith("/api/"):
        return None
    if clean_path.startswith("/api/v1/dashboard/"):
        if method.upper() == "GET":
            return None
        return _Decision(mode="operator", kind=KIND_OPERATOR)
    return _Decision(mode="api", kind=match_api_kind(method, clean_path))


class InteractionLogMiddleware:
    """在应用最外层为每个 HTTP 请求落一条往来记录（记不记由 decide_recording 决定）。"""

    def __init__(
        self,
        app: ASGIApp,
        *,
        interactions: InteractionLog,
        clock_ms: ClockMs = now_ms,
        monotonic: MonotonicFn = time.monotonic,
    ) -> None:
        self.app = app
        self._interactions = interactions
        self._clock_ms = clock_ms
        self._monotonic = monotonic

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        method = str(scope.get("method", "GET")).upper()
        path = str(scope.get("path", ""))
        decision = decide_recording(method, path)
        if decision is None:
            await self.app(scope, receive, send)
            return

        started_mono = self._monotonic()
        occurred_ms = int(self._clock_ms())
        status_code: Optional[int] = None

        async def watch_send(message: Message) -> None:
            # 只看响应开始那一帧里的状态码，帧内容原样放行
            nonlocal status_code
            if message["type"] == "http.response.start":
                status_code = int(message["status"])
            await send(message)

        hints = InteractionHints()
        token = bind_request_hints(hints)
        try:
            await self.app(scope, receive, watch_send)
        except Exception as exc:
            # 没被接住的异常：记一条失败的往来后照常往上抛，由外层统一回 500
            self._enqueue(
                decision,
                hints,
                method=method,
                path=path,
                scope=scope,
                occurred_ms=occurred_ms,
                duration_ms=int((self._monotonic() - started_mono) * 1000),
                status_code=status_code,
                forced_status=STATUS_FAILED,
                forced_detail=type(exc).__name__,
            )
            raise
        finally:
            reset_request_hints(token)

        self._enqueue(
            decision,
            hints,
            method=method,
            path=path,
            scope=scope,
            occurred_ms=occurred_ms,
            duration_ms=int((self._monotonic() - started_mono) * 1000),
            status_code=status_code,
            forced_status=None,
            forced_detail=None,
        )

    def _enqueue(
        self,
        decision: _Decision,
        hints: InteractionHints,
        *,
        method: str,
        path: str,
        scope: Scope,
        occurred_ms: int,
        duration_ms: int,
        status_code: Optional[int],
        forced_status: Optional[str],
        forced_detail: Optional[str],
    ) -> None:
        """汇总路由要点与入口兜底信息后，把一条往来记录交给记录器排队。"""
        # MCP：成功的请求（含已由工具分发自行记录的工具调用）不在入口记；
        # 只有没进工具分发、状态码不小于 400 的（令牌不对、协议握手失败）才补一条
        if decision.mode == "mcp" and (status_code is None or status_code < 400 or hints.kind):
            return

        kind = hints.kind or decision.kind
        status = forced_status or _status_label(status_code)
        detail = forced_detail if forced_detail is not None else hints.detail

        # 路由没留要点的，只在这里补一句说得清的：运营做了什么、MCP 请求被拒、
        # 没对上的接口、被转走的地址。其余留空：种类一栏已经写明是哪种往来，
        # 被拒的原因另有专门的一栏，不拿种类的叫法再凑一句。
        summary = hints.summary
        if not summary:
            if decision.mode == "operator":
                summary = operator_summary(method, path)
            elif decision.mode == "mcp":
                summary = "MCP 请求被拒"
                if status_code == 401 and not detail:
                    detail = "令牌不对"
            elif kind == KIND_OTHER:
                # 没对上的接口：404 写没有这个接口，405 写方法不支持
                if status_code == 404:
                    summary = "没有这个接口"
                elif status_code == 405:
                    summary = f"这个接口不支持 {method} 请求"
            elif status_code is not None and 300 <= status_code < 400:
                # 带尾斜杠等地址会被框架转到别的地址，没有真正处理
                summary = "被转到另一个地址"

        branch_id = hints.branch_id
        if not branch_id and decision.mode != "operator":
            branch_id = branch_id_from_query(scope)
        if decision.mode == "operator":
            # 运营在看板上的写操作固定归属运营
            branch_id = "operator"

        self._interactions.record(
            InteractionEntry(
                occurred_ms=occurred_ms,
                kind=kind,
                status=status,
                branch_id=branch_id,
                shape=hints.shape,
                scope=hints.scope,
                summary=summary,
                status_code=status_code,
                duration_ms=duration_ms,
                detail=detail,
            )
        )
