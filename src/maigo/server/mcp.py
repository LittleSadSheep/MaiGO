"""同端口 Streamable HTTP MCP 服务端（挂载于 ``/mcp``）。

暴露给各接入端规划器使用的跨端记忆检索与约定销账工具：
- ``maigo_recall_life``：按关键词检索跨端经历与锚点（支持可见性裁剪）
- ``maigo_lookup_person``：按平台与外部 ID 查询已绑定熟人（脱敏、绝不泄露原账号）
- ``maigo_resolve_promise``：标记某条跨端约定已兑现或作废
"""

from __future__ import annotations

import sqlite3
from typing import Any, Dict, List, Optional

from mcp import types
from mcp.server.context import ServerRequestContext
from mcp.server.lowlevel import Server
from mcp.server.streamable_http_manager import StreamableHTTPASGIApp, StreamableHTTPSessionManager
from mcp.server.transport_security import TransportSecuritySettings
from starlette.responses import Response
from starlette.types import Receive, Scope, Send

from maigo.container import MaiGOContext
from maigo.core.interactions import KIND_MCP, STATUS_FAILED, STATUS_OK, STATUS_REJECTED, InteractionEntry, note_interaction
from maigo.core.privacy import normalize_visibility
from maigo.runtime import get_logger
from maigo.server.auth import verify_token_value

logger = get_logger("server.mcp")


