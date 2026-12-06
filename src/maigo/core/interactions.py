"""往来记录器：排队落库、节流实时通知与看板查询，以及路由补要点的请求上下文。

往来记录（``interaction_log``）只追加，记各端与 MaiGO 之间每一次往来的时间、种类、要点与结果，
不含任何上报原文、提示词、检索词、账号或口令。
"""

from __future__ import annotations

import asyncio
import sqlite3
import time
from collections import deque
from contextvars import ContextVar, Token
from dataclasses import dataclass
from typing import Callable, Deque, Dict, List, Optional, Sequence, Tuple

from maigo.core.models import InteractionEntry, InteractionSummary
from maigo.runtime import ClockMs, get_logger, now_ms
from maigo.storage import MaiGODatabase
from maigo.storage.repos import InteractionRepo

logger = get_logger("core.interactions")

# 往来种类的取值；中文叫法只在看板 labels 里维护一份
KIND_PULL = "pull"
KIND_HEARTBEAT = "heartbeat"
KIND_EVENTS = "events"
KIND_ARCHIVE = "archive"
KIND_KNOWLEDGE = "knowledge"
KIND_TOPIC = "topic"
KIND_CHECKOUT = "checkout"
KIND_CHECKIN = "checkin"
KIND_SIGNAL = "signal"
KIND_PROMISE = "promise"
KIND_RECALL = "recall"
KIND_MCP = "mcp"
KIND_MEDIA = "media"
KIND_BOARD = "board"
KIND_SYNTHESIS = "synthesis"
KIND_OPERATOR = "operator"
KIND_OTHER = "other"

# 往来结果取值与中文叫法
STATUS_OK = "ok"
STATUS_REJECTED = "rejected"
STATUS_FAILED = "failed"

# 信令种类与状态的中文叫法（供要点拼接用，口径同看板）
SIGNAL_KIND_LABELS: Dict[str, str] = {
    "action": "行动托付",
    "idea": "轻量点子",
    "note": "备忘",
    "post": "主动群发",
}
SIGNAL_STATUS_LABELS: Dict[str, str] = {
    "pending": "待处理",
    "delivered": "已送达",
    "accepted": "已答应去办",
    "done": "已完成",
    "deferred": "暂缓",
    "expired": "已延至下场",
}

# 观点与约定状态的中文叫法（供运营操作要点拼接用）
ANCHOR_STATUS_LABELS: Dict[str, str] = {
    "active": "生效中",
    "superseded": "已取代",
    "open": "待兑现",
    "closed": "已兑现",
    "stale": "已过期",
    "void": "已作废",
}


@dataclass
class InteractionHints:
    """当前请求的往来要点：路由处理过程中逐步补齐，请求结束后由服务入口统一取出。

    字段含义与表列一一对应；路由没补的项由服务入口按路径兜底。
    """

    kind: str = ""
    branch_id: str = ""
    shape: str = ""
    scope: str = ""
    summary: str = ""
    detail: str = ""


_hints_var: ContextVar[Optional[InteractionHints]] = ContextVar("maigo_interaction_hints", default=None)


def bind_request_hints(hints: InteractionHints) -> Token:
    """把一个空的要点容器设为“当前请求的”，返回事后还原用的凭据。服务入口在请求开始时调用。"""
    return _hints_var.set(hints)


def reset_request_hints(token: Token) -> None:
    """请求结束后把“当前请求的”要点容器还原成进来之前的状态。"""
    _hints_var.reset(token)


def note_interaction(
    *,
    kind: Optional[str] = None,
    branch_id: Optional[str] = None,
    shape: Optional[str] = None,
    scope: Optional[str] = None,
    summary: Optional[str] = None,
    detail: Optional[str] = None,
) -> None:
    """在路由处理过程中补当前请求的往来要点；请求之外（无请求在处理）是空操作。

    只覆盖显式传入的字段，便于路由先补种类与归属端、结果出来后再补要点。
    """
    hints = _hints_var.get()
    if hints is None:
        return
    if kind is not None:
        hints.kind = kind
    if branch_id is not None:
        hints.branch_id = branch_id
    if shape is not None:
        hints.shape = shape
    if scope is not None:
        hints.scope = scope
    if summary is not None:
        hints.summary = summary
    if detail is not None:
        hints.detail = detail


