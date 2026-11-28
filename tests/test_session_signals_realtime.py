"""场次级双向实时信令与直播近况同步（Schema v4）端到端测试。"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi.testclient import TestClient

from maigo.config import MaiGOConfig
from maigo.server.app import create_app
from maigo.storage import SCHEMA_VERSION, MaiGODatabase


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
    cfg = MaiGOConfig(db_path=str(tmp_path / "realtime.sqlite3"))
    cfg.synthesizer.auto_background = False
    cfg.embedding.auto_index = False
    app = create_app(cfg, clock_ms=clock)
    return TestClient(app)


def test_bidirectional_realtime_signal_and_live_status_flow(tmp_path: Path) -> None:
    """完整闭环：开播 -> 群聊实时托付 -> 心跳带回游标与实时近况 -> 结单回执 -> 群聊待外发列表 -> 主动发群 -> 签入转正未完成项。"""
    clock = _Clock(_ms(2026, 11, 29, 20, 0))
    with _build_test_client(tmp_path, clock) as client:
        # 1. 无活跃场次时投递行动托付：自动降级落为待兑现约定，不丢单
        off = client.post(
            "/api/v1/sessions/active/signals",
            json={
                "direction": "to_live",
                "kind": "action",
                "source_branch": "maibot",
                "source_scope": "group:demo-group-1",
                "visibility": "group",
                "requester": "群友甲",
                "content": "下次开播记得修一下刷石机",
            },
        )
        assert off.status_code == 200
        off_data = off.json()
        assert off_data["ok"] is True
        assert off_data["live"] is False
        assert off_data["saved_as_promise"] is True
        assert off_data["promise_id"] is not None

        # 2. 直播开播签出
        co = client.post(
            "/api/v1/sessions/checkout",
            json={
                "branch_id": "amaidesu",
                "external_session_id": "ep-200",
                "kind": "live",
                "visibility": "public",
                "title": "工坊实况",
                "platform": "bilibili",
                "room_id": "9001",
                "segment_title": "推进主段",
                "save_id": "save-demo-01",
            },
        )
        assert co.status_code == 200
        checkout_id = co.json()["checkout_id"]

        # 3. 播中群聊实时托付（含脱敏数字号测试）
        sig_resp = client.post(
            "/api/v1/sessions/active/signals",
            json={
                "direction": "to_live",
                "kind": "action",
                "source_branch": "maibot",
                "source_scope": "group:demo-group-1",
                "visibility": "group",
                "requester": "群友乙",
                "content": "给群友乙(qq:987654321)往仓储网络放一桶水",
                "reply_back": True,
                "idempotency_key": "relay-water-1",
            },
        )
        assert sig_resp.status_code == 200
        sig_data = sig_resp.json()
        assert sig_data["live"] is True
        assert sig_data["queued"] is True
        sig1 = sig_data["signal"]
        assert sig1["id"] > 0
        assert "987654321" not in sig1["content"]

        # 幂等重复投递不新增第二条
        dup_resp = client.post(
            "/api/v1/sessions/active/signals",
            json={
                "direction": "to_live",
                "kind": "action",
                "source_branch": "maibot",
                "source_scope": "group:demo-group-1",
                "visibility": "group",
                "requester": "群友乙",
                "content": "给群友乙(qq:987654321)往仓储网络放一桶水",
                "reply_back": True,
                "idempotency_key": "relay-water-1",
            },
        )
        assert dup_resp.status_code == 200
        assert dup_resp.json()["signal"]["id"] == sig1["id"]

        # 4. 直播端心跳带上实时游戏近况 + 游标拉取待处理事项
        clock.advance(15_000)
        hb = client.post(
            f"/api/v1/sessions/{checkout_id}/heartbeat",
            json={
                "segment_title": "推进主段",
                "last_signal_id": 0,
                "live_activity": {
                    "game": "minecraft",
                    "current_activity": "正在营地调试陶瓦磨红沙产线",
                    "recent_highlights": ["合成 CPU 拼齐跑通", "立好北站站牌"],
                },
            },
        )
        assert hb.status_code == 200
        hb_data = hb.json()
        assert len(hb_data["pending_signals"]) == 1
        assert hb_data["pending_signals"][0]["id"] == sig1["id"]

        # 再次携带新游标心跳不会重复带回旧条目
        hb2 = client.post(
            f"/api/v1/sessions/{checkout_id}/heartbeat",
            json={"last_signal_id": sig1["id"]},
        )
        assert hb2.status_code == 200
        assert hb2.json()["pending_signals"] == []

        # 5. 群聊端拉取 context：实时动态含游戏手头进度与事项状态，且不破坏稳定背景 ETag
        ctx1 = client.get("/api/v1/views/context", params={"branch_id": "maibot", "target_visibility": "group"}).json()
        assert "正在营地调试陶瓦磨红沙产线" in ctx1["live_context"]
        assert "合成 CPU 拼齐跑通" in ctx1["live_context"]
        assert "往仓储网络放一桶水" in ctx1["live_context"]
        etag1 = ctx1["brief_etag"]

        # 6. 直播端完成事项并回写 done + 主动往群里发一句动态
        done_resp = client.patch(
            f"/api/v1/sessions/{checkout_id}/signals/{sig1['id']}",
            json={"status": "done", "reply_note": "已经舀了一桶水存进营地仓储终端"},
        )
        assert done_resp.status_code == 200
        assert done_resp.json()["status"] == "done"

        post_resp = client.post(
            f"/api/v1/sessions/{checkout_id}/signals",
            json={
                "direction": "from_live",
                "kind": "post",
                "source_branch": "amaidesu",
                "target_branch": "maibot",
                "target_scope": "核心开发群",
                "visibility": "group",
                "content": "刚做出第一块合金锭，来群里报个喜！",
                "reply_back": False,
            },
        )
        assert post_resp.status_code == 200
        post_sig = post_resp.json()["signal"]

        # 7. 群聊端拉取 context 拿到两条待外发信令（完成回执 + 主动发群），且稳定背景 ETag 保持不变
        ctx2 = client.get(
            "/api/v1/views/context",
            params={"branch_id": "maibot", "target_visibility": "group", "if_brief_etag": etag1},
        ).json()
        assert ctx2["stable_unchanged"] is True
        assert "已完成" in ctx2["live_context"]
        assert "已经舀了一桶水存进营地仓储终端" in ctx2["live_context"]
        out_ids = [s["id"] for s in ctx2["pending_outbound_signals"]]
        assert sig1["id"] in out_ids
        assert post_sig["id"] in out_ids

        # 群聊端确认已外发后，不再重复出现在 pending_outbound_signals
        for sid in (sig1["id"], post_sig["id"]):
            ack = client.patch(f"/api/v1/sessions/{checkout_id}/signals/{sid}", json={"mark_notified": True})
            assert ack.status_code == 200
            assert ack.json()["notified_at_ms"] is not None
        ctx3 = client.get("/api/v1/views/context", params={"branch_id": "maibot", "target_visibility": "group"}).json()
        assert ctx3["pending_outbound_signals"] == []

        # 8. 再投递一条私聊托付与一条未完成公开托付：验证隐私隔离与下播自动转承诺
        priv_resp = client.post(
            "/api/v1/sessions/active/signals",
            json={
                "direction": "to_live",
                "kind": "action",
                "source_branch": "maibot",
                "source_scope": "private:secret-dm",
                "visibility": "private",
                "requester": "私聊好友丙",
                "content": "顺手检查仓库北门火把",
            },
        )
        assert priv_resp.status_code == 200
        # 发往公开直播的私聊托付不得携带发起人称呼，且绝不泄露到群聊 live_context
        assert priv_resp.json()["signal"]["requester"] == ""
        group_ctx = client.get(
            "/api/v1/views/context", params={"branch_id": "maibot", "target_visibility": "group"}
        ).json()
        assert "顺手检查仓库北门火把" not in group_ctx["live_context"]

        unfin = client.post(
            "/api/v1/sessions/active/signals",
            json={
                "direction": "to_live",
                "kind": "action",
                "source_branch": "maibot",
                "source_scope": "group:demo-group-1",
                "visibility": "group",
                "requester": "群友乙",
                "content": "给西边仓库补一组木板",
            },
        )
        assert unfin.status_code == 200
        unfin_id = unfin.json()["signal"]["id"]

        # 9. 下播签入：未完成的行动托付自动转正为待兑现约定
        clock.advance(60_000)
        ci = client.post(
            f"/api/v1/sessions/{checkout_id}/checkin",
            json={"ended_at_ms": clock(), "overview": "本场完成了仓储终端存水。"},
        )
        assert ci.status_code == 200
        assert ci.json()["updated_promises"] >= 1

        # 核实未完成事项已被记入 open_promises，且原信令状态标为 expired
        after_ctx = client.get(
            "/api/v1/views/context", params={"branch_id": "maibot", "target_visibility": "group"}
        ).json()
        promise_texts = [p["content"] for p in after_ctx["open_promises"]]
        assert "给西边仓库补一组木板" in promise_texts
        sigs_after = client.get(f"/api/v1/sessions/{checkout_id}/signals").json()["signals"]
        unfin_row = next(s for s in sigs_after if s["id"] == unfin_id)
        assert unfin_row["status"] == "expired"


async def test_v3_to_v4_migration_preserves_sessions_and_adds_signals(tmp_path: Path) -> None:
    """回归：旧版 v3 数据库升级至 v4 无损保留签出场次并自动补齐 live_status_json 与 session_signals。"""
    db_file = tmp_path / "legacy_v3.sqlite3"
    conn = sqlite3.connect(str(db_file))
    conn.executescript(
        """
        CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY, applied_at_ms INTEGER NOT NULL);
        INSERT INTO schema_migrations VALUES (1, 1000), (2, 1000), (3, 1000);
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
            ended_at_ms INTEGER
        );
        INSERT INTO checkout_sessions VALUES (
            'old-chk-1', 'amaidesu', 'ep-1', 'live', '旧场次', 'bilibili', '', '主段', NULL, 'public', 0, 1000, 2000, 3000
        );
        """
    )
    conn.commit()
    conn.close()

    db = MaiGODatabase(db_file)
    await db.initialize()

    def _check(c: sqlite3.Connection) -> tuple[int, str, int]:
        ver = int(c.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0])
        live_json = str(
            c.execute("SELECT live_status_json FROM checkout_sessions WHERE checkout_id='old-chk-1'").fetchone()[0]
        )
        sig_cnt = int(c.execute("SELECT COUNT(*) FROM session_signals").fetchone()[0])
        return ver, live_json, sig_cnt

    ver, live_json, sig_cnt = await db.run(_check)
    assert ver == SCHEMA_VERSION == 4
    assert live_json == "{}"
    assert sig_cnt == 0
    await db.close()