def _tool_definitions() -> List[types.Tool]:
    """声明暴露给规划器的三个只读/销账 MCP 工具。"""
    return [
        types.Tool(
            name="maigo_recall_life",
            description=(
                "双通路翻查麦麦的跨端记忆、日程时间表与外界见闻："
                "1) 按主题搜：传 query（实体关键词）并可配 source（来源平台如 live/qq/minecraft/bilibili/x/rss/world/schedule）与 time_range/days；"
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
                        "description": "可选：按来源平台筛选（如 live/直播间、qq/QQ群、minecraft/MC、bilibili/B站、x/X、rss/订阅、world/外界见闻、schedule/日程规划）",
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
            description="查询某个平台外部账号对应的已绑定熟人与近期跨端互动摘要（已脱敏，不含私聊与原账号）。",
            inputSchema={
                "type": "object",
                "properties": {
                    "platform": {"type": "string", "description": "平台名，如 qq / bilibili / minecraft"},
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
    ]


class AuthorizedMcpEndpoint:
    """带 Bearer 鉴权的 ASGI 入口适配器，直接托管至 FastAPI ``/mcp`` 路由。"""

    def __init__(self, session_manager: StreamableHTTPSessionManager, *, auth_token: str) -> None:
        self._asgi_app = StreamableHTTPASGIApp(session_manager)
        self._auth_token = auth_token

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers", [])}
        if not verify_token_value(self._auth_token, authorization=headers.get("authorization")):
            await Response(status_code=401, content="Unauthorized")(scope, receive, send)
            return
        await self._asgi_app(scope, receive, send)


def build_mcp_components(ctx: MaiGOContext) -> tuple[StreamableHTTPSessionManager, AuthorizedMcpEndpoint]:
    """构建无状态 JSON 响应模式的 Streamable HTTP MCP 管理器与路由入口。"""

    async def handle_list_tools(
        _req_ctx: ServerRequestContext[Any],
        _params: types.PaginatedRequestParams | None,
    ) -> types.ListToolsResult:
        return types.ListToolsResult(tools=_tool_definitions())

    async def handle_call_tool(
        _req_ctx: ServerRequestContext[Any],
        params: types.CallToolRequestParams,
    ) -> types.CallToolResult:
        name = params.name
        args: Dict[str, Any] = dict(params.arguments or {})
        try:
            text, is_error = await _dispatch_tool(ctx, name=name, args=args)
        except Exception as exc:
            logger.error(f"执行 MCP 工具失败 ({name}): {exc}", exc_info=True)
            return types.CallToolResult(
                content=[types.TextContent(type="text", text=f"工具执行出错: {exc}")],
                is_error=True,
            )
        return types.CallToolResult(
            content=[types.TextContent(type="text", text=text)],
            is_error=is_error,
        )

    server: Server[Any] = Server(
        "maigo",
        on_list_tools=handle_list_tools,
        on_call_tool=handle_call_tool,
    )
    security = TransportSecuritySettings(enable_dns_rebinding_protection=False)
    manager = StreamableHTTPSessionManager(
        app=server,
        json_response=True,
        stateless=True,
        security_settings=security,
    )
    endpoint = AuthorizedMcpEndpoint(manager, auth_token=ctx.config.auth_token)
    return manager, endpoint


async def _dispatch_tool(ctx: MaiGOContext, *, name: str, args: Dict[str, Any]) -> tuple[str, bool]:
    """分发 MCP 工具调用，并把每一次调用记成一条往来记录。

    要点里只写工具名自带的天数和编号，检索词与外部账号不进记录。
    """
    started_ms = int(ctx.clock_ms())
    vis = normalize_visibility(str(args.get("target_visibility") or "public"), default="public")
    # 要点在分发前先按工具名拼好，执行结束后按结果补状态与原因
    branch_id = str(args.get("branch_id") or "").strip()
    if name == "maigo_recall_life":
        has_time_range = bool(str(args.get("time_range") or "").strip())
        has_source = bool(str(args.get("source") or "").strip())
        summary = "回忆检索 · 按时间段" if has_time_range else f"回忆检索 · 近 {_int_arg(args, 'days', 30)} 天"
        if has_source:
            summary += " · 按来源筛选"
    elif name == "maigo_lookup_person":
        summary = "查跨端人物档案"
        branch_id = ""
    elif name == "maigo_resolve_promise":
        status = str(args.get("status") or "").strip()
        summary = "约定结案"
        anchor_id = _int_arg(args, "anchor_id", None)
        if anchor_id is not None:
            summary += f" · 约#{anchor_id}"
        if status in ("closed", "void"):
            summary += " · 标记兑现" if status == "closed" else " · 标记作废"
        branch_id = ""
    else:
        summary = "没有这个工具"
        branch_id = ""

    try:
        text, is_error = await _dispatch_tool_inner(ctx, name=name, args=args)
    except Exception as exc:
        # 工具执行抛异常：记一条失败往来后照常往上抛，外层仍会把异常转成错误文字。
        # 原因只写异常的类名，异常文字里可能带着调用方传进来的值。
        _record_mcp_entry(
            ctx, started_ms, kind_summary=summary, branch_id=branch_id, scope=vis,
            status=STATUS_FAILED, detail=type(exc).__name__,
        )
        raise
    if is_error:
        # 工具返回了错误文字：记被拒，原因用服务端自己的话。调用了一个不存在的工具时
        # 要点里已经写了“没有这个工具”，原因留空不重复，也不回写它传来的工具名
        detail = "" if summary == "没有这个工具" else text[:200]
        _record_mcp_entry(
            ctx, started_ms, kind_summary=summary, branch_id=branch_id, scope=vis,
            status=STATUS_REJECTED, detail=detail,
        )
    else:
        _record_mcp_entry(
            ctx, started_ms, kind_summary=summary, branch_id=branch_id, scope=vis,
            status=STATUS_OK, detail="",
        )
    return text, is_error


def _int_arg(args: Dict[str, Any], key: str, default: Optional[int]) -> Optional[int]:
    """取工具参数里的整数；不是整数就用默认值，记往来这件事不替调用方报错。"""
    try:
        return int(args.get(key))
    except (TypeError, ValueError):
        return default


def _record_mcp_entry(
    ctx: MaiGOContext,
    started_ms: int,
    *,
    kind_summary: str,
    branch_id: str,
    scope: str,
    status: str,
    detail: str,
) -> None:
    """把一次 MCP 工具调用记成往来记录：没有状态码，调用方带了端标识就记在它名下，没带就留空。"""
    ctx.interactions.record(
        InteractionEntry(
            occurred_ms=started_ms,
            kind=KIND_MCP,
            status=status,
            branch_id=branch_id,
            scope=scope,
            summary=kind_summary,
            status_code=None,
            duration_ms=int(ctx.clock_ms()) - started_ms,
            detail=detail,
        )
    )
    # 若正处于带往来记录中间件的 HTTP 请求中，提示入口这条 /mcp 请求已由工具分发记录，避免重复
    note_interaction(kind=KIND_MCP)


async def _dispatch_tool_inner(ctx: MaiGOContext, *, name: str, args: Dict[str, Any]) -> tuple[str, bool]:
    if name == "maigo_recall_life":
        query = str(args.get("query") or "").strip()
        time_range = str(args.get("time_range") or "").strip() or None
        source = str(args.get("source") or "").strip() or None
        if not query and not time_range:
            return "请至少提供 query 关键词或 time_range 时间范围。", True
        raw_days = args.get("days")
        days = int(raw_days) if raw_days is not None else 30
        raw_limit = args.get("limit")
        limit = int(raw_limit) if raw_limit is not None else 5
        vis = normalize_visibility(str(args.get("target_visibility") or "public"), default="public")
        branch_id = str(args.get("branch_id") or "").strip() or None
        context_scope = str(args.get("context_scope") or "").strip()
        text = await ctx.projector.recall_life(
            query=query,
            days=days,
            limit=limit,
            target_visibility=vis,
            exclude_branch=branch_id,
            time_range=time_range,
            source=source,
            context_scope=context_scope,
        )
        return text, False

    if name == "maigo_lookup_person":
        platform = str(args.get("platform") or "").strip()
        external_id = str(args.get("external_id") or "").strip()
        if not platform or not external_id:
            return "platform 与 external_id 均不能为空。", True
        vis = normalize_visibility(str(args.get("target_visibility") or "public"), default="public")
        cards = await ctx.db.run(
            lambda c: ctx.identity.build_actor_cards_sync(c, actors=[(platform, external_id)], target_visibility=vis)
        )
        if not cards:
            return "未查到该账号对应的已绑定跨端熟人（可能尚未绑定或已启用遗忘保护）。", False
        return cards[0].hint, False

    if name == "maigo_resolve_promise":
        try:
            anchor_id = int(args.get("anchor_id") or 0)
        except (TypeError, ValueError):
            return "anchor_id 必须是整数。", True
        status = str(args.get("status") or "").strip()
        if status not in ("closed", "void"):
            return "status 只能为 closed 或 void。", True
        evidence = str(args.get("evidence") or "").strip()

        def _update(conn: sqlite3.Connection) -> bool:
            existing = ctx.anchors_repo.get_by_id(conn, anchor_id)
            if existing is None or existing.anchor_type != "promise":
                return False
            note = evidence or existing.note
            return ctx.anchors_repo.update(conn, anchor_id, status=status, note=note) is not None

        ok = await ctx.db.run(_update)
        if not ok:
            return f"未找到编号为 {anchor_id} 的跨端约定。", True
        ctx.broker.publish("brief_updated", {"ts_ms": int(ctx.clock_ms())})
        verb = "已标记兑现" if status == "closed" else "已标记作废"
        return f"约#{anchor_id} {verb}。", False

    return f"未知工具: {name}", True
