"""跨端瞬时控制指令（BranchCommandHub + /api/v1/branches/*）与游戏在线态透传测试。"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest

from maigo.config import MaiGOConfig
from maigo.server.app import create_app


def _ms(year: int, month: int, day: int, hour: int, minute: int = 0) -> int:
    tz = timezone(timedelta(hours=8))
    return int(datetime(year, month, day, hour, minute, tzinfo=tz).timestamp() * 1000)


class _Clock:
    def __init__(self, initial_ms: int) -> None:
        self.now_ms = initial_ms

    def __call__(self) -> int:
        return self.now_ms


@pytest.mark.asyncio
async def test_branch_command_dispatch_wait_and_ack_roundtrip(tmp_path: Path) -> None:
    """QQ 端派发唤醒指令后阻塞等待回执，游戏端经 pending 拿到指令并 ack，发起端立即拿到真实结果。"""
    clock = _Clock(_ms(2026, 12, 9, 15, 0))
    cfg = MaiGOConfig(db_path=str(tmp_path / "cmd.sqlite3"))
    cfg.synthesizer.auto_background = False
    cfg.embedding.auto_index = False
    app = create_app(cfg, clock_ms=clock)

    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            # 订阅 SSE 队列核验 branch_command 广播
            sse_queue = app.state.maigo_ctx.broker.subscribe()
            try:

                async def _dispatch() -> httpx.Response:
                    return await client.post(
                        "/api/v1/branches/maicraft/commands",
                        json={
                            "source_branch": "maibot",
                            "action": "wake",
                            "reason": "群里有人喊 111 上号一起玩 MC（qq:123456789）",
                            "requester": "群友甲",
                            "source_scope": "group:demo-1",
                            "visibility": "group",
                            "wait_ms": 4000,
                        },
                    )

                dispatch_task = asyncio.create_task(_dispatch())

                # 等待 SSE 推送到达并核验隐私脱敏
                raw_frame = await asyncio.wait_for(sse_queue.get(), timeout=2.0)
                assert "event: branch_command" in raw_frame
                data_line = [line for line in raw_frame.splitlines() if line.startswith("data: ")][0]
                sse_payload = json.loads(data_line[len("data: ") :])
                assert sse_payload["target_branch"] == "maicraft"
                assert sse_payload["action"] == "wake"
                assert "123456789" not in sse_payload["reason"]
                cmd_id = sse_payload["command_id"]

                # 目标端拉取 pending 也能看到该指令
                pend = await client.get("/api/v1/branches/maicraft/commands/pending")
                assert pend.status_code == 200
                assert [c["command_id"] for c in pend.json()["commands"]] == [cmd_id]

                # 目标端回执已成功唤醒
                ack = await client.post(
                    f"/api/v1/branches/maicraft/commands/{cmd_id}/ack",
                    json={
                        "status": "completed",
                        "outcome": "woken",
                        "message": "已上线进入 Minecraft 服务器",
                    },
                )
                assert ack.status_code == 200
                assert ack.json()["outcome"] == "woken"

                # 发起端同步调用立刻拿到唤醒结果，且 pending 队列清空
                resp = await asyncio.wait_for(dispatch_task, timeout=2.0)
                assert resp.status_code == 200
                body = resp.json()
                assert body["status"] == "completed"
                assert body["outcome"] == "woken"
                assert "已上线" in body["message"]

                pend_after = await client.get("/api/v1/branches/maicraft/commands/pending")
                assert pend_after.json()["commands"] == []
            finally:
                app.state.maigo_ctx.broker.unsubscribe(sse_queue)


@pytest.mark.asyncio
async def test_branch_command_timeout_expires_immediately_without_stale_queue(tmp_path: Path) -> None:
    """游戏端离线未回执时，等待超时立即作废并返回 agent_offline，绝不留在队列里日后误唤醒。"""
    clock = _Clock(_ms(2026, 12, 9, 15, 10))
    cfg = MaiGOConfig(db_path=str(tmp_path / "cmd_timeout.sqlite3"))
    cfg.synthesizer.auto_background = False
    cfg.embedding.auto_index = False
    app = create_app(cfg, clock_ms=clock)

    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            resp = await client.post(
                "/api/v1/branches/maicraft/commands",
                json={
                    "source_branch": "maibot",
                    "action": "wake",
                    "reason": "上号看看",
                    "wait_ms": 80,
                },
            )
            assert resp.status_code == 200
            body = resp.json()
            assert body["status"] == "expired"
            assert body["outcome"] == "agent_offline"

            # 已过期的指令不再出现在 pending，防止重启后延迟误唤醒
            pend = await client.get("/api/v1/branches/maicraft/commands/pending")
            assert pend.json()["commands"] == []


@pytest.mark.asyncio
async def test_active_game_session_visible_to_maibot_without_triggering_live_sessions(tmp_path: Path) -> None:
    """Maicraft 签出在线期间，QQ 端能从 active_game_sessions 与 live_context 感知在玩 MC，但不进 active_sessions。"""
    clock = _Clock(_ms(2026, 12, 9, 15, 20))
    cfg = MaiGOConfig(db_path=str(tmp_path / "game_online.sqlite3"))
    cfg.synthesizer.auto_background = False
    cfg.embedding.auto_index = False
    app = create_app(cfg, clock_ms=clock)

    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            co = await client.post(
                "/api/v1/sessions/checkout",
                json={
                    "branch_id": "maicraft",
                    "external_session_id": "mc-session-1",
                    "kind": "rehearsal",
                    "visibility": "group",
                    "title": "Minecraft 服务端游玩",
                    "platform": "minecraft",
                    "save_id": "world-1",
                },
            )
            assert co.status_code == 200
            checkout_id = co.json()["checkout_id"]

            # 心跳后仍保持在线游戏态
            clock.now_ms += 60_000
            hb = await client.post(f"/api/v1/sessions/{checkout_id}/heartbeat", json={"save_id": "world-1"})
            assert hb.status_code == 200

            ctx_maibot = await client.get(
                "/api/v1/views/context",
                params={"branch_id": "maibot", "target_visibility": "group"},
            )
            assert ctx_maibot.status_code == 200
            data = ctx_maibot.json()
            assert data["active_sessions"] == []
            assert len(data["active_game_sessions"]) == 1
            assert data["active_game_sessions"][0]["branch_id"] == "maicraft"
            assert "正在 Minecraft 服务器里游玩" in data["live_context"]

            # 下线签入后，QQ 端立刻不再显示在玩 MC
            clock.now_ms += 60_000
            ci = await client.post(
                f"/api/v1/sessions/{checkout_id}/checkin",
                json={"ended_at_ms": clock.now_ms, "overview": "挖了点矿先下线歇会儿", "discarded": False},
            )
            assert ci.status_code == 200

            ctx_after = await client.get(
                "/api/v1/views/context",
                params={"branch_id": "maibot", "target_visibility": "group"},
            )
            assert ctx_after.status_code == 200
            after_data = ctx_after.json()
            assert after_data["active_game_sessions"] == []
            assert "正在 Minecraft 服务器里游玩" not in after_data["live_context"]
