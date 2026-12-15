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


def _build_test_client(
    tmp_path: Path, clock: _Clock, *, recap_enabled: bool = True, db_name: str = "realtime.sqlite3"
) -> TestClient:
    cfg = MaiGOConfig(db_path=str(tmp_path / db_name))
    cfg.synthesizer.auto_background = False
    cfg.embedding.auto_index = False
    cfg.sessions.recap_enabled = recap_enabled
    app = create_app(cfg, clock_ms=clock)
    return TestClient(app)


def test_bidirectional_realtime_signal_and_live_status_flow(tmp_path: Path) -> None:
    """完整闭环：开播 -> 群聊实时行动请求 -> 心跳带回游标与实时近况 -> 结单回执 -> 群聊待外发列表 -> 主动发群 -> 签入转正未完成项。"""
    clock = _Clock(_ms(2026, 11, 29, 20, 0))
    with _build_test_client(tmp_path, clock) as client:
        # 1. 无活跃场次时投递行动请求：自动降级落为待兑现约定，不丢单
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

        # 3. 播中群聊实时行动请求（含脱敏数字号测试）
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

        # 8. 再投递一条私聊行动请求与一条未完成公开行动请求：验证隐私隔离与下播自动转约定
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
        # 发往公开直播的私聊行动请求不得携带发起人称呼，且绝不泄露到群聊 live_context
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

        # 9. 下播签入：未完成的行动请求自动转正为待兑现约定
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
    assert ver == SCHEMA_VERSION == 11
    assert live_json == "{}"
    assert sig_cnt == 0
    await db.close()


def test_temp_media_transfer_idea_signal_and_photo_receipt(tmp_path: Path) -> None:
    """验证临时媒体上传/拉取/过期清理、群友轻想法（idea）不转正约定以及晒图与回执附凭证图闭环。"""
    import base64

    from maigo.config import MediaConfig, SynthesizerConfig

    clock = _Clock(1_795_900_000_000)
    cfg = MaiGOConfig(
        db_path=str(tmp_path / "media_idea.sqlite3"),
        media=MediaConfig(dir=str(tmp_path / "media"), max_bytes=4096, ttl_hours=1),
        synthesizer=SynthesizerConfig(auto_background=False),
    )
    app = create_app(cfg, clock_ms=clock)
    fake_jpeg = b"\xff\xd8\xff\xe0\x00\x10JFIF" + b"\x11" * 128

    with TestClient(app) as client:
        # 1. 非法格式与超体积上传均被准确拦截
        bad_fmt = client.post(
            "/api/v1/media",
            json={"image_base64": base64.b64encode(b"not-an-image-bytes").decode()},
        )
        assert bad_fmt.status_code == 400
        too_big = client.post(
            "/api/v1/media",
            json={"image_base64": base64.b64encode(b"\xff\xd8\xff" + b"\x00" * 5000).decode()},
        )
        assert too_big.status_code == 413

        # 2. 合法 JPEG 上传成功并可按 media_id 拉取原字节
        up = client.post(
            "/api/v1/media",
            json={"image_base64": base64.b64encode(fake_jpeg).decode()},
        )
        assert up.status_code == 200
        media_id = up.json()["media_id"]
        dl = client.get(f"/api/v1/media/{media_id}")
        assert dl.status_code == 200
        assert dl.headers["content-type"] == "image/jpeg"
        assert dl.content == fake_jpeg

        # 3. 离线投递 kind=idea 不落为待兑现约定
        off_idea = client.post(
            "/api/v1/sessions/active/signals",
            json={
                "direction": "to_live",
                "kind": "idea",
                "source_branch": "maibot",
                "content": "下次可以试着搭个风车",
            },
        )
        assert off_idea.status_code == 200
        assert off_idea.json()["saved_as_promise"] is False
        assert off_idea.json()["reason"] == "no_active_session"

        # 4. 开播后同时投递 idea 与 action，并测试晒图与回执附凭证图
        chk = client.post(
            "/api/v1/sessions/checkout",
            json={
                "branch_id": "amaidesu",
                "external_session_id": "live-photo-1",
                "kind": "live",
                "title": "航空学试飞",
                "platform": "bilibili",
            },
        ).json()
        checkout_id = chk["checkout_id"]

        idea_res = client.post(
            "/api/v1/sessions/active/signals",
            json={
                "direction": "to_live",
                "kind": "idea",
                "source_branch": "maibot",
                "source_scope": "group:demo-group-1",
                "requester": "群友丁",
                "content": "群里聊到飞艇机头装探照灯会很帅",
            },
        )
        assert idea_res.status_code == 200
        assert idea_res.json()["signal"]["kind"] == "idea"
        assert idea_res.json()["signal"]["reply_back"] is False

        # 直播端主动发图到群
        post_res = client.post(
            f"/api/v1/sessions/{checkout_id}/signals",
            json={
                "direction": "from_live",
                "kind": "post",
                "source_branch": "amaidesu",
                "target_branch": "maibot",
                "target_scope": "开发群",
                "content": "刚切航空学视角拍了张飞艇全景，给你们看看！",
                "media_id": media_id,
                "reply_back": False,
            },
        )
        assert post_res.status_code == 200
        assert post_res.json()["signal"]["media_id"] == media_id

        # 行动请求在结案时也可以补挂交付凭证图 media_id
        act = client.post(
            "/api/v1/sessions/active/signals",
            json={
                "direction": "to_live",
                "kind": "action",
                "source_branch": "maibot",
                "source_scope": "group:demo-group-1",
                "content": "往终端存一桶水",
            },
        ).json()
        act_id = act["signal"]["id"]
        done_res = client.patch(
            f"/api/v1/sessions/{checkout_id}/signals/{act_id}",
            json={"status": "done", "reply_note": "水放好啦，截了终端图", "media_id": media_id},
        )
        assert done_res.status_code == 200
        assert done_res.json()["media_id"] == media_id

        ctx_view = client.get(
            "/api/v1/views/context", params={"branch_id": "maibot", "target_visibility": "group"}
        ).json()
        out_sigs = ctx_view["pending_outbound_signals"]
        assert len(out_sigs) == 2
        assert all(s["media_id"] == media_id for s in out_sigs)
        # idea 不应混入群聊 live_context 的「答应要办的实时事项」
        assert "装探照灯" not in ctx_view["live_context"]

        # 5. 下播签入：未结案的 idea 绝不转正为 open promise
        clock.advance(30_000)
        ci = client.post(
            f"/api/v1/sessions/{checkout_id}/checkin",
            json={"ended_at_ms": clock(), "overview": "本场试飞顺利。"},
        )
        assert ci.status_code == 200
        after = client.get(
            "/api/v1/views/context", params={"branch_id": "maibot", "target_visibility": "group"}
        ).json()
        assert all("装探照灯" not in p["content"] for p in after["open_promises"])

        # 6. 超过 TTL 后自动失效并被清理
        clock.advance(3_700_000)
        assert client.get(f"/api/v1/media/{media_id}").status_code == 404


