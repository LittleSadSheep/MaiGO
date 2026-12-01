"""跨端临时图片中转存储（落盘独立目录、严格体积与格式校验、按 TTL 自动过期清理）。

仅用于直播截图发群、完成回执附凭证图等短期跨端传图场景；二进制不进入 SQLite 主库，也不影响稳定背景前缀缓存。
"""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Optional, Tuple

from maigo.runtime import ClockMs, get_logger, now_ms

logger = get_logger("storage.media")

_MEDIA_ID_RE = re.compile(r"^(?P<ts>\d{10,16})-[0-9a-f]{12}\.(?P<ext>jpg|png)$")


@dataclass(frozen=True)
class StoredMedia:
    """已落盘的临时图片元信息。"""

    media_id: str
    mime_type: str
    size_bytes: int
    created_at_ms: int


def sniff_image_type(raw: bytes) -> Optional[Tuple[str, str]]:
    """按文件头魔数识别受支持的图片格式，返回 ``(ext, mime_type)``；不支持返回 ``None``。"""
    if len(raw) >= 3 and raw[:3] == b"\xff\xd8\xff":
        return "jpg", "image/jpeg"
    if len(raw) >= 8 and raw[:8] == b"\x89PNG\r\n\x1a\n":
        return "png", "image/png"
    return None


def is_valid_media_id(media_id: str) -> bool:
    """校验 media_id 是否符合安全文件名契约（防路径穿越与非法字符）。"""
    return bool(_MEDIA_ID_RE.fullmatch((media_id or "").strip()))


class TempMediaStore:
    """管理 ``data/media/`` 下的短期跨端中转图片文件。

    触发条件：直播端上传游戏截图、常驻社交端拉取图片发群、后台空闲维护按 TTL 清理时调用；
    执行顺序：校验魔数与体积上限 -> 生成含毫秒时间戳的安全 media_id -> 原子落盘 -> 读取时校验过期并自动回收。
    """

    def __init__(
        self,
        media_dir: Path | str,
        *,
        max_bytes: int = 524_288,
        ttl_hours: int = 24,
        clock_ms: ClockMs = now_ms,
    ) -> None:
        self._dir = Path(media_dir)
        self._max_bytes = max(1024, int(max_bytes))
        self._ttl_ms = max(60_000, int(ttl_hours) * 3600 * 1000)
        self._clock_ms = clock_ms

    @property
    def max_bytes(self) -> int:
        return self._max_bytes

    def save_bytes(self, raw: bytes) -> StoredMedia:
        """校验图片格式与体积后原子写入临时目录，返回媒体元信息。"""
        if not raw:
            raise ValueError("图片内容不能为空")
        if len(raw) > self._max_bytes:
            raise ValueError(f"图片体积超限（{len(raw)} 字节 > 上限 {self._max_bytes} 字节）")
        detected = sniff_image_type(raw)
        if detected is None:
            raise ValueError("仅支持 JPEG 或 PNG 格式图片")
        ext, mime_type = detected
        now = int(self._clock_ms())
        media_id = f"{now}-{uuid.uuid4().hex[:12]}.{ext}"
        self._dir.mkdir(parents=True, exist_ok=True)
        target = self._dir / media_id
        tmp = self._dir / f".{media_id}.tmp"
        tmp.write_bytes(raw)
        tmp.replace(target)
        return StoredMedia(
            media_id=media_id,
            mime_type=mime_type,
            size_bytes=len(raw),
            created_at_ms=now,
        )

    def read_bytes(self, media_id: str) -> Optional[Tuple[bytes, str]]:
        """按 media_id 读取未过期图片字节与 MIME 类型；不存在、非法或已过期返回 ``None``。"""
        clean = (media_id or "").strip()
        match = _MEDIA_ID_RE.fullmatch(clean)
        if match is None:
            return None
        target = self._dir / clean
        if not target.is_file():
            return None
        created_ms = int(match.group("ts"))
        now = int(self._clock_ms())
        if now - created_ms > self._ttl_ms:
            try:
                target.unlink(missing_ok=True)
            except OSError as exc:
                logger.warning(f"删除过期临时媒体失败 ({clean}): {exc}")
            return None
        mime_type = "image/jpeg" if match.group("ext") == "jpg" else "image/png"
        try:
            return target.read_bytes(), mime_type
        except OSError as exc:
            logger.warning(f"读取临时媒体失败 ({clean}): {exc}")
            return None

    def prune_expired(self) -> int:
        """扫描临时媒体目录并清理超过 TTL 的过期文件，返回清理数量。"""
        if not self._dir.is_dir():
            return 0
        now = int(self._clock_ms())
        removed = 0
        for item in self._dir.iterdir():
            if not item.is_file():
                continue
            match = _MEDIA_ID_RE.fullmatch(item.name)
            if match is None:
                continue
            created_ms = int(match.group("ts"))
            if now - created_ms > self._ttl_ms:
                try:
                    item.unlink(missing_ok=True)
                    removed += 1
                except OSError as exc:
                    logger.warning(f"清理过期临时媒体失败 ({item.name}): {exc}")
        return removed
