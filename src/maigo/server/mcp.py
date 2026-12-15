"""同端口 Streamable HTTP MCP 服务端（挂载于 ``/mcp``）。

暴露给各接入端规划器与外部通用 Agent 使用的跨端记忆读写与协同工具：
- ``maigo_recall_life``：按关键词或日期范围双通路检索跨端记忆、日程与外界见闻
- ``maigo_lookup_person``：按平台与外部 ID 查询已绑定跨端人物（脱敏、绝不泄露原账号）
- ``maigo_resolve_promise``：标记某条跨端约定已兑现或作废
- ``maigo_get_context``：拉取稳定背景、实时动态、兴趣与避坑方向及未读留言
- ``maigo_report_sighting``：上报结构化见闻入库、自动向量化并温和演化兴趣热度
- ``maigo_report_speech``：上报麦麦本人真实发出的言论与原话以归档观点与约定
- ``maigo_post_board``：在留言板上贴留言提及别的端并附链接或已上传图片
"""

from __future__ import annotations

import sqlite3
from typing import Any, Dict, List, Optional, Tuple

from mcp import types
from mcp.server.context import ServerRequestContext
from mcp.server.lowlevel import Server
from mcp.server.streamable_http_manager import StreamableHTTPASGIApp, StreamableHTTPSessionManager
from mcp.server.transport_security import TransportSecuritySettings
from starlette.responses import Response
from starlette.types import Receive, Scope, Send

from maigo.container import MaiGOContext
from maigo.core.board import BoardPostRejected
from maigo.core.context import parse_active_actors
from maigo.core.ingest import SightingRejected
from maigo.core.interactions import KIND_MCP, STATUS_FAILED, STATUS_OK, STATUS_REJECTED, InteractionEntry, note_interaction
from maigo.core.models import InterestProfileRow, NewExperienceEvent, SightingDraft
from maigo.core.privacy import branch_label, normalize_visibility
from maigo.runtime import get_logger
from maigo.server.auth import verify_token_value
from maigo.server.mcp_tools import (
    format_context_for_mcp,
    normalize_board_kind,
    normalize_epistemic,
    normalize_scope_type,
    parse_actor_refs,
    parse_board_materials,
    parse_board_targets,
    tool_definitions,
    validate_optional_http_url,
    validate_optional_iso_date,
)