async def test_v4_to_v5_migration_preserves_signals_and_enables_idea_media(tmp_path: Path) -> None:
    """回归：旧版 v4 数据库无损升级至 v5，保留既有实时信令并放开 kind='idea' 与 media_id 列。"""
    db_file = tmp_path / "legacy_v4.sqlite3"
    conn = sqlite3.connect(str(db_file))
    conn.executescript(
        """
        CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY, applied_at_ms INTEGER NOT NULL);
        INSERT INTO schema_migrations VALUES (1, 1000), (2, 1000), (3, 1000), (4, 1000);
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
        );
        INSERT INTO checkout_sessions VALUES (
            'v4-chk-1', 'amaidesu', 'ep-4', 'live', '旧v4场', 'bilibili', '', '', NULL, 'public', 1, 1000, 2000, NULL, '{}'
        );
        CREATE TABLE session_signals (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            checkout_id TEXT NOT NULL REFERENCES checkout_sessions(checkout_id) ON DELETE CASCADE,
            direction TEXT NOT NULL CHECK (direction IN ('to_live', 'from_live')),
            kind TEXT NOT NULL CHECK (kind IN ('action', 'note', 'post')),
            source_branch TEXT NOT NULL,
            source_scope TEXT NOT NULL DEFAULT '',
            target_branch TEXT NOT NULL DEFAULT '',
            target_scope TEXT NOT NULL DEFAULT '',
            visibility TEXT NOT NULL DEFAULT 'group',
            requester TEXT NOT NULL DEFAULT '',
            content TEXT NOT NULL,
            reply_back INTEGER NOT NULL DEFAULT 1,
            status TEXT NOT NULL DEFAULT 'pending',
            reply_note TEXT NOT NULL DEFAULT '',
            idempotency_key TEXT NOT NULL DEFAULT '',
            notified_at_ms INTEGER,
            created_at_ms INTEGER NOT NULL,
            updated_at_ms INTEGER NOT NULL
        );
        INSERT INTO session_signals (
            checkout_id, direction, kind, source_branch, content, created_at_ms, updated_at_ms
        ) VALUES ('v4-chk-1', 'to_live', 'action', 'maibot', '旧托付事项', 1000, 1000);
        """
    )
    conn.commit()
    conn.close()

    db = MaiGODatabase(db_file)
    await db.initialize()

    def _verify(c: sqlite3.Connection) -> tuple[int, str, str]:
        ver = int(c.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0])
        old_row = c.execute("SELECT content, media_id FROM session_signals WHERE checkout_id='v4-chk-1'").fetchone()
        c.execute(
            """
            INSERT INTO session_signals (
                checkout_id, direction, kind, source_branch, content, media_id, created_at_ms, updated_at_ms
            ) VALUES ('v4-chk-1', 'to_live', 'idea', 'maibot', '新轻想法', '1795900000000-abcdef123456.jpg', 2000, 2000)
            """
        )
        c.commit()
        return ver, str(old_row[0]), str(old_row[1])

    ver, old_content, old_media = await db.run(_verify)
    assert ver == SCHEMA_VERSION == 11
    assert old_content == "旧托付事项"
    assert old_media == ""
    await db.close()


