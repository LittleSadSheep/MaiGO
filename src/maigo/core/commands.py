"""跨端瞬时控制指令中枢（供 QQ 端唤醒或叫停常驻游戏端等短时序跨端协同使用）。

指令具有短生命周期（默认 30 秒 TTL）且不写入长期历史记忆表：
收到发起端请求 -> 立即经 SSE 广播 ``branch_command`` 给目标端 -> 若发起端指定了等待窗口，
通过 ``asyncio.Event`` 原地等待目标端回执 -> 超时仍未回执则立即标为 ``expired``，
避免离线期间积压的“喊上号”指令在数小时后重启时误把角色拉上线。
"""

from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass, replace
from typing import Any, Callable, Dict, List, Optional

from maigo.runtime import ClockMs, now_ms

EVENT_BRANCH_COMMAND = "branch_command"
DEFAULT_COMMAND_TTL_MS = 30_000
_MAX_RETAINED_COMMANDS = 100

EventNotifier = Callable[[str, Dict[str, Any]], None]


@dataclass(frozen=True)
class BranchCommand:
    """一条跨端控制指令的只读快照。"""

    command_id: str
    target_branch: str
    source_branch: str
    action: str
    reason: str
    requester: str
    source_scope: str
    visibility: str
    status: str
    outcome: str
    message: str
    created_at_ms: int
    expires_at_ms: int
    resolved_at_ms: Optional[int] = None


@dataclass
class _CommandSlot:
    """内部指令槽位：保存当前快照与同步等待事件。"""

    cmd: BranchCommand
    done: asyncio.Event


class BranchCommandHub:
    """内存态跨端控制指令中枢：负责派发、SSE 广播、超时自动失效与回执唤醒。"""

    def __init__(
        self,
        *,
        clock_ms: ClockMs = now_ms,
        notifier: Optional[EventNotifier] = None,
    ) -> None:
        self._clock_ms = clock_ms
        self._notifier = notifier
        self._slots: Dict[str, _CommandSlot] = {}
        self._order: List[str] = []

    def _prune_expired(self, now: int) -> None:
        """把超过 TTL 仍处于 pending 的指令置为 expired 并唤醒等待者。"""
        for cmd_id in list(self._order):
            slot = self._slots.get(cmd_id)
            if slot is None:
                continue
            if slot.cmd.status == "pending" and now >= slot.cmd.expires_at_ms:
                slot.cmd = replace(
                    slot.cmd,
                    status="expired",
                    outcome=slot.cmd.outcome or "expired",
                    message=slot.cmd.message or "目标端超时未响应，该指令已过期作废",
                    resolved_at_ms=now,
                )
                slot.done.set()
        while len(self._order) > _MAX_RETAINED_COMMANDS:
            oldest = self._order.pop(0)
            self._slots.pop(oldest, None)

    async def dispatch(
        self,
        *,
        target_branch: str,
        source_branch: str,
        action: str,
        reason: str = "",
        requester: str = "",
        source_scope: str = "",
        visibility: str = "group",
        wait_ms: int = 6_000,
        ttl_ms: int = DEFAULT_COMMAND_TTL_MS,
    ) -> BranchCommand:
        """派发一条定向跨端指令，并在需要时同步等待目标端回执。"""
        now = int(self._clock_ms())
        self._prune_expired(now)
        clean_target = target_branch.strip().lower()
        clean_source = source_branch.strip().lower()
        clean_action = action.strip().lower()
        eff_ttl = max(1_000, int(ttl_ms))
        cmd_id = f"cmd-{uuid.uuid4().hex[:12]}"
        cmd = BranchCommand(
            command_id=cmd_id,
            target_branch=clean_target,
            source_branch=clean_source,
            action=clean_action,
            reason=reason.strip()[:400],
            requester=requester.strip()[:128],
            source_scope=source_scope.strip()[:256],
            visibility=visibility,
            status="pending",
            outcome="",
            message="",
            created_at_ms=now,
            expires_at_ms=now + eff_ttl,
            resolved_at_ms=None,
        )
        slot = _CommandSlot(cmd=cmd, done=asyncio.Event())
        self._slots[cmd_id] = slot
        self._order.append(cmd_id)

        # 先入槽再广播 SSE，确保目标端收到通知立即查 pending 或回执时槽位已就绪
        if self._notifier is not None:
            self._notifier(
                EVENT_BRANCH_COMMAND,
                {
                    "command_id": cmd.command_id,
                    "target_branch": cmd.target_branch,
                    "source_branch": cmd.source_branch,
                    "action": cmd.action,
                    "reason": cmd.reason,
                    "requester": cmd.requester,
                    "created_at_ms": cmd.created_at_ms,
                },
            )

        if wait_ms > 0:
            try:
                await asyncio.wait_for(slot.done.wait(), timeout=wait_ms / 1000.0)
            except asyncio.TimeoutError:
                resolved_now = int(self._clock_ms())
                if slot.cmd.status == "pending":
                    # 同步等待超时后立即标为过期，避免离线积压的上号请求在很久以后突然拉起角色
                    slot.cmd = replace(
                        slot.cmd,
                        status="expired",
                        outcome="agent_offline",
                        message="游戏端未在规定时间内响应（可能未启动或暂不可达），本次请求已取消",
                        resolved_at_ms=resolved_now,
                    )
                    slot.done.set()
        return slot.cmd

    def list_pending(self, target_branch: str) -> List[BranchCommand]:
        """列出目标端当前未过期且待处理的指令（按派发先后排序）。"""
        now = int(self._clock_ms())
        self._prune_expired(now)
        clean_target = target_branch.strip().lower()
        result: List[BranchCommand] = []
        for cmd_id in self._order:
            slot = self._slots.get(cmd_id)
            if slot is not None and slot.cmd.target_branch == clean_target and slot.cmd.status == "pending":
                result.append(slot.cmd)
        return result

    def ack(
        self,
        *,
        target_branch: str,
        command_id: str,
        status: str,
        outcome: str = "",
        message: str = "",
    ) -> Optional[BranchCommand]:
        """目标端回执一条指令，更新状态并立即唤醒正在同步等待的发起端。"""
        now = int(self._clock_ms())
        self._prune_expired(now)
        slot = self._slots.get(command_id.strip())
        if slot is None or slot.cmd.target_branch != target_branch.strip().lower():
            return None
        if slot.cmd.status == "pending":
            eff_status = "rejected" if status == "rejected" else "completed"
            slot.cmd = replace(
                slot.cmd,
                status=eff_status,
                outcome=outcome.strip()[:64],
                message=message.strip()[:400],
                resolved_at_ms=now,
            )
            slot.done.set()
        return slot.cmd
