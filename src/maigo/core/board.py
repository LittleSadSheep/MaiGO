"""留言板用例：把留言记成已读、读留言板与取附图。"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Callable, Dict, List, Optional, Sequence, Tuple

from maigo.core.models import BoardMaterialRow, BoardMessageRow
from maigo.core.privacy import branch_label, sanitize_for_model
from maigo.runtime import ClockMs, get_logger
from maigo.storage.db import MaiGODatabase
from maigo.storage.media import DurableMediaStore
from maigo.storage.repos import BoardRepo

logger = get_logger("core.board")

# 留言被读之后广播的通知事件名（SSE 帧格式由 NotificationBroker 统一拼装）
EVENT_BOARD_READ = "board_read"

# 一次响应最多返回几条点名给本端、它还没读的留言；更早的仍留在板上，看板上看得到
BOARD_UNREAD_LIMIT = 8
# 实时动态的文字里最多写出几条留言，免得挤占单轮请求
BOARD_LIVE_LINE_LIMIT = 5
# 实时动态里每条留言的概括与想法各留多少字
_LIVE_SUMMARY_CHARS = 200
_LIVE_REACTION_CHARS = 120


@dataclass(frozen=True)
class BoardMaterialProjection:
    """投影给接入端的一条留言材料。"""

    kind: str
    url: str
    title: str
    material_id: Optional[int]
    mime_type: str


@dataclass(frozen=True)
class BoardMessageProjection:
    """投影给接入端的留言条目（文字已脱敏）。"""

    id: int
    source_branch: str
    kind: str
    summary: str
    reaction: str
    created_at_ms: int
    materials: List[BoardMaterialProjection]


def to_projection(row: BoardMessageRow, known_external_ids: Sequence[str]) -> BoardMessageProjection:
    """把一条留言转成给接入端的条目：文字脱敏，图片只给材料编号。

    链接地址原样给出、不过脱敏：脱敏会把网址里的长数字串当成账号抹掉，链接就打不开了。
    地址是贴留言的端有意分享的定位信息，谁能看到这条留言由它的可见范围决定。
    """
    return BoardMessageProjection(
        id=row.id,
        source_branch=row.source_branch,
        kind=row.kind,
        summary=sanitize_for_model(row.summary, known_external_ids),
        reaction=sanitize_for_model(row.reaction, known_external_ids),
        created_at_ms=row.created_at_ms,
        materials=[
            BoardMaterialProjection(
                kind=item.kind,
                url=item.url,
                title=sanitize_for_model(item.title, known_external_ids),
                material_id=item.id if item.kind == "image" else None,
                mime_type=item.mime_type,
            )
            for item in row.materials
        ],
    )


def render_live_lines(rows: Sequence[BoardMessageRow], known_external_ids: Sequence[str]) -> List[str]:
    """把点名给本端、还没读的留言写成实时动态里的几行。

    只写是谁、说了什么、有没有材料，不写链接地址：这段文字会进模型提示词，
    地址里可能带着平台账号，留给接入端从结构化字段里取。留言只是通知，
    所以标题里写明做不做由本端自己定。
    """
    if not rows:
        return []
    lines = ["【点名给本端的留言（只是通知，做不做自己定）】"]
    for row in rows[:BOARD_LIVE_LINE_LIMIT]:
        parts = [sanitize_for_model(row.summary, known_external_ids)[:_LIVE_SUMMARY_CHARS]]
        reaction = sanitize_for_model(row.reaction, known_external_ids).strip()
        if reaction:
            parts.append(f"想法：{reaction[:_LIVE_REACTION_CHARS]}")
        link_titles = [
            sanitize_for_model(item.title, known_external_ids).strip()
            for item in row.materials
            if item.kind == "link"
        ]
        for title in link_titles[:3]:
            parts.append(f"附链接：{title}" if title else "附链接一条")
        image_count = sum(1 for item in row.materials if item.kind == "image")
        if image_count:
            parts.append(f"附图 {image_count} 张")
        lines.append(f"- [留言 #{row.id} · {branch_label(row.source_branch)}] " + "；".join(parts))
    return lines


class BoardService:
    """留言板的读写用例。"""

    def __init__(
        self,
        *,
        db: MaiGODatabase,
        clock_ms: ClockMs,
        repo: BoardRepo,
        durable_store: DurableMediaStore,
        notifier: Callable[[str, Dict[str, object]], None],
    ) -> None:
        self._db = db
        self._clock_ms = clock_ms
        self._repo = repo
        self._durable_store = durable_store
        self._notifier = notifier

    async def mark_read(
        self,
        *,
        message_ids: Sequence[int],
        target_branch: str,
        checkout_id: str = "",
    ) -> int:
        """把刚放进某个端响应里的留言记成已读；事务提交后再广播，看板据此更新“谁读了”。"""
        if not message_ids:
            return 0
        now = int(self._clock_ms())
        target_branch = target_branch.strip().lower()
        count = await self._db.run(
            lambda conn: self._repo.mark_read(
                conn,
                message_ids=list(message_ids),
                target_branch=target_branch,
                read_at_ms=now,
                checkout_id=checkout_id,
            )
        )
        if count > 0:
            self._notifier(
                EVENT_BOARD_READ,
                {"target_branch": target_branch, "count": count, "ts_ms": now},
            )
        return count

    async def list_messages(
        self,
        *,
        source_branch: Optional[str] = None,
        target_branch: Optional[str] = None,
        unread_only: bool = False,
        before_id: Optional[int] = None,
        limit: int = 50,
    ) -> List[BoardMessageRow]:
        """看板读留言板：按时间倒序，带每条的点名记录与材料。"""
        return await self._db.run(
            lambda conn: self._repo.list_messages(
                conn,
                source_branch=source_branch,
                target_branch=target_branch,
                unread_only=unread_only,
                before_id=before_id,
                limit=limit,
            )
        )

    async def read_material(self, material_id: int) -> Optional[Tuple[BoardMaterialRow, bytes]]:
        """取一条留言附图的内容；不是图片或文件已经不在了返回空，并把编号记进日志。"""
        row = await self._db.run(lambda conn: self._repo.get_material(conn, material_id))
        if row is None or row.kind != "image" or not row.file_id:
            return None
        found = await asyncio.to_thread(self._durable_store.read_bytes, row.file_id)
        if found is None:
            logger.warning(f"留言 #{row.message_id} 的附图文件不在了（材料 #{row.id}，文件 {row.file_id}）")
            return None
        return row, found[0]