def test_rehearsal_checkin_ingests_unless_discarded(tmp_path: Path) -> None:
    """彩排场次签入默认与正式场一样入库；只有 discarded=true 才丢弃并返回 ignored_rehearsal。"""
    clock = _Clock(_ms(2026, 11, 29, 20, 0))
    with _build_test_client(tmp_path, clock) as client:
        # 1. 彩排场签出后正常签入（不丢弃）：纪要照常入库
        co = client.post(
            "/api/v1/sessions/checkout",
            json={
                "branch_id": "mc_runner",
                "external_session_id": "reh-ingest-1",
                "kind": "rehearsal",
                "visibility": "public",
                "title": "生存服推进",
                "save_id": "save-reh-01",
            },
        )
        assert co.status_code == 200
        checkout_id = co.json()["checkout_id"]

        ci = client.post(
            f"/api/v1/sessions/{checkout_id}/checkin",
            json={
                "ended_at_ms": _ms(2026, 11, 29, 22, 0),
                "overview": "彩排场推进到下界要塞",
                "save_id": "save-reh-01",
                "save_summary": "找到下界要塞",
                "archive_lines": [
                    {"title": "找到下界要塞", "verbatim": "在尝试推进下界要塞的路线", "highlight": True}
                ],
            },
        )
        assert ci.status_code == 200
        ci_data = ci.json()
        assert ci_data["ignored_rehearsal"] is False
        assert ci_data["ingested_events"] >= 1
        assert ci_data["ingested_records"] >= 1

        # 入库后分支回到离线状态
        conn = sqlite3.connect(tmp_path / "realtime.sqlite3")
        try:
            status = conn.execute("SELECT status FROM branch_presence WHERE branch_id='mc_runner'").fetchone()[0]
            events = conn.execute(
                "SELECT COUNT(*) FROM experience_events WHERE branch_id='mc_runner' AND kind='milestone'"
            ).fetchone()[0]
            remaining = conn.execute(
                "SELECT COUNT(*) FROM checkout_sessions WHERE checkout_id=? AND active=1", (checkout_id,)
            ).fetchone()[0]
        finally:
            conn.close()
        assert status == "offline"
        assert events >= 2
        assert remaining == 0

        # 2. 另一场彩排带 discarded=true 签入：只结束会话，不写任何经历
        co2 = client.post(
            "/api/v1/sessions/checkout",
            json={
                "branch_id": "mc_runner",
                "external_session_id": "reh-discard-1",
                "kind": "rehearsal",
                "visibility": "public",
                "title": "废弃彩排",
            },
        )
        assert co2.status_code == 200
        checkout_id2 = co2.json()["checkout_id"]

        ci2 = client.post(
            f"/api/v1/sessions/{checkout_id2}/checkin",
            json={
                "ended_at_ms": _ms(2026, 11, 29, 23, 0),
                "overview": "这段不该入库",
                "discarded": True,
            },
        )
        assert ci2.status_code == 200
        ci2_data = ci2.json()
        assert ci2_data["ignored_rehearsal"] is True
        assert ci2_data["ingested_events"] == 0

        conn = sqlite3.connect(tmp_path / "realtime.sqlite3")
        try:
            discarded_events = conn.execute(
                "SELECT COUNT(*) FROM experience_events WHERE summary='这段不该入库'"
            ).fetchone()[0]
        finally:
            conn.close()
        assert discarded_events == 0


