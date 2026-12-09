"""留言板用例：贴留言、把留言记成已读、读留言板与取附图。"""

from __future__ import annotations

import asyncio
import sqlite3
from dataclasses import dataclass
from typing import TYPE_CHECKING, Callable, Dict, List, Optional, Sequence, Tuple

from maigo.core.content_guard import check_qq_board_share, check_sighting_content
from maigo.core.models import (
    BoardMaterialDraft,
    BoardMaterialRow,
    BoardMessageRow,
    BoardPostResult,
    NewBoardMaterial,
    NewExperienceEvent,
)
from maigo.core.privacy import branch_label, sanitize_for_model
from maigo.runtime import ClockMs, get_logger
from maigo.storage.db import MaiGODatabase
from maigo.storage.media import DurableMediaStore, MediaStore, StoredMedia
from maigo.storage.repos import BoardRepo

if TYPE_CHECKING:
    from maigo.core.ingest import EventIngestService

logger = get_logger("core.board")

# 贴留言、留言被读之后广播的通知事件名（SSE 帧格式由 NotificationBroker 统一拼装）
EVENT_BOARD_MESSAGE = "board_message"
EVENT_BOARD_READ = "board_read"

# 一次响应最多返回几条提及本端、它还没读的留言；更早的仍留在板上，看板上看得到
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
    """把提及本端、还没读的留言写成实时动态里的几行。

    只写是谁、说了什么、有没有材料，不写链接地址：这段文字会进模型提示词，
    地址里可能带着平台账号，留给接入端从结构化字段里取。留言只是通知，
    所以标题里写明做不做由本端自己定。
    """
    if not rows:
        return []
    lines = ["【提及本端的留言（只是通知，做不做自己定）】"]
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


class BoardPostRejected(Exception):
    """贴留言被业务规则拒绝：字段定位与一句话原因由路由翻译成 HTTP 响应。

    core 层不抛 fastapi 的异常；被拒时往来记录的原因由服务入口的 HTTP 异常处理器记下。
    """

    def __init__(self, field: str, reason: str) -> None:
        super().__init__(f"{field}：{reason}")
        self.field = field
        self.reason = reason