logger = get_logger("server.mcp")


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
        return types.ListToolsResult(tools=tool_definitions())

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

    要点里只写固定动作名、天数、条数、端中文名与编号，绝不记录检索词、正文、原话、链接或外部账号。
    """
    started_ms = int(ctx.clock_ms())
    raw_vis = args.get("target_visibility") if "target_visibility" in args else args.get("visibility")
    vis = normalize_visibility(str(raw_vis or "public"), default="public")
    branch_id = str(args.get("branch_id") or "").strip()

    # 预先构造默认要点，确保参数被拒或未捕获异常路径也能记下清晰且脱敏的往来记录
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
    elif name == "maigo_get_context":
        summary = "拉取上下文"
    elif name == "maigo_report_sighting":
        summary = "上报见闻"
    elif name == "maigo_report_speech":
        summary = "上报本人发言"
    elif name == "maigo_post_board":
        summary = "贴留言"
    else:
        summary = "没有这个工具"
        branch_id = ""

    try:
        text, is_error, done_summary, done_scope = await _dispatch_tool_inner(ctx, name=name, args=args)
    except Exception as exc:
        # 工具执行抛异常：记一条失败往来后照常往上抛，外层仍会把异常转成错误文字。
        # 原因只写异常的类名，异常文字里可能带着调用方传进来的值。
        _record_mcp_entry(
            ctx, started_ms, kind_summary=summary, branch_id=branch_id, scope=vis,
            status=STATUS_FAILED, detail=type(exc).__name__,
        )
        raise

    final_summary = done_summary or summary
    final_scope = done_scope or vis
    if is_error:
        # 工具返回了错误文字：记被拒，原因用服务端自己的固定说明（不含调用方原始正文/账号）
        detail = "" if final_summary == "没有这个工具" else text[:200]
        _record_mcp_entry(
            ctx, started_ms, kind_summary=final_summary, branch_id=branch_id, scope=final_scope,
            status=STATUS_REJECTED, detail=detail,
        )
    else:
        _record_mcp_entry(
            ctx, started_ms, kind_summary=final_summary, branch_id=branch_id, scope=final_scope,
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


async def _dispatch_tool_inner(
    ctx: MaiGOContext, *, name: str, args: Dict[str, Any]
) -> Tuple[str, bool, str, str]:
    """执行具体 MCP 工具并返回 (回复文本, 是否错误, 往来要点, 生效可见范围)。"""
    if name == "maigo_recall_life":
        query = str(args.get("query") or "").strip()
        time_range = str(args.get("time_range") or "").strip() or None
        source = str(args.get("source") or "").strip() or None
        if not query and not time_range:
            return "请至少提供 query 关键词或 time_range 时间范围。", True, "", ""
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
        return text, False, "", vis

    if name == "maigo_lookup_person":
        platform = str(args.get("platform") or "").strip()
        external_id = str(args.get("external_id") or "").strip()
        if not platform or not external_id:
            return "platform 与 external_id 均不能为空。", True, "", ""
        vis = normalize_visibility(str(args.get("target_visibility") or "public"), default="public")
        cards = await ctx.db.run(
            lambda c: ctx.identity.build_actor_cards_sync(c, actors=[(platform, external_id)], target_visibility=vis)
        )
        if not cards:
            return "未查到该账号对应的已绑定跨端人物（可能尚未绑定或已启用遗忘保护）。", False, "", vis
        return cards[0].hint, False, "", vis

    if name == "maigo_resolve_promise":
        try:
            anchor_id = int(args.get("anchor_id") or 0)
        except (TypeError, ValueError):
            return "anchor_id 必须是整数。", True, "", ""
        status = str(args.get("status") or "").strip()
        if status not in ("closed", "void"):
            return "status 只能为 closed 或 void。", True, "", ""
        evidence = str(args.get("evidence") or "").strip()

        def _update(conn: sqlite3.Connection) -> bool:
            existing = ctx.anchors_repo.get_by_id(conn, anchor_id)
            if existing is None or existing.anchor_type != "promise":
                return False
            note = evidence or existing.note
            return ctx.anchors_repo.update(conn, anchor_id, status=status, note=note) is not None

        ok = await ctx.db.run(_update)
        if not ok:
            return f"未找到编号为 {anchor_id} 的跨端约定。", True, "", ""
        ctx.broker.publish("brief_updated", {"ts_ms": int(ctx.clock_ms())})
        verb = "已标记兑现" if status == "closed" else "已标记作废"
        return f"约#{anchor_id} {verb}。", False, "", ""

    if name == "maigo_get_context":
        return await _handle_get_context(ctx, args)

    if name == "maigo_report_sighting":
        return await _handle_report_sighting(ctx, args)

    if name == "maigo_report_speech":
        return await _handle_report_speech(ctx, args)

    if name == "maigo_post_board":
        return await _handle_post_board(ctx, args)

    return f"未知工具: {name}", True, "没有这个工具", ""


async def _handle_get_context(ctx: MaiGOContext, args: Dict[str, Any]) -> Tuple[str, bool, str, str]:
    """处理 ``maigo_get_context``：刷新端在线态、构建脱敏视图与兴趣画像，并标记本批未读留言已读。"""
    branch_id = str(args.get("branch_id") or "").strip()
    if not branch_id or len(branch_id) > 64:
        return "branch_id 不能为空且长度不得超过 64 字符。", True, "", ""
    vis = normalize_visibility(str(args.get("target_visibility") or "public"), default="public")
    include_topics = bool(args.get("include_topics", True))
    raw_limit = _int_arg(args, "topic_limit", 6)
    topic_limit = max(1, min(20, raw_limit if raw_limit is not None else 6))
    actors = parse_active_actors(str(args.get("active_actors") or ""))
    context_scope = str(args.get("context_scope") or "").strip()[:256]

    # 先更新常驻端在线心跳并顺手拉取兴趣画像与已知外部 ID（用于兴趣名称脱敏）
    def _touch_and_load(conn: sqlite3.Connection) -> Tuple[List[InterestProfileRow], List[str]]:
        ctx.sessions_repo.touch_branch(conn, branch_id=branch_id, mode="streaming", status="online")
        interests = ctx.interests_repo.list_all(
            conn, statuses=("pinned", "promoted", "active", "muted"), limit=60
        )
        known_ids = [item.external_id for item in ctx.persons_repo.list_all_identities(conn)]
        return interests, known_ids

    interests, known_ids = await ctx.db.run(_touch_and_load)
    proj = await ctx.projector.build_context(
        branch_id=branch_id,
        target_visibility=vis,
        active_actors=actors,
        include_topics=include_topics,
        include_directory=False,
        topic_limit=topic_limit,
        context_scope=context_scope,
    )
    # 与 HTTP /api/v1/views/context 口径保持一致：返回给该端的未读留言立即记为已读
    await ctx.board.mark_read(
        message_ids=[item.id for item in proj.board_messages],
        target_branch=branch_id,
    )
    rendered = format_context_for_mcp(proj, interests=interests, known_external_ids=known_ids)
    parts = ["拉取上下文"]
    if include_topics:
        parts.append(f"话题 {len(proj.fresh_topics)} 条")
    if proj.board_messages:
        parts.append(f"留言 {len(proj.board_messages)} 条")
    return rendered, False, " · ".join(parts), vis


async def _handle_report_sighting(ctx: MaiGOContext, args: Dict[str, Any]) -> Tuple[str, bool, str, str]:
    """处理 ``maigo_report_sighting``：校验字段后委托核心见闻入库用例。"""
    branch_id = str(args.get("branch_id") or "").strip()
    idem = str(args.get("idempotency_key") or "").strip()
    title = str(args.get("title") or "").strip()
    summary = str(args.get("summary") or "").strip()
    if not branch_id or len(branch_id) > 64:
        return "branch_id 不能为空且长度不得超过 64 字符。", True, "", ""
    if not idem or len(idem) > 256:
        return "idempotency_key 不能为空且长度不得超过 256 字符。", True, "", ""
    if not title or len(title) > 120:
        return "title 不能为空且长度不得超过 120 字。", True, "", ""
    if not summary or len(summary) > 1000:
        return "summary 不能为空且长度不得超过 1000 字。", True, "", ""

    scope_type, err = normalize_scope_type(args.get("scope_type"))
    if err:
        return err, True, "", ""
    epistemic, err = normalize_epistemic(args.get("epistemic"))
    if err:
        return err, True, "", ""
    event_date, err = validate_optional_iso_date(args.get("event_date"), "event_date")
    if err:
        return err, True, "", ""
    event_end_date, err = validate_optional_iso_date(args.get("event_end_date"), "event_end_date")
    if err:
        return err, True, "", ""
    source_url, err = validate_optional_http_url(args.get("source_url"), "source_url")
    if err:
        return err, True, "", ""

    raw_tags = args.get("tags")
    if raw_tags is not None and not isinstance(raw_tags, list):
        return "tags 必须是字符串数组。", True, "", ""
    tags = [str(t).strip()[:32] for t in (raw_tags or []) if str(t).strip()][:8]

    raw_cross = args.get("cross_branch_allowed")
    cross_allowed = bool(raw_cross) if raw_cross is not None else None

    raw_supersedes = args.get("supersedes_ids")
    supersedes_ids: List[int] = []
    if raw_supersedes is not None:
        if not isinstance(raw_supersedes, list):
            return "supersedes_ids 必须是整数数组。", True, "", ""
        for item in raw_supersedes[:10]:
            if isinstance(item, bool):
                return "supersedes_ids 每项必须是正整数编号。", True, "", ""
            try:
                val = int(item)
            except (TypeError, ValueError):
                return "supersedes_ids 每项必须是正整数编号。", True, "", ""
            if val > 0:
                supersedes_ids.append(val)

    try:
        result = await ctx.event_ingest.ingest_sighting(
            SightingDraft(
                idempotency_key=idem,
                branch_id=branch_id,
                title=title,
                summary=summary,
                reaction=str(args.get("reaction") or "").strip()[:1000],
                scope_type=scope_type,
                epistemic=epistemic,
                visibility=normalize_visibility(str(args.get("visibility") or "public"), default="public"),
                event_date=event_date,
                event_end_date=event_end_date,
                event_time_label=str(args.get("event_time_label") or "").strip()[:64],
                origin_scope=str(args.get("origin_scope") or "").strip()[:256],
                source_platform=str(args.get("source_platform") or "").strip()[:32],
                source_url=source_url,
                source_author=str(args.get("source_author") or "").strip()[:120],
                tags=tags,
                cross_branch_allowed=cross_allowed,
                supersedes_ids=supersedes_ids,
            )
        )
    except SightingRejected as exc:
        return f"见闻未入库（{exc.field}：{exc.reason}）。", True, f"见闻内容被拦截：{exc.reason}", ""
    status_note = "已存在（幂等判重）" if result.deduplicated else "已入库"
    sup_note = ""
    if result.superseded_ids:
        sup_refs = "、".join(f"#{sid}" for sid in result.superseded_ids)
        sup_note = f"，并已自动归档旧见闻 {sup_refs}"
    log_summary = f"上报见闻 · #{result.topic.id}" + (" · 判重" if result.deduplicated else "") + (
        f" · 取代 {len(result.superseded_ids)} 条" if result.superseded_ids else ""
    )
    return (
        f"见闻 #{result.topic.id} {status_note}（可见范围：{result.effective_visibility}{sup_note}）。",
        False,
        log_summary,
        result.effective_visibility,
    )


async def _handle_report_speech(ctx: MaiGOContext, args: Dict[str, Any]) -> Tuple[str, bool, str, str]:
    """处理 ``maigo_report_speech``：强制校验非空原话后以本人发言写入原始事件。"""
    branch_id = str(args.get("branch_id") or "").strip()
    idem = str(args.get("idempotency_key") or "").strip()
    summary = str(args.get("summary") or "").strip()
    verbatim = str(args.get("verbatim") or "").strip()
    if not branch_id or len(branch_id) > 64:
        return "branch_id 不能为空且长度不得超过 64 字符。", True, "", ""
    if not idem or len(idem) > 256:
        return "idempotency_key 不能为空且长度不得超过 256 字符。", True, "", ""
    if not summary or len(summary) > 1000:
        return "summary 不能为空且长度不得超过 1000 字。", True, "", ""
    # 防投毒硬护栏：必须携带麦麦实际发出的原文，拒绝无原话的臆造观点入账
    if not verbatim or len(verbatim) > 4000:
        return "verbatim 不能为空且长度不得超过 4000 字，仅允许上报麦麦本人真实发出的言论。", True, "", ""

    actors, err = parse_actor_refs(args.get("actors"))
    if err:
        return err, True, "", ""
    vis = normalize_visibility(str(args.get("visibility") or "public"), default="public")
    now = int(ctx.clock_ms())
    res = await ctx.event_ingest.ingest_events(
        [
            NewExperienceEvent(
                idempotency_key=idem,
                branch_id=branch_id,
                occurred_at_ms=now,
                kind="speech",
                actor_role="self",
                visibility=vis,
                context_scope=str(args.get("context_scope") or "").strip()[:256],
                actors=actors,
                summary=summary,
                verbatim=verbatim,
                reaction=str(args.get("reaction") or "").strip()[:1000],
            )
        ]
    )
    if res.deduplicated > 0 and res.accepted == 0:
        return "该本人发言记录已存在（幂等判重）。", False, "上报本人发言 · 判重 1", vis
    ev_id = res.inserted_ids[0] if res.inserted_ids else 0
    return f"本人发言已入库（事件 #{ev_id}，可见范围：{vis}）。", False, f"上报本人发言 · 入库 {res.accepted}", vis


async def _handle_post_board(ctx: MaiGOContext, args: Dict[str, Any]) -> Tuple[str, bool, str, str]:
    """处理 ``maigo_post_board``：校验提及端与附带材料后复用留言板核心用例。"""
    branch_id = str(args.get("branch_id") or "").strip()
    idem = str(args.get("idempotency_key") or "").strip()
    summary = str(args.get("summary") or "").strip()
    if not branch_id or len(branch_id) > 64:
        return "branch_id 不能为空且长度不得超过 64 字符。", True, "", ""
    if not idem or len(idem) > 256:
        return "idempotency_key 不能为空且长度不得超过 256 字符。", True, "", ""
    if not summary or len(summary) > 1000:
        return "summary 不能为空且长度不得超过 1000 字。", True, "", ""

    kind, err = normalize_board_kind(args.get("kind"))
    if err:
        return err, True, "", ""
    targets, err = parse_board_targets(args.get("to"), own_branch=branch_id)
    if err:
        return err, True, "", ""
    materials, err = parse_board_materials(args.get("links"), args.get("media_ids"))
    if err:
        return err, True, "", ""

    vis = normalize_visibility(str(args.get("visibility") or "public"), default="public")
    # 留言默认按 browsed/system 入原始事件，避免外部转帖内容被整理引擎误当成本人发言观点
    actor_role = "system" if kind == "browsed" else "self"
    event = NewExperienceEvent(
        idempotency_key=idem,
        branch_id=branch_id,
        occurred_at_ms=int(ctx.clock_ms()),
        kind=kind,
        actor_role=actor_role,
        visibility=vis,
        summary=summary,
        reaction=str(args.get("reaction") or "").strip()[:1000],
    )
    try:
        result = await ctx.board.post_message(event, targets=targets, materials=materials)
    except BoardPostRejected as exc:
        return f"{exc.field}：{exc.reason}", True, "", vis

    target_labels = "、".join(branch_label(t) for t in targets)
    log_summary = f"贴留言 #{result.message.id} · 提及 {target_labels}"
    if result.deduplicated:
        log_summary += " · 重复提交"
    note = "（重复提交，返回已有留言）" if result.deduplicated else ""
    return f"留言 #{result.message.id} 已贴出，提及：{target_labels}{note}。", False, log_summary, vis
