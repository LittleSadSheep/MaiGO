"""FastAPI 应用装配、生命周期管理与看板静态产物托管。"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from pathlib import Path
from typing import AsyncIterator, List, Optional, Tuple

from fastapi import FastAPI, Request
from fastapi.exception_handlers import (
    http_exception_handler as default_http_exception_handler,
    request_validation_exception_handler as default_request_validation_handler,
)
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.routing import Route

from maigo.config import MaiGOConfig
from maigo.container import MaiGOContext, build_context
from maigo.core import EmbeddingClient
from maigo.core.digest_rules import SynthesisLLMClient
from maigo.core.interactions import note_interaction
from maigo.runtime import ClockMs, get_logger, now_ms
from maigo.server.interactions_middleware import InteractionLogMiddleware, branch_id_from_body
from maigo.server.mcp import build_mcp_components
from maigo.server.routes import (
    board_router,
    dashboard_router,
    media_router,
    public_router,
    sessions_router,
    sync_router,
)

logger = get_logger("server.app")


def _format_validation_errors(exc: RequestValidationError) -> str:
    """把请求体校验错误拼成一句往来记录的原因：只取字段位置与原因，不碰提交上来的值。

    请求体可以按几种结构解析时（单条事件或一批事件），框架会把每种结构的错误都列出来，
    其中“多出了不允许的字段”多半是另一种结构带来的噪音：只要还有别的错误，就只留别的。
    """
    errors = exc.errors()
    others = [err for err in errors if err.get("type") != "extra_forbidden"]
    pieces: List[str] = []
    for err in (others or errors)[:5]:
        loc = list(err.get("loc", ()))
        # 首段是“请求体、查询参数”这类来源标记，不算字段位置
        if loc and str(loc[0]) in ("body", "query", "path", "header"):
            loc = loc[1:]
        parts: List[str] = []
        for item in loc:
            if isinstance(item, int):
                # 列表下标接在前一段上，写成 events[0] 的样子
                if parts:
                    parts[-1] += f"[{item}]"
            else:
                parts.append(str(item))
        pieces.append(f"{'.'.join(parts) or '请求体本身'}：{err.get('msg', '校验失败')}")
    return "；".join(pieces)


def create_app(
    config: Optional[MaiGOConfig] = None,
    *,
    clock_ms: ClockMs = now_ms,
    llm_client: Optional[SynthesisLLMClient] = None,
    embedding_client: Optional[EmbeddingClient] = None,
) -> FastAPI:
    """创建并装配完整的 MaiGO FastAPI + MCP ASGI 应用。"""
    cfg = config or MaiGOConfig()
    ctx: MaiGOContext = build_context(
        cfg,
        clock_ms=clock_ms,
        llm_client=llm_client,
        embedding_client=embedding_client,
    )
    mcp_manager, mcp_endpoint = build_mcp_components(ctx)

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        await ctx.db.initialize()
        # 数据库就绪后先启动往来记录器再启动整理引擎，保证启动期间的往来也能落库
        ctx.interactions.start()
        ctx.bg_synthesizer.start()
        async with mcp_manager.run():
            logger.info(f"MaiGO 服务已启动: http://{cfg.host}:{cfg.port}")
            try:
                yield
            finally:
                # 停机顺序：先停整理引擎，再停往来记录器（把队列里剩下的写完），最后关库
                await ctx.bg_synthesizer.stop()
                await ctx.interactions.stop()
                await ctx.db.close()
                logger.info("MaiGO 服务已安全停止")

    app = FastAPI(title="MaiGO", version="0.2.0", lifespan=lifespan)
    app.state.maigo_ctx = ctx

    @app.exception_handler(RequestValidationError)
    async def _validation_error_handler(request: Request, exc: RequestValidationError) -> JSONResponse:
        """请求体校验不过：给往来记录补上是哪个端、哪个字段出了什么错，响应照 FastAPI 默认的给。

        请求体在进路由之前就已经读过并解析好，这里只从里面取端标识一个字段。
        """
        hint = branch_id_from_body(getattr(exc, "body", None))
        note_interaction(branch_id=hint or None, detail=_format_validation_errors(exc))
        return await default_request_validation_handler(request, exc)

    @app.exception_handler(StarletteHTTPException)
    async def _http_exception_handler(request: Request, exc: StarletteHTTPException) -> Response:
        """路由抛出的 HTTPException：往来记录补上原因文字（截到 200 字），响应照默认的给。"""
        note_interaction(detail=str(exc.detail)[:200])
        return await default_http_exception_handler(request, exc)

    # 服务最外层往来记录中间件：按路径决定记不记、记成哪种，补状态码与耗时
    app.add_middleware(InteractionLogMiddleware, interactions=ctx.interactions, clock_ms=clock_ms)

    app.include_router(public_router)
    app.include_router(sync_router)
    app.include_router(sessions_router)
    app.include_router(media_router)
    app.include_router(board_router)
    app.include_router(dashboard_router)

    # 注册精确路径与带尾斜杠路径，防止 307 重定向影响 MCP 客户端
    app.router.routes.append(Route("/mcp", endpoint=mcp_endpoint, methods=["GET", "POST", "DELETE"]))
    app.router.routes.append(Route("/mcp/", endpoint=mcp_endpoint, methods=["GET", "POST", "DELETE"]))

    _mount_dashboard_spa(app, Path(cfg.dashboard_dist_dir))
    return app


def _resolve_spa_target(resolved_dist: Path, index_file: Path, full_path: str) -> Tuple[str, Path]:
    """在工作线程中安全解析静态文件目标路径，防目录穿越且不阻塞事件循环。"""
    candidate = (resolved_dist / full_path).resolve()
    try:
        candidate.relative_to(resolved_dist)
    except ValueError:
        return "forbidden", index_file
    if candidate.is_file():
        return "file", candidate
    return "fallback", index_file


def _mount_dashboard_spa(app: FastAPI, dist_dir: Path) -> None:
    """当存在前端构建产物时托管看板静态文件并支持 SPA 回退。"""
    resolved_dist = dist_dir.resolve()
    index_file = resolved_dist / "index.html"
    if not index_file.is_file():
        return

    assets_dir = resolved_dist / "assets"
    if assets_dir.is_dir():
        app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="dashboard-assets")

    @app.get("/", include_in_schema=False)
    async def serve_root() -> FileResponse:
        return FileResponse(index_file)

    @app.get("/{full_path:path}", include_in_schema=False)
    async def serve_spa_fallback(full_path: str) -> object:
        # 绝不拦截 API 或 MCP 前缀的未命中路径
        if full_path.startswith("api/") or full_path == "api" or full_path.startswith("mcp"):
            return JSONResponse(status_code=404, content={"detail": "Not Found"})
        kind, target = await asyncio.to_thread(_resolve_spa_target, resolved_dist, index_file, full_path)
        if kind == "forbidden":
            return JSONResponse(status_code=403, content={"detail": "Forbidden"})
        return FileResponse(target)