def test_maicraft_rehearsal_checkin_renders_as_game_not_live(tmp_path: Path) -> None:
    """Maicraft 服务端离线游玩场次签入落为 game，既不伪装成直播场次也不抢占“最近一场直播”召回。"""
    clock = _Clock(_ms(2026, 12, 8, 20, 0))
    with _build_test_client(tmp_path, clock) as client:
        # 先写入一场真实直播，再发生一场更晚的 Maicraft 服务端游玩（模拟无标题 UUID 场次）
        live_co = client.post(
            "/api/v1/sessions/checkout",
            json={
                "branch_id": "amaidesu",
                "external_session_id": "live-real-1",
                "kind": "live",
                "visibility": "public",
                "title": "晚间杂谈直播",
                "platform": "bilibili",
            },
        )
        assert live_co.status_code == 200
        clock.now_ms = _ms(2026, 12, 8, 21, 30)
        assert (
            client.post(
                f"/api/v1/sessions/{live_co.json()['checkout_id']}/checkin",
                json={"ended_at_ms": clock.now_ms, "overview": "和大家聊了新番"},
            ).status_code
            == 200
        )

        clock.now_ms = _ms(2026, 12, 8, 22, 0)
        mc_co = client.post(
            "/api/v1/sessions/checkout",
            json={
                "branch_id": "maicraft",
                "external_session_id": "11111111-2222-3333-4444-555555555555",
                "kind": "rehearsal",
                "visibility": "group",
                "platform": "minecraft",
                "save_id": "world-mc-1",
            },
        )
        assert mc_co.status_code == 200
        clock.now_ms = _ms(2026, 12, 8, 23, 0)
        mc_ci = client.post(
            f"/api/v1/sessions/{mc_co.json()['checkout_id']}/checkin",
            json={
                "ended_at_ms": clock.now_ms,
                "save_id": "world-mc-1",
                "overview": "本次上线收到公屏聊天 4 条、发言 3 条，完成目标 1 个",
                "discarded": False,
            },
        )
        assert mc_ci.status_code == 200

        conn = sqlite3.connect(tmp_path / "realtime.sqlite3")
        try:
            kind_val = conn.execute(
                "SELECT kind FROM episodes WHERE branch_id='maicraft' AND external_episode_id='11111111-2222-3333-4444-555555555555'"
            ).fetchone()[0]
        finally:
            conn.close()
        assert kind_val == "game"

        # QQ 端拉取上下文：游戏场次渲染为“游戏游玩（Minecraft）”，不出现直播误报和脱敏 UUID
        ctx_resp = client.get(
            "/api/v1/views/context",
            params={"branch_id": "maibot", "target_visibility": "group"},
        )
        assert ctx_resp.status_code == 200
        brief = ctx_resp.json()["stable_brief"] or ""
        assert "游戏游玩（Minecraft）" in brief
        assert "晚间杂谈直播" in brief
        assert "直播场次《[玩家标识已脱敏]》" not in brief

        # 问“最近一场直播”时只命中真正的直播场次，不被更晚的 MC 服务端游玩抢占
        rec_live = client.get(
            "/api/v1/views/recall",
            params={"query": "最近一场直播是什么时候", "branch_id": "maibot", "target_visibility": "group"},
        )
        assert rec_live.status_code == 200
        rec_live_text = rec_live.json()["text"]
        assert "晚间杂谈直播" in rec_live_text
        assert "游戏游玩" not in rec_live_text

        # 按日期查当天安排时，游戏游玩场次以真实游戏口径呈现
        rec_day = client.get(
            "/api/v1/views/recall",
            params={"query": "", "time_range": "2026-12-08", "branch_id": "maibot", "target_visibility": "group"},
        )
        assert rec_day.status_code == 200
        rec_day_text = rec_day.json()["text"]
        assert "游戏游玩（Minecraft）" in rec_day_text
        assert "直播《[玩家标识已脱敏]》" not in rec_day_text


