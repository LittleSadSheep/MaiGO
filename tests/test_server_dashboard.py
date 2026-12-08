"""MaiGO v0.2 HTTP API、看板运维接口与混合语义召回集成测试。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
import sqlite3
from typing import Dict, List, Optional, Sequence

import httpx

from maigo.config import BackupConfig, EmbeddingConfig, MaiGOConfig, SynthesizerConfig
from maigo.core.digest_rules import compute_day_and_slot, compute_day_window_ms
from maigo.server import create_app
from maigo.storage.schema import SCHEMA_VERSION


def _ms(year: int, month: int, day: int, hour: int, minute: int = 0) -> int:
    tz = timezone(timedelta(hours=8))
    return int(datetime(year, month, day, hour, minute, tzinfo=tz).timestamp() * 1000)


class MutableClock:
    """可确定性推进的毫秒时钟。"""

    def __init__(self, initial_ms: int) -> None:
        self.now_ms = initial_ms

    def __call__(self) -> int:
        return self.now_ms


class FakeSemanticEmbeddingClient:
    """按预置语义簇返回确定性单位向量的测试替身（不依赖外部网络）。"""

    def __init__(self, *, model: str = "fake-v2-embed") -> None:
        self._model = model
        self.calls: int = 0

    @property
    def model_name(self) -> str:
        return self._model

    async def embed_texts(self, texts: Sequence[str]) -> Optional[List[List[float]]]:
        self.calls += 1
        vectors: List[List[float]] = []
        for text in texts:
            if any(kw in text for kw in ("熬夜看球赛", "绿茵场转播", "足球赛事")):
                vectors.append([1.0, 0.0, 0.0, 0.0])
            elif any(kw in text for kw in ("烘培饼干", "烤箱")):
                vectors.append([0.0, 1.0, 0.0, 0.0])
            else:
                vectors.append([0.0, 0.0, 1.0, 0.0])
        return vectors


async def test_v2_health_status_backup_diary_quick_note_arcs_and_anchors(tmp_path: Path) -> None:
    clock = MutableClock(_ms(2026, 11, 24, 15, 0))
    backup_dir = tmp_path / "backups"
    cfg = MaiGOConfig(
        db_path=str(tmp_path / "v2_api.sqlite3"),
        auth_token="v2-test-token",
        synthesizer=SynthesizerConfig(auto_background=False),
        backup=BackupConfig(dir=str(backup_dir), keep_days=3, auto_daily=False),
    )
    app = create_app(cfg, clock_ms=clock)
    headers: Dict[str, str] = {"Authorization": "Bearer v2-test-token"}

    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            # 1. /health 暴露版本、合成与召回模式
            health = await client.get("/health")
            assert health.status_code == 200
            hdata = health.json()
            assert hdata["ok"] is True
            assert hdata["service"] == "maigo"
            assert hdata["schema_version"] == SCHEMA_VERSION
            assert hdata["synthesizer_mode"] == "rule"
            assert hdata["retrieval_mode"] == "sparse"

            # 2. /dashboard/status 与热备份接口
            status_resp = await client.get("/api/v1/dashboard/status", headers=headers)
            assert status_resp.status_code == 200
            sdata = status_resp.json()
            assert sdata["ok"] is True
            assert sdata["db"]["schema_version"] == SCHEMA_VERSION

            backup_resp = await client.post("/api/v1/dashboard/backup", headers=headers)
            assert backup_resp.status_code == 200
            bdata = backup_resp.json()
            assert bdata["ok"] is True
            filename = bdata["filename"]
            assert filename.endswith(".sqlite3")
            assert bdata["size_bytes"] > 0
            # 不暴露宿主机目录前缀，只返回文件名与字节信息
            assert "/" not in filename and "\\" not in filename
            backup_file = backup_dir / filename
            assert backup_file.is_file()
            with sqlite3.connect(backup_file) as bconn:
                ver = bconn.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0]
                assert int(ver) == SCHEMA_VERSION

            # 3. 快捷录入（公开见闻 + 灵感笔记 + 游戏高光 + 私密记录）与日记导出隐私隔离
            q1 = await client.post(
                "/api/v1/dashboard/quick-note",
                headers=headers,
                json={
                    "kind": "browsed",
                    "visibility": "public",
                    "content": "刷到一个手工木作修复短视频",
                    "reaction": "周末想试着用砂纸打磨旧桌面",
                    "synthesize_now": True,
                },
            )
            assert q1.status_code == 200
            assert q1.json()["event_id"] is not None
            assert q1.json()["synthesis"]["processed_events"] >= 1

            q2 = await client.post(
                "/api/v1/dashboard/quick-note",
                headers=headers,
                json={
                    "kind": "note",
                    "visibility": "public",
                    "content": "顺手记下明天早起买手冲滤纸",
                    "synthesize_now": True,
                },
            )
            assert q2.status_code == 200

            q3 = await client.post(
                "/api/v1/dashboard/quick-note",
                headers=headers,
                json={
                    "kind": "game_moment",
                    "visibility": "public",
                    "save_id": "skyline_s1",
                    "content": "修通跨海铁路枢纽主桥",
                    "synthesize_now": True,
                },
            )
            assert q3.status_code == 200

            q_priv = await client.post(
                "/api/v1/dashboard/quick-note",
                headers=headers,
                json={
                    "kind": "speech",
                    "visibility": "private",
                    "content": "绝密私聊口令仅自己可见",
                    "synthesize_now": True,
                },
            )
            assert q_priv.status_code == 200

            # 4. 近期主线 CRUD 与 timeline 带出 arcs / slots
            arc_create = await client.post(
                "/api/v1/dashboard/arcs",
                headers=headers,
                json={
                    "title": "木作工坊翻新计划",
                    "summary": "正在打磨书桌和整理工具架",
                    "mood_hint": "干劲十足",
                },
            )
            assert arc_create.status_code == 200
            arc_id = arc_create.json()["item"]["id"]

            arcs_list = await client.get("/api/v1/dashboard/arcs", headers=headers)
            assert arcs_list.status_code == 200
            assert any(item["id"] == arc_id for item in arcs_list.json()["items"])

            timeline = await client.get("/api/v1/dashboard/timeline", headers=headers)
            assert timeline.status_code == 200
            tdata = timeline.json()
            assert any(item["id"] == arc_id for item in tdata["arcs"])
            assert len(tdata["slots"]) >= 1
            assert "mood_tag" in tdata["slots"][0]
            assert "unfinished_thread" in tdata["slots"][0]

            arc_patch = await client.patch(
                f"/api/v1/dashboard/arcs/{arc_id}",
                headers=headers,
                json={"status": "completed", "mood_hint": "顺利收尾"},
            )
            assert arc_patch.status_code == 200
            assert arc_patch.json()["item"]["status"] == "completed"

            # 已完结主线不再出现在 timeline 活跃列表里
            timeline2 = await client.get("/api/v1/dashboard/timeline", headers=headers)
            assert not any(item["id"] == arc_id for item in timeline2.json()["arcs"])

            assert (await client.delete(f"/api/v1/dashboard/arcs/{arc_id}", headers=headers)).status_code == 200
            assert (await client.delete(f"/api/v1/dashboard/arcs/{arc_id}", headers=headers)).status_code == 404

            # 5. Markdown 记录导出严格按 visibility 裁剪
            pub_diary = await client.get(
                "/api/v1/dashboard/diary/export?days=2&target_visibility=public",
                headers=headers,
            )
            assert pub_diary.status_code == 200
            pub_md = pub_diary.json()["markdown"]
            assert "手工木作修复短视频" in pub_md
            assert "绝密私聊口令仅自己可见" not in pub_md

            priv_diary = await client.get(
                "/api/v1/dashboard/diary/export?days=2&target_visibility=private",
                headers=headers,
            )
            assert priv_diary.status_code == 200
            assert "绝密私聊口令仅自己可见" in priv_diary.json()["markdown"]

            # 6. 锚点状态支持 superseded / stale 并支持重新激活
            a_resp = await client.post(
                "/api/v1/dashboard/anchors",
                headers=headers,
                json={
                    "anchor_type": "promise",
                    "content": "下周补完手工记录视频",
                    "verbatim": "下周一定补完手工记录视频！",
                },
            )
            assert a_resp.status_code == 200
            aid = a_resp.json()["item"]["id"]

            for st in ("stale", "superseded", "open"):
                p = await client.patch(
                    f"/api/v1/dashboard/anchors/{aid}",
                    headers=headers,
                    json={"status": st},
                )
                assert p.status_code == 200
                assert p.json()["item"]["status"] == st


async def test_v2_hybrid_recall_via_api_with_injected_embedding_client(tmp_path: Path) -> None:
    clock = MutableClock(_ms(2026, 11, 24, 21, 0))
    cfg = MaiGOConfig(
        db_path=str(tmp_path / "hybrid_api.sqlite3"),
        auth_token="hybrid-token",
        synthesizer=SynthesizerConfig(auto_background=False),
        embedding=EmbeddingConfig(model="fake-v2-embed", auto_index=True),
    )
    fake_emb = FakeSemanticEmbeddingClient(model="fake-v2-embed")
    app = create_app(cfg, clock_ms=clock, embedding_client=fake_emb)
    headers = {"Authorization": "Bearer hybrid-token"}

    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            health = (await client.get("/health")).json()
            assert health["retrieval_mode"] == "hybrid"

            # 录入两件字面零重合的事：询问「熬夜看球赛」应靠向量命中「绿茵场转播」
            ev_resp = await client.post(
                "/api/v1/events",
                headers=headers,
                json={
                    "events": [
                        {
                            "idempotency_key": "sem-1",
                            "branch_id": "bilibili_ops",
                            "occurred_at_ms": _ms(2026, 11, 24, 10, 0),
                            "kind": "browsed",
                            "actor_role": "self",
                            "visibility": "public",
                            "summary": "昨晚守着绿茵场转播到凌晨两点",
                        },
                        {
                            "idempotency_key": "sem-2",
                            "branch_id": "maibot",
                            "occurred_at_ms": _ms(2026, 11, 24, 11, 0),
                            "kind": "browsed",
                            "actor_role": "self",
                            "visibility": "public",
                            "summary": "今天用烤箱做了黄油曲奇",
                        },
                    ]
                },
            )
            assert ev_resp.status_code == 200

            syn = await client.post("/api/v1/dashboard/synthesize", headers=headers)
            assert syn.status_code == 200

            status = (await client.get("/api/v1/dashboard/status", headers=headers)).json()
            assert status["retrieval_mode"] == "hybrid"
            assert status["db"]["counts"]["embeddings"] >= 2

            recall = await client.get(
                "/api/v1/views/recall?query=熬夜看球赛&days=7&limit=3&target_visibility=public",
                headers=headers,
            )
            assert recall.status_code == 200
            text = recall.json()["text"]
            assert "绿茵场转播" in text


def _timeline_day_events_payload() -> list:
    """构造跨 04:00 作息日边界的事件批（全部使用虚构占位标识）。"""
    return [
        {
            "idempotency_key": "day-old",
            "branch_id": "maibot",
            "occurred_at_ms": _ms(2026, 11, 23, 21, 0),
            "kind": "browsed",
            "actor_role": "self",
            "visibility": "public",
            "summary": "前天晚间的浏览见闻占位记录",
        },
        {
            "idempotency_key": "day-before-edge",
            "branch_id": "maibot",
            "occurred_at_ms": _ms(2026, 11, 25, 3, 59),
            "kind": "browsed",
            "actor_role": "self",
            "visibility": "public",
            "summary": "04:00 切日前一分钟的占位记录",
        },
        {
            "idempotency_key": "day-on-edge",
            "branch_id": "amaidesu",
            "occurred_at_ms": _ms(2026, 11, 25, 4, 0),
            "kind": "browsed",
            "actor_role": "self",
            "visibility": "public",
            "summary": "04:00 切日整点的占位记录",
        },
        {
            "idempotency_key": "day-morning",
            "branch_id": "amaidesu",
            "occurred_at_ms": _ms(2026, 11, 25, 8, 30),
            "kind": "browsed",
            "actor_role": "self",
            "visibility": "public",
            "summary": "当天上午的占位记录",
        },
    ]


async def test_timeline_events_for_day_window_total_and_branch_labels(tmp_path: Path) -> None:
    # 注入的时钟固定在 2026-11-25 10:00（UTC+8），作息日为 2026-11-25（默认 04:00 切日）
    clock = MutableClock(_ms(2026, 11, 25, 10, 0))
    cfg = MaiGOConfig(
        db_path=str(tmp_path / "timeline_day_api.sqlite3"),
        auth_token="day-token",
        synthesizer=SynthesizerConfig(auto_background=False),
        backup=BackupConfig(dir=str(tmp_path / "backups"), keep_days=3, auto_daily=False),
    )
    app = create_app(cfg, clock_ms=clock)
    headers: Dict[str, str] = {"Authorization": "Bearer day-token"}

    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            # 录入跨 04:00 边界的事件，并通过签出让两个接入端出现在 branches 里
            ev_resp = await client.post(
                "/api/v1/events",
                headers=headers,
                json={"events": _timeline_day_events_payload()},
            )
            assert ev_resp.status_code == 200
            checkout = await client.post(
                "/api/v1/sessions/checkout",
                headers=headers,
                json={
                    "branch_id": "amaidesu",
                    "external_session_id": "placeholder-session-a",
                },
            )
            assert checkout.status_code == 200

            # 1. 切日边界：11-25 的 03:59 属前一个作息日 2026-11-24，04:00 属新作息日 2026-11-25
            prev_day, _ = compute_day_and_slot(_ms(2026, 11, 25, 3, 59))
            next_day, _ = compute_day_and_slot(_ms(2026, 11, 25, 4, 0))
            assert prev_day == "2026-11-24"
            assert next_day == "2026-11-25"

            # 2. events_for_day=true 且传过去的 day_key：只返回该作息日窗口内的事件
            old = await client.get(
                "/api/v1/dashboard/timeline",
                headers=headers,
                params={"day_key": "2026-11-23", "events_for_day": True},
            )
            assert old.status_code == 200
            odata = old.json()
            old_start, old_end = compute_day_window_ms("2026-11-23")
            assert odata["day_key"] == "2026-11-23"
            assert odata["day_window"] == {"start_ms": old_start, "end_ms": old_end}
            # 2026-11-23 的窗口是 11-23 04:00 到 11-24 04:00，只含前天那条
            assert [ev["idempotency_key"] for ev in odata["events"]] == ["day-old"]
            assert odata["events_total"] == 1

            # 2b. 11-25 的 03:59 属前一个作息日 2026-11-24，按 day_key 查该天只取到它
            edge = await client.get(
                "/api/v1/dashboard/timeline",
                headers=headers,
                params={"day_key": "2026-11-24", "events_for_day": True},
            )
            assert edge.status_code == 200
            edata = edge.json()
            edge_start, edge_end = compute_day_window_ms("2026-11-24")
            assert edata["day_window"] == {"start_ms": edge_start, "end_ms": edge_end}
            assert [ev["idempotency_key"] for ev in edata["events"]] == ["day-before-edge"]
            assert edata["events_total"] == 1

            # 3. 当前作息日：窗口含 04:00 与 08:30 两条，不含 03:59 与前天那条
            cur = await client.get(
                "/api/v1/dashboard/timeline",
                headers=headers,
                params={"events_for_day": True},
            )
            assert cur.status_code == 200
            cdata = cur.json()
            cur_start, cur_end = compute_day_window_ms("2026-11-25")
            assert cdata["day_window"] == {"start_ms": cur_start, "end_ms": cur_end}
            assert [ev["idempotency_key"] for ev in cdata["events"]] == ["day-morning", "day-on-edge"]
            assert cdata["events_total"] == 2
            # 事件按发生时间从新到旧排列
            assert cdata["events"][0]["occurred_at_ms"] > cdata["events"][1]["occurred_at_ms"]

            # 4. 超过 limit_events 时 events 截断为上限，events_total 仍为全量
            trunc = await client.get(
                "/api/v1/dashboard/timeline",
                headers=headers,
                params={"events_for_day": True, "limit_events": 1},
            )
            assert trunc.status_code == 200
            tdata = trunc.json()
            assert len(tdata["events"]) == 1
            assert tdata["events"][0]["idempotency_key"] == "day-morning"
            assert tdata["events_total"] == 2

            # 5. 不传 events_for_day：行为与改动前一致（全局最近事件），events_total 为 null
            plain = await client.get("/api/v1/dashboard/timeline", headers=headers)
            assert plain.status_code == 200
            pdata = plain.json()
            assert pdata["events_total"] is None
            assert len(pdata["events"]) == 4
            assert any(ev["idempotency_key"] == "day-before-edge" for ev in pdata["events"])
            # day_window 不论真假都返回
            assert pdata["day_window"] == {"start_ms": cur_start, "end_ms": cur_end}

            # 6. timeline 的 branches 每项带中文名 label
            assert any(
                b["branch_id"] == "amaidesu" and b["label"] == "直播间" for b in cdata["branches"]
            )

            # 7. branches 接口：label 正确，known_branches 内容与映射表定义顺序一致
            br = await client.get("/api/v1/dashboard/branches", headers=headers)
            assert br.status_code == 200
            bdata = br.json()
            assert any(
                b["branch_id"] == "amaidesu" and b["label"] == "直播间" for b in bdata["branches"]
            )
            known = bdata["known_branches"]
            assert known[0] == {"branch_id": "maibot", "label": "QQ群"}
            assert [item["branch_id"] for item in known] == [
                "maibot",
                "amaidesu",
                "bilibili_ops",
                "x_ops",
                "tg_channels",
                "hermes_research",
                "mc_runner",
                "maicraft",
                "rss_collector",
                "daily_feeder",
            ]
            assert [item["label"] for item in known] == [
                "QQ群",
                "直播间",
                "B站",
                "X",
                "TG频道",
                "后台查证",
                "Minecraft",
                "Minecraft",
                "订阅浏览",
                "日常浏览",
            ]

            # 7b. 已结束的游戏场次也在近期场次里（看板的各端时间图要画它），与直播场次并列
            rehearsal = await client.post(
                "/api/v1/sessions/checkout",
                headers=headers,
                json={
                    "branch_id": "mc_runner",
                    "external_session_id": "placeholder-game-a",
                    "kind": "rehearsal",
                },
            )
            assert rehearsal.status_code == 200
            checkin = await client.post(
                f"/api/v1/sessions/{rehearsal.json()['checkout_id']}/checkin",
                headers=headers,
                json={"ended_at_ms": _ms(2026, 11, 25, 9, 30), "overview": "placeholder overview"},
            )
            assert checkin.status_code == 200
            br2 = await client.get("/api/v1/dashboard/branches", headers=headers)
            assert br2.status_code == 200
            recent_pairs = {(s["branch_id"], s["kind"]) for s in br2.json()["recent_sessions"]}
            assert ("amaidesu", "live") in recent_pairs
            assert ("mc_runner", "rehearsal") in recent_pairs

            # 8. 非法的 day_key 直接返回 400，不静默回落到当前作息日
            bad = await client.get(
                "/api/v1/dashboard/timeline",
                headers=headers,
                params={"day_key": "not-a-date", "events_for_day": True},
            )
            assert bad.status_code == 400