class BoardService:
    """留言板的读写用例。"""

    def __init__(
        self,
        *,
        db: MaiGODatabase,
        clock_ms: ClockMs,
        repo: BoardRepo,
        ingest: EventIngestService,
        temp_store: MediaStore,
        durable_store: DurableMediaStore,
        notifier: Callable[[str, Dict[str, object]], None],
    ) -> None:
        self._db = db
        self._clock_ms = clock_ms
        self._repo = repo
        self._ingest = ingest
        self._temp_store = temp_store
        self._durable_store = durable_store
        self._notifier = notifier
        self._post_lock = asyncio.Lock()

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
        since_ms: Optional[int] = None,
        until_ms: Optional[int] = None,
    ) -> List[BoardMessageRow]:
        """看板读留言板：按时间倒序，带每条的提及记录与材料。"""
        return await self._db.run(
            lambda conn: self._repo.list_messages(
                conn,
                source_branch=source_branch,
                target_branch=target_branch,
                unread_only=unread_only,
                before_id=before_id,
                limit=limit,
                since_ms=since_ms,
                until_ms=until_ms,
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

    async def post_message(
        self,
        event: NewExperienceEvent,
        *,
        targets: Sequence[str],
        materials: Sequence[BoardMaterialDraft],
    ) -> BoardPostResult:
        """贴一条留言：收图片、在同一个事务里写原始事件与留言、提交后广播。

        原始事件的入库复用 ``EventIngestService.ingest_events``，登记人物互动、更新存档状态、
        刷新端在线状态、唤醒整理引擎这些副作用一个不少；留言靠它提供的同事务回调与事件一起落库，
        不会出现“事件入库了、留言没入库”的中间状态。

        处理顺序固定为：先查重 -> 收图片 -> 事务写库 -> 失败退图 -> 提交后广播。
        """
        # 贴留言一律排队进行。同一个去重编号的两次提交同时到达时（比如端等超时后重试），
        # 后到的要等先到的整条写完再查重，才能按重复提交返回已有的那条；
        # 不排队的话，后到的会去临时目录收一张已经被先到的收走的图，被误报成“图片不存在”。
        targets = [item.strip().lower() for item in targets if item.strip()]
        if not targets:
            raise BoardPostRejected(field="to", reason="至少要提及一个端")

        # 内容安全硬防线与 QQ 端准入守门（仅记拦截分类，避免敏感原文落入日志）
        link_pairs = [(item.url, item.title) for item in materials if item.kind == "link"]
        link_urls = " ".join(url for url, _title in link_pairs if url)
        base_verdict = check_sighting_content(
            title="",
            summary=event.summary,
            reaction=event.reaction,
            source_url=link_urls,
        )
        if not base_verdict.allowed:
            logger.warning(f"留言内容命中安全红线已拦截: category={base_verdict.category}")
            raise BoardPostRejected(field="content", reason=base_verdict.reason)
        if "maibot" in targets:
            qq_verdict = check_qq_board_share(
                source_branch=event.branch_id,
                summary=event.summary,
                reaction=event.reaction,
                links=link_pairs,
            )
            if not qq_verdict.allowed:
                logger.warning(f"留言投递 QQ 端被守门拦截: category={qq_verdict.category}")
                raise BoardPostRejected(field="content", reason=qq_verdict.reason)

        async with self._post_lock:
            return await self._post(event, targets, materials)

    async def _post(
        self,
        event: NewExperienceEvent,
        targets: List[str],
        materials: Sequence[BoardMaterialDraft],
    ) -> BoardPostResult:
        """排队之后的单次贴留言，步骤见 ``post_message``。"""
        # 第一步先查重：同一个端用同一个去重编号已经贴过留言的，直接返回那一条。
        # 必须在任何文件操作之前做——第二次提交时图片已被第一次收进长期目录，
        # 再去临时目录收一遍会误报“图片不存在”。
        existing = await self._find_posted(event)
        if existing is not None:
            return BoardPostResult(message=existing, deduplicated=True)

        # 第二步收图片：把每张临时图片从临时目录挪进长期目录。挪文件是磁盘读写，
        # 放进线程里做，不在事件循环里阻塞其他请求。逐张按请求里的顺序收，
        # 任何一张收不到（文件不存在或已过期）就把前面已收下的都退回去，整条按被拒处理。
        adopted: List[StoredMedia] = []
        rows: List[NewBoardMaterial] = []
        image_ordinal = 0
        for index, item in enumerate(materials):
            if item.kind == "link":
                # 链接材料只记地址与标题，不涉及文件
                rows.append(NewBoardMaterial(kind="link", url=item.url.strip(), title=item.title))
                continue
            image_ordinal += 1
            stored = await asyncio.to_thread(self._durable_store.adopt_from, self._temp_store, item.media_id.strip())
            if stored is None:
                # 收不下的都退回临时目录：请求没被接受，图片不能留在长期目录里没人引用
                await self._give_back_all(adopted)
                raise BoardPostRejected(
                    field=f"materials[{index}].media_id",
                    reason=f"第 {image_ordinal} 张图片不存在或已过期，整条留言没有贴上去",
                )
            adopted.append(stored)
            rows.append(
                NewBoardMaterial(
                    kind="image",
                    mime_type=stored.mime_type,
                    size_bytes=stored.size_bytes,
                    file_id=stored.media_id,
                )
            )

        # 第三步在同一个事务里写完原始事件和留言：留言行引用事件编号，两者必须同生同灭。
        # 贴的端照事件入库的写法记，和事件那一行一致。
        created: List[BoardMessageRow] = []

        def _write_board_in_tx(conn: sqlite3.Connection, inserted_ids: Sequence[int]) -> None:
            # 没有新插入说明去重编号已被别的普通事件占用：此时不写留言，
            # 由事务外的分支把图片退回并按被拒处理
            if not inserted_ids:
                return
            created.append(
                self._repo.create_message(
                    conn,
                    source_event_id=inserted_ids[0],
                    source_branch=event.branch_id,
                    visibility=event.visibility,
                    targets=targets,
                    materials=rows,
                    created_at_ms=int(self._clock_ms()),
                )
            )

        try:
            await self._ingest.ingest_events([event], after_event_insert=_write_board_in_tx)
        except BaseException:
            # 写库失败（事务已回滚），或者处理到一半请求被取消（比如服务停机）：
            # 把刚收进长期目录的图片退回临时目录，免得留下谁也不引用的文件；异常照常往上抛
            await self._give_back_all(adopted)
            raise

        if not created:
            # 去重编号已被一条普通事件占用，这条留言没有对应的原始事件：整条按被拒处理，图片退回
            await self._give_back_all(adopted)
            raise BoardPostRejected(
                field="idempotency_key",
                reason="去重编号已被别的事件用过，这条留言没有贴上去",
            )

        message = created[0]
        # 提交之后才广播：订阅方收到通知时库里一定已经能查到这条留言
        self._notifier(
            EVENT_BOARD_MESSAGE,
            {
                "message_id": message.id,
                "source_branch": message.source_branch,
                "targets": list(targets),
                "ts_ms": message.created_at_ms,
            },
        )
        return BoardPostResult(message=message, deduplicated=False)

    async def _find_posted(self, event: NewExperienceEvent) -> Optional[BoardMessageRow]:
        """按（端，去重编号）找这条事件已经贴过的留言。"""
        return await self._db.run(
            lambda conn: self._repo.find_by_event_key(
                conn,
                branch_id=event.branch_id,
                idempotency_key=event.idempotency_key,
            )
        )

    async def _give_back_all(self, adopted: Sequence[StoredMedia]) -> None:
        """把这次刚收进长期目录的图片都退回临时目录。"""
        for item in adopted:
            await asyncio.to_thread(self._durable_store.give_back, self._temp_store, item.media_id)