def test_recap_signal_on_live_checkin_only(tmp_path: Path) -> None:
    """下播小结：正式直播签入后生成 from_live/recap 信令并进入待外发队列；彩排场与开关关闭时不生成。"""
    clock = _Clock(_ms(2026, 12, 10, 20, 0))
    with _build_test_client(tmp_path, clock) as client:
        # 1. 正式直播开播签出，播中收到一条没办完的群聊行动请求
        co = client.post(
            "/api/v1/sessions/checkout",
            json={
                "branch_id": "amaidesu",
                "external_session_id": "ep-recap-1",
                "kind": "live",
                "visibility": "public",
                "title": "工坊实况",
                "platform": "bilibili",
                "room_id": "9001",
                "segment_title": "推进主段",
            },
        )
        assert co.status_code == 200
        checkout_id = co.json()["checkout_id"]

        unfin = client.post(
            "/api/v1/sessions/active/signals",
            json={
                "direction": "to_live",
                "kind": "action",
                "source_branch": "maibot",
                "source_scope": "group:demo-group-1",
                "visibility": "group",
                "requester": "群友乙",
                "content": "给群友乙(qq:987654321)修一下刷石机",
            },
        )
        assert unfin.status_code == 200

        # 2. 播 90 分钟后下播签入：小结应带标题时长、纪要与转正留单，且数字账号已脱敏
        clock.advance(90 * 60_000)
        ci = client.post(
            f"/api/v1/sessions/{checkout_id}/checkin",
            json={"ended_at_ms": clock(), "overview": "本场做好了刷石机地基，还带新观众逛了一圈农场。"},
        )
        assert ci.status_code == 200

        conn = sqlite3.connect(tmp_path / "realtime.sqlite3")
        try:
            rows = conn.execute(
                "SELECT direction, kind, content, notified_at_ms FROM session_signals WHERE kind='recap'"
            ).fetchall()
        finally:
            conn.close()
        assert len(rows) == 1
        direction, kind, content, notified = rows[0]
        assert direction == "from_live"
        assert kind == "recap"
        assert notified is None
        assert "工坊实况」已下播" in content
        assert "共播约 90 分钟" in content
        assert "本场纪要：本场做好了刷石机地基" in content
        assert "没办完、留到下次" in content
        assert "修一下刷石机" in content
        assert "987654321" not in content

        # 3. 小结对常驻端出现在待外发队列，确认外发后不再重复出现
        out_ctx = client.get(
            "/api/v1/views/context", params={"branch_id": "maibot", "target_visibility": "group"}
        ).json()
        recap_out = [s for s in out_ctx["pending_outbound_signals"] if s["kind"] == "recap"]
        assert len(recap_out) == 1
        ack = client.patch(
            f"/api/v1/sessions/{checkout_id}/signals/{recap_out[0]['id']}", json={"mark_notified": True}
        )
        assert ack.status_code == 200
        ctx_after = client.get(
            "/api/v1/views/context", params={"branch_id": "maibot", "target_visibility": "group"}
        ).json()
        assert all(s["kind"] != "recap" for s in ctx_after["pending_outbound_signals"])

    # 4. 另一场彩排签入：不生成小结（独立库文件，避免统计到上一场的行）
    clock2 = _Clock(_ms(2026, 12, 11, 20, 0))
    with _build_test_client(tmp_path, clock2, db_name="recap-rehearsal.sqlite3") as client:
        co2 = client.post(
            "/api/v1/sessions/checkout",
            json={
                "branch_id": "amaidesu",
                "external_session_id": "ep-recap-2",
                "kind": "rehearsal",
                "visibility": "public",
                "title": "彩排试播",
                "platform": "bilibili",
                "room_id": "9001",
                "segment_title": "调试",
            },
        )
        assert co2.status_code == 200
        ci2 = client.post(
            f"/api/v1/sessions/{co2.json()['checkout_id']}/checkin",
            json={"ended_at_ms": clock2(), "overview": "彩排一段不该出小结。"},
        )
        assert ci2.status_code == 200
        conn = sqlite3.connect(tmp_path / "recap-rehearsal.sqlite3")
        try:
            recap_count = conn.execute("SELECT COUNT(*) FROM session_signals WHERE kind='recap'").fetchone()[0]
        finally:
            conn.close()
        assert recap_count == 0

    # 5. 开关关闭时正式直播签入同样不生成
    clock3 = _Clock(_ms(2026, 12, 12, 20, 0))
    with _build_test_client(tmp_path, clock3, recap_enabled=False, db_name="recap-off.sqlite3") as client:
        co3 = client.post(
            "/api/v1/sessions/checkout",
            json={
                "branch_id": "amaidesu",
                "external_session_id": "ep-recap-3",
                "kind": "live",
                "visibility": "public",
                "title": "工坊实况",
                "platform": "bilibili",
                "room_id": "9001",
                "segment_title": "推进主段",
            },
        )
        assert co3.status_code == 200
        ci3 = client.post(
            f"/api/v1/sessions/{co3.json()['checkout_id']}/checkin",
            json={"ended_at_ms": clock3(), "overview": "关开关的这场不该出小结。"},
        )
        assert ci3.status_code == 200
        conn = sqlite3.connect(tmp_path / "recap-off.sqlite3")
        try:
            recap_count = conn.execute("SELECT COUNT(*) FROM session_signals WHERE kind='recap'").fetchone()[0]
        finally:
            conn.close()
        assert recap_count == 0
