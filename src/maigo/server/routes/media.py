"""跨端临时媒体中转 HTTP 路由（``/api/v1/media``）。"""

from __future__ import annotations

import asyncio
import base64
import binascii

from fastapi import APIRouter, Depends, HTTPException, Response

from maigo.core.interactions import KIND_MEDIA, note_interaction
from maigo.server.auth import CtxDep, require_auth
from maigo.server.schemas import MediaUploadIn, MediaUploadOut

router = APIRouter(dependencies=[Depends(require_auth)])


@router.post("/api/v1/media", response_model=MediaUploadOut)
async def upload_media(payload: MediaUploadIn, ctx: CtxDep) -> MediaUploadOut:
    """上传一张短期跨端中转图片（JPEG/PNG，默认上限 512KB），返回 media_id 供实时信令引用。"""
    # 往来先补种类；解码或超限被拒时原因由异常处理器记录，图片内容与口令绝不入往来记录
    note_interaction(kind=KIND_MEDIA)
    raw_b64 = payload.image_base64.strip()
    if raw_b64.startswith("data:") and ";base64," in raw_b64:
        raw_b64 = raw_b64.split(";base64,", 1)[1].strip()
    try:
        raw_bytes = base64.b64decode(raw_b64, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise HTTPException(status_code=400, detail=f"图片 Base64 解码失败: {exc}") from exc

    try:
        stored = await asyncio.to_thread(ctx.media_store.save_bytes, raw_bytes)
    except ValueError as exc:
        msg = str(exc)
        status = 413 if "超限" in msg else 400
        raise HTTPException(status_code=status, detail=msg) from exc

    # 往来要点：只记图片体积，不记图片内容；不到 1 KB 的直接说不到 1 KB，不写成 0 KB
    size_text = "不到 1 KB" if stored.size_bytes < 1024 else f"{stored.size_bytes // 1024} KB"
    note_interaction(kind=KIND_MEDIA, summary=f"上传图片 {size_text}")
    return MediaUploadOut(
        ok=True,
        media_id=stored.media_id,
        mime_type=stored.mime_type,
        size_bytes=stored.size_bytes,
    )


@router.get("/api/v1/media/{media_id}")
async def download_media(media_id: str, ctx: CtxDep) -> Response:
    """按 media_id 下载未过期的跨端临时中转图片。"""
    # 往来先补种类；图片不存在被拒时原因由异常处理器记录
    note_interaction(kind=KIND_MEDIA)
    found = await asyncio.to_thread(ctx.media_store.read_bytes, media_id)
    if found is None:
        raise HTTPException(status_code=404, detail="临时媒体不存在或已过期")
    data, mime_type = found
    note_interaction(kind=KIND_MEDIA, summary="取图片")
    return Response(content=data, media_type=mime_type)
