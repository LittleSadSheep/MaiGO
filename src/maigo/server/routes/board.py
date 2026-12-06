"""留言板 HTTP 路由（``/api/v1/board``）：贴留言与取留言附图。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Response

from maigo.core.board import BoardPostRejected
from maigo.core.interactions import KIND_BOARD, KIND_MEDIA, note_interaction
from maigo.core.models import BoardMaterialDraft
from maigo.core.privacy import branch_label
from maigo.server.auth import CtxDep, require_auth
from maigo.server.schemas import BoardMessageIn, BoardPostOut, to_new_event

router = APIRouter(dependencies=[Depends(require_auth)])


@router.post("/api/v1/board/messages", response_model=BoardPostOut)
async def post_board_message(payload: BoardMessageIn, ctx: CtxDep) -> BoardPostOut:
    """贴一条留言：写成一条原始事件并常驻留言板，点名给别的端。"""
    # 往来先补种类和贴留言的端；被拒时原因由异常处理器按抛出的说明记录，留言正文不入往来记录
    note_interaction(kind=KIND_BOARD, branch_id=payload.branch_id.strip())
    try:
        # 到这一步只剩请求模型；转成核心层的事件与材料再交给用例，核心层不认识接口层的类型
        result = await ctx.board.post_message(
            to_new_event(payload),
            targets=payload.to,
            materials=[
                BoardMaterialDraft(kind=item.kind, media_id=item.media_id, url=item.url, title=item.title)
                for item in payload.materials
            ],
        )
    except BoardPostRejected as exc:
        # 业务规则拒绝回 400：原因带上字段位置与一句话说明，往来记录同享这段文字
        raise HTTPException(status_code=400, detail=f"{exc.field}：{exc.reason}") from exc
    # 往来要点只记编号与点名了哪些端，绝不出现留言正文、链接地址与图片内容。
    # 重复提交时在末尾写明返回的是已有的那条，排障时才分得清是重试还是又贴了一条
    targets = "、".join(branch_label(target) for target in payload.to)
    summary = f"贴留言 #{result.message.id} · 点名 {targets}"
    if result.deduplicated:
        summary += " · 重复提交"
    note_interaction(kind=KIND_BOARD, summary=summary)
    return BoardPostOut(
        ok=True,
        message_id=result.message.id,
        event_id=result.message.source_event_id,
        deduplicated=result.deduplicated,
    )


@router.get("/api/v1/board/materials/{material_id}")
async def read_board_material(material_id: int, ctx: CtxDep) -> Response:
    """取一条留言附图的图片字节；不是图片或文件已经不在了回 404。"""
    # 往来先补种类；材料编号不存在被拒时原因由异常处理器记录
    note_interaction(kind=KIND_MEDIA)
    found = await ctx.board.read_material(material_id)
    if found is None:
        raise HTTPException(status_code=404, detail="留言附图不存在或已不是图片")
    row, data = found
    note_interaction(kind=KIND_MEDIA, summary="取留言附图")
    return Response(content=data, media_type=row.mime_type or "application/octet-stream")