MonotonicFn = Callable[[], float]

# 节流通知的事件名（SSE 帧格式由 NotificationBroker 统一拼装）
EVENT_INTERACTION_LOGGED = "interaction_logged"

# 节流通知的最小间隔秒数：两秒内多次落库只发一次通知，剩下的记为欠账不漏发
NOTIFY_INTERVAL_S = 2.0


class InteractionLog:
    """往来记录器：``record`` 只入内存队列，后台协程批量落库并节流通知看板。

    - ``record`` 在事件循环里被调用，绝不做磁盘读写；
    - ``flush`` 把队列里的全部写进库（一次事务），供测试与停机时直接调用；
    - 没有启动后台协程时 ``record`` 照样排队，不报错；
    - 写库失败时记带上下文的错误日志并丢掉这一批，不拖垮服务。
    """

    def __init__(
        self,
        db: MaiGODatabase,
        *,
        clock_ms: ClockMs = now_ms,
        notifier: Optional[Callable[[str, Dict[str, object]], None]] = None,
        repo: Optional[InteractionRepo] = None,
        monotonic: MonotonicFn = time.monotonic,
        notify_interval_s: float = NOTIFY_INTERVAL_S,
    ) -> None:
        self._db = db
        self._clock_ms = clock_ms
        self._notifier = notifier
        self._repo = repo or InteractionRepo(clock_ms=clock_ms)
        self._monotonic = monotonic
        # 两次通知之间的最小间隔；测试里可以调小，让真实的后台循环很快走完一个节流窗口
        self._notify_interval_s = notify_interval_s
        self._queue: Deque[InteractionEntry] = deque()
        self._wakeup = asyncio.Event()
        self._task: Optional[asyncio.Task[None]] = None
        self._stopped = False
        # 初值往前拨一个间隔，让启动后的第一批记录能立刻通知
        self._last_notify_at = monotonic() - notify_interval_s
        self._owed_notify_count = 0

    def record(self, entry: InteractionEntry) -> None:
        """把一条往来记录放进内存队列并立刻返回（事件循环内调用，不做任何磁盘读写）。"""
        self._queue.append(entry)
        # 立刻唤醒后台协程，让看板的实时通知尽量跟手
        self._wakeup.set()

    async def flush(self) -> int:
        """把队列里的全部记录写进库（一次事务），返回写出的条数；写库失败丢掉这一批。"""
        if not self._queue:
            return 0
        batch: List[InteractionEntry] = []
        while self._queue:
            batch.append(self._queue.popleft())
        try:
            count = await self._db.run(lambda conn: self._repo.insert_batch(conn, batch))
        except Exception as exc:
            logger.error(f"往来记录批量落库失败，丢弃 {len(batch)} 条: {exc}", exc_info=True)
            return 0
        return count

    def start(self) -> None:
        """启动后台落库协程（幂等）。"""
        if self._task is not None and not self._task.done():
            return
        self._stopped = False
        self._task = asyncio.create_task(self._loop(), name="maigo.interaction-log")

    async def stop(self) -> None:
        """停止后台协程并把队列里剩下的记录写完，保证最后几条不丢。"""
        # 不硬取消协程：取消只能停住等结果的协程，停不住工作线程里正在进行的写入，
        # 接下来的关库会和那个线程撞在一起，正在写的这一批就丢了。
        # 所以先告诉循环停下，等它把手上这一批写完并提交，再补写队列里剩下的。
        self._stopped = True
        self._wakeup.set()
        task = self._task
        self._task = None
        if task is not None:
            await asyncio.gather(task, return_exceptions=True)
        await self.flush()

    def _notify(self, count: int) -> None:
        """向看板广播一条往来更新通知（非阻塞）。"""
        if self._notifier is None:
            return
        try:
            self._notifier(EVENT_INTERACTION_LOGGED, {"count": int(count)})
        except Exception as exc:
            logger.warning(f"往来更新通知发送失败: {exc}")

    def _seconds_until_notify(self) -> Optional[float]:
        """距离下一次允许通知还要等多久；现在就可以通知时返回 None。"""
        remaining = self._notify_interval_s - (self._monotonic() - self._last_notify_at)
        return None if remaining <= 0 else remaining

    def _settle_notification(self, written_count: int) -> None:
        """一次落库之后结算通知：过了间隔就把欠着的和这次的一起发，否则记作欠账等下次。

        写库本身从不等待，只有通知被节流，所以页面上的记录最多晚一个间隔出现。
        """
        if written_count <= 0 and self._owed_notify_count <= 0:
            return
        if self._seconds_until_notify() is None:
            self._notify(self._owed_notify_count + written_count)
            self._owed_notify_count = 0
            self._last_notify_at = self._monotonic()
        else:
            self._owed_notify_count += written_count

    async def _loop(self) -> None:
        """后台落库循环：有排队的就写；通知最多隔一个间隔发一次，欠着的到点补发。

        每一轮只做三件事：等（有新记录排进来，或者欠着的通知到了可以发的时间）、写库、结算通知。
        等待必须真的让出事件循环，否则节流窗口内会让整个服务停摆。
        """
        while not self._stopped:
            try:
                await asyncio.wait_for(self._wakeup.wait(), timeout=self._seconds_until_notify())
            except asyncio.TimeoutError:
                pass
            self._wakeup.clear()
            if self._stopped:
                return
            try:
                self._settle_notification(await self.flush())
            except Exception as exc:
                logger.error(f"往来记录后台协程异常: {exc}", exc_info=True)

    # ---- 查询（委托仓储，事务由 db.run 承载） ----

    async def list_entries(
        self,
        *,
        since_ms: int,
        until_ms: int,
        branch_id: Optional[str] = None,
        kinds: Optional[Sequence[str]] = None,
        statuses: Optional[Sequence[str]] = None,
        limit: int = 300,
        before_id: Optional[int] = None,
    ) -> List[InteractionEntry]:
        """按时间从新到旧取往来记录，可按端、种类、结果与游标翻页。"""
        return await self._db.run(
            lambda conn: self._repo.list_entries(
                conn,
                since_ms=since_ms,
                until_ms=until_ms,
                branch_id=branch_id,
                kinds=kinds,
                statuses=statuses,
                limit=limit,
                before_id=before_id,
            )
        )

    async def count_entries(
        self,
        *,
        since_ms: int,
        until_ms: int,
        branch_id: Optional[str] = None,
        kinds: Optional[Sequence[str]] = None,
        statuses: Optional[Sequence[str]] = None,
        before_id: Optional[int] = None,
    ) -> int:
        """按与列表一致的过滤条件返回符合条件的总条数。"""
        return await self._db.run(
            lambda conn: self._repo.count_entries(
                conn,
                since_ms=since_ms,
                until_ms=until_ms,
                branch_id=branch_id,
                kinds=kinds,
                statuses=statuses,
                before_id=before_id,
            )
        )

    async def page_entries(
        self,
        *,
        since_ms: int,
        until_ms: int,
        branch_id: Optional[str] = None,
        kinds: Optional[Sequence[str]] = None,
        statuses: Optional[Sequence[str]] = None,
        limit: int = 300,
        before_id: Optional[int] = None,
    ) -> Tuple[List[InteractionEntry], int]:
        """一次事务里取一页往来和符合筛选条件的总数，两个数字出自同一份数据。"""

        def _query(conn: sqlite3.Connection) -> Tuple[List[InteractionEntry], int]:
            items = self._repo.list_entries(
                conn,
                since_ms=since_ms,
                until_ms=until_ms,
                branch_id=branch_id,
                kinds=kinds,
                statuses=statuses,
                limit=limit,
                before_id=before_id,
            )
            total = self._repo.count_entries(
                conn,
                since_ms=since_ms,
                until_ms=until_ms,
                branch_id=branch_id,
                kinds=kinds,
                statuses=statuses,
                before_id=before_id,
            )
            return items, total

        return await self._db.run(_query)

    async def summarize(self, *, since_ms: int, until_ms: int) -> InteractionSummary:
        """汇总一段时间里的往来概况：总数、按种类、按结果、按端与 MaiGO 自身动作计数。"""
        return await self._db.run(lambda conn: self._repo.summarize(conn, since_ms=since_ms, until_ms=until_ms))
