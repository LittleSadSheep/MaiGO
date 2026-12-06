"""跨端图片的文件存储（落盘独立目录、严格体积与格式校验）。

有两种保留方式：临时中转图片按 TTL 自动过期清理，只用于直播截图发群、完成回执附凭证图等短期传图；
留言板的附图不过期，长期保留。两种都只是文件，二进制不进入 SQLite 主库，也不影响稳定背景前缀缓存。
"""

from __future__ import annotations

import re
import shutil
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Optional, Tuple

from maigo.runtime import ClockMs, get_logger, now_ms

logger = get_logger("storage.media")

_MEDIA_ID_RE = re.compile(r"^(?P<ts>\d{10,16})-[0-9a-f]{12}\.(?P<ext>jpg|png)$")


@dataclass(frozen=True)
class StoredMedia:
    """已落盘的图片元信息。"""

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


def _mime_of(ext: str) -> str:
    return "image/jpeg" if ext == "jpg" else "image/png"


def _move_file(origin: Path, target: Path) -> None:
    """在两个存储目录之间挪一个文件。同一个盘上改名一步完成；
    两个目录配在不同的盘上时改名会失败，退回先复制再删。"""
    try:
        origin.replace(target)
    except OSError:
        shutil.copyfile(origin, target)
        origin.unlink(missing_ok=True)


class MediaStore:
    """管理一个目录下的图片文件。

    触发条件：端上传图片、端下载图片、维护任务清理过期文件时调用；
    执行顺序：校验魔数与体积上限 -> 生成含毫秒时间戳的安全 media_id -> 原子落盘 -> 读取时校验过期并自动回收。
    ``ttl_hours`` 为空表示不过期。
    """

    def __init__(
        self,
        media_dir: Path | str,
        *,
        max_bytes: int = 524_288,
        ttl_hours: Optional[int] = 24,
        clock_ms: ClockMs = now_ms,
    ) -> None:
        self._dir = Path(media_dir)
        self._max_bytes = max(1024, int(max_bytes))
        self._ttl_ms = None if ttl_hours is None else max(60_000, int(ttl_hours) * 3600 * 1000)
        self._clock_ms = clock_ms

    @property
    def max_bytes(self) -> int:
        return self._max_bytes

    @property
    def dir(self) -> Path:
        return self._dir

    def _is_expired(self, created_ms: int, at_ms: int) -> bool:
        return self._ttl_ms is not None and at_ms - created_ms > self._ttl_ms

    def save_bytes(self, raw: bytes) -> StoredMedia:
        """校验图片格式与体积后原子写入目录，返回媒体元信息。"""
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
        if self._is_expired(created_ms, int(self._clock_ms())):
            try:
                target.unlink(missing_ok=True)
            except OSError as exc:
                logger.warning(f"删除过期临时媒体失败 ({clean}): {exc}")
            return None
        try:
            return target.read_bytes(), _mime_of(match.group("ext"))
        except OSError as exc:
            logger.warning(f"读取临时媒体失败 ({clean}): {exc}")
            return None

    def prune_expired(self) -> int:
        """扫描目录并清理超过 TTL 的过期文件，返回清理数量；不过期的存储直接返回 0。"""
        if self._ttl_ms is None or not self._dir.is_dir():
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
            if self._is_expired(created_ms, now):
                try:
                    item.unlink(missing_ok=True)
                    removed += 1
                except OSError as exc:
                    logger.warning(f"清理过期临时媒体失败 ({item.name}): {exc}")
        return removed

    def adopt_from(self, source: "MediaStore", media_id: str) -> Optional[StoredMedia]:
        """把另一处存储里仍然有效的一张图挪到本目录。

        贴留言时用它把临时图片收作长期保留的附图。对方那里找不到或已过期时返回空而不抛错：
        这和上传后隔得太久才来贴是同一种情况，由调用方按被拒处理。
        """
        clean = (media_id or "").strip()
        match = _MEDIA_ID_RE.fullmatch(clean)
        if match is None:
            return None
        origin = source._dir / clean
        if not origin.is_file():
            return None
        created_ms = int(match.group("ts"))
        if source._is_expired(created_ms, int(source._clock_ms())):
            return None
        self._dir.mkdir(parents=True, exist_ok=True)
        target = self._dir / clean
        _move_file(origin, target)
        return StoredMedia(
            media_id=clean,
            mime_type=_mime_of(match.group("ext")),
            size_bytes=target.stat().st_size,
            created_at_ms=created_ms,
        )

    def give_back(self, target_store: "MediaStore", media_id: str) -> None:
        """把本目录里的一张图挪回另一处存储。

        写库失败时用：刚收进来的图退回临时目录，免得留下一条谁也不引用的长期文件。
        挪不回去也不抛错，只记日志，原来的异常照常往上走。
        """
        clean = (media_id or "").strip()
        if _MEDIA_ID_RE.fullmatch(clean) is None or not (self._dir / clean).is_file():
            return
        try:
            target_store._dir.mkdir(parents=True, exist_ok=True)
            _move_file(self._dir / clean, target_store._dir / clean)
        except OSError as exc:
            logger.warning(f"退还图片到临时目录失败 ({clean}): {exc}")


class TempMediaStore(MediaStore):
    """``data/media/`` 下的短期跨端中转图片，按 TTL 过期。"""

    def __init__(
        self,
        media_dir: Path | str,
        *,
        max_bytes: int = 524_288,
        ttl_hours: int = 24,
        clock_ms: ClockMs = now_ms,
    ) -> None:
        super().__init__(media_dir, max_bytes=max_bytes, ttl_hours=ttl_hours, clock_ms=clock_ms)


class DurableMediaStore(MediaStore):
    """留言板附图的存放处，不过期。"""

    def __init__(
        self,
        media_dir: Path | str,
        *,
        max_bytes: int = 524_288,
        clock_ms: ClockMs = now_ms,
    ) -> None:
        super().__init__(media_dir, max_bytes=max_bytes, ttl_hours=None, clock_ms=clock_ms)
