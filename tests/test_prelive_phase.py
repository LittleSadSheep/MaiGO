"""直播阶段（候场倒计时 / 正式直播 / 临时维护）与直播间链接脱敏豁免测试。"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi.testclient import TestClient

from maigo.config import MaiGOConfig
from maigo.core.privacy import sanitize_for_model
from maigo.server.app import create_app
from maigo.storage.migrations import _migrate_v10


def _ms(year: int, month: int, day: int, hour: int, minute: int = 0) -> int:
    tz = timezone(timedelta(hours=8))
    return int(datetime(year, month, day, hour, minute, tzinfo=tz).timestamp() * 1000)


class _Clock:
    def __init__(self, initial_ms: int) -> None:
        self.now_ms = initial_ms

    def __call__(self) -> int:
        return self.now_ms

    def advance(self, delta_ms: int) -> None:
        self.now_ms += delta_ms


def _build_test_client(tmp_path: Path, clock: _Clock) -> TestClient:
    cfg = MaiGOConfig(db_path=str(tmp_path / "prelive.sqlite3"))
    cfg.synthesizer.auto_background = False
    cfg.embedding.auto_index = False
    app = create_app(cfg, clock_ms=clock)
    return TestClient(app)


def _checkout(client: TestClient, clock: _Clock, *, phase: str, countdown_ms: int, stream_url: str) -> str:
    resp = client.post(
        "/api/v1/sessions/checkout",
        json={
            "branch_id": "amaidesu",
            "external_session_id": "prelive-1760000000000",
            "kind": "live",
            "visibility": "public",
            "title": "周五晚间杂谈",
            "platform": "bilibili",
            "room_id": "9001",
            "phase": phase,
            "countdown_ends_at_ms": clock() + countdown_ms,
            "stream_url": stream_url,
        },
    )
    assert resp.status_code == 200
    return resp.json()["checkout_id"]


def _context(client: TestClient) -> dict:
    resp = client.get("/api/v1/views/context", params={"branch_id": "maibot", "target_visibility": "group"})
    assert resp.status_code == 200
    return resp.json()


def test_prelive_checkout_visible_as_countdown_then_switch_to_live(tmp_path: Path) -> None:
    """候场签出后其他端看到倒计时阶段与真实直播间链接；切到正式直播时清空倒计时并回写场次标识。"""
    clock = _Clock(_ms(2026, 12, 11, 19, 55))
    with _build_test_client(tmp_path, clock) as client:
        live_url = "https://live.bilibili.com/12345678"
        checkout_id = _checkout(client, clock, phase="prelive", countdown_ms=300_000, stream_url=live_url)

        ctx = _context(client)
        assert len(ctx["active_sessions"]) == 1
        sess = ctx["active_sessions"][0]
        assert sess["phase"] == "prelive"
        assert sess["countdown_ends_at_ms"] == clock() + 300_000
        assert sess["stream_url"] == live_url
        assert "候场倒计时" in ctx["live_context"]
        assert "还有约 5 分钟正式开播" in ctx["live_context"]

        # 倒计时结束：心跳把阶段切到 live，并回写真实场次编号与正式开播时刻
        formal_start = clock() + 300_000
        clock.advance(300_000)
        hb = client.post(
            f"/api/v1/sessions/{checkout_id}/heartbeat",
            json={
                "phase": "live",
                "external_session_id": "42",
                "started_at_ms": formal_start,
            },
        )
        assert hb.status_code == 200

        ctx2 = _context(client)
        sess2 = ctx2["active_sessions"][0]
        assert sess2["phase"] == "live"
        assert sess2["countdown_ends_at_ms"] is None
        assert sess2["external_session_id"] == "42"
        assert sess2["started_at_ms"] == formal_start
        assert "候场倒计时" not in ctx2["live_context"]


def test_maintenance_phase_round_trip(tmp_path: Path) -> None:
    """直播中可切到临时维护态，其他端看到维护说明；结束后切回正式直播。"""
    clock = _Clock(_ms(2026, 12, 11, 20, 30))
    with _build_test_client(tmp_path, clock) as client:
        checkout_id = _checkout(client, clock, phase="live", countdown_ms=0, stream_url="")
        clock.advance(60_000)

        maint = client.post(f"/api/v1/sessions/{checkout_id}/heartbeat", json={"phase": "maintenance"})
        assert maint.status_code == 200
        ctx = _context(client)
        assert ctx["active_sessions"][0]["phase"] == "maintenance"
        assert "维护调整状态" in ctx["live_context"]

        back = client.post(
            f"/api/v1/sessions/{checkout_id}/heartbeat",
            json={"phase": "live", "countdown_ends_at_ms": 0},
        )
        assert back.status_code == 200
        ctx2 = _context(client)
        assert ctx2["active_sessions"][0]["phase"] == "live"
        assert "维护调整状态" not in ctx2["live_context"]


def test_sanitize_for_model_keeps_public_urls_intact() -> None:
    """公开链接里的长数字房间号不能被当成账号脱敏，链接必须保持可打开。"""
    text = "来直播间看 https://live.bilibili.com/12345678 吧，群里也有人 qq:10001"
    cleaned = sanitize_for_model(text)
    assert "https://live.bilibili.com/12345678" in cleaned
    assert "[账号已脱敏]" in cleaned


def test_migrate_v10_adds_phase_columns_and_defaults(tmp_path: Path) -> None:
    """旧库缺三列时迁移能补列，存量行默认落在正式直播阶段。"""
    conn = sqlite3.connect(tmp_path / "legacy.sqlite3")
    conn.execute(
        """
        CREATE TABLE checkout_sessions (
            checkout_id TEXT PRIMARY KEY,
            branch_id TEXT NOT NULL,
            external_session_id TEXT NOT NULL,
            kind TEXT NOT NULL DEFAULT 'live',
            title TEXT NOT NULL DEFAULT '',
            platform TEXT NOT NULL DEFAULT '',
            room_id TEXT NOT NULL DEFAULT '',
            segment_title TEXT NOT NULL DEFAULT '',
            save_id TEXT,
            visibility TEXT NOT NULL DEFAULT 'public',
            active INTEGER NOT NULL DEFAULT 1,
            started_at_ms INTEGER NOT NULL,
            last_heartbeat_ms INTEGER NOT NULL,
            ended_at_ms INTEGER,
            live_status_json TEXT NOT NULL DEFAULT '{}'
        )
        """
    )
    conn.execute(
        "INSERT INTO checkout_sessions (checkout_id, branch_id, external_session_id, started_at_ms, last_heartbeat_ms) "
        "VALUES ('legacy-1', 'amaidesu', '9', 1, 1)"
    )

    _migrate_v10(conn)

    row = conn.execute(
        "SELECT phase, countdown_ends_at_ms, stream_url FROM checkout_sessions WHERE checkout_id = 'legacy-1'"
    ).fetchone()
    assert row == ("live", None, "")
    conn.close()


def test_presence_updated_broadcasts_phase_on_checkout_and_heartbeat(tmp_path: Path) -> None:
    """SSE presence_updated 在签出与阶段变化心跳时均透出 phase / countdown_ends_at_ms / stream_url。"""
    clock = _Clock(_ms(2026, 12, 11, 21, 0))
    cfg = MaiGOConfig(db_path=str(tmp_path / "presence.sqlite3"))
    cfg.synthesizer.auto_background = False
    cfg.embedding.auto_index = False
    app = create_app(cfg, clock_ms=clock)
    frames: list[str] = []
    with TestClient(app) as client:
        ctx = app.state.maigo_ctx
        queue = ctx.broker.subscribe()
        try:
            checkout_id = _checkout(
                client,
                clock,
                phase="prelive",
                countdown_ms=300_000,
                stream_url="https://live.bilibili.com/12345678",
            )
            maint = client.post(f"/api/v1/sessions/{checkout_id}/heartbeat", json={"phase": "maintenance"})
            assert maint.status_code == 200
            back = client.post(
                f"/api/v1/sessions/{checkout_id}/heartbeat",
                json={"phase": "live", "countdown_ends_at_ms": 0},
            )
            assert back.status_code == 200
            while not queue.empty():
                frames.append(queue.get_nowait())
        finally:
            ctx.broker.unsubscribe(queue)

    presence_events = []
    for frame in frames:
        if frame.startswith("event: presence_updated\n"):
            data_line = frame.split("\ndata: ", 1)[1].strip()
            presence_events.append(json.loads(data_line))
    assert [e["phase"] for e in presence_events] == ["prelive", "maintenance", "live"]
    assert presence_events[0]["stream_url"] == "https://live.bilibili.com/12345678"
    assert presence_events[0]["countdown_ends_at_ms"] == clock() + 300_000
    assert presence_events[2]["countdown_ends_at_ms"] is None
