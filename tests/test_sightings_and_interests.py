"""多维见闻库（外界资讯/群友近况/传闻）、独立事件时间轴与兴趣热度演化回归测试。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
import sqlite3
from typing import List

from fastapi.testclient import TestClient

from maigo.config import EmbeddingConfig, MaiGOConfig, SynthesizerConfig
from maigo.core.privacy import branch_label
from maigo.server.app import create_app
from maigo.storage import SCHEMA_VERSION, MaiGODatabase

_TZ = timezone(timedelta(hours=8))


def _ts_ms(year: int, month: int, day: int, hour: int, minute: int = 0) -> int:
    return int(datetime(year, month, day, hour, minute, tzinfo=_TZ).timestamp() * 1000)


class _Clock:
    def __init__(self, initial_ms: int) -> None:
        self.now = initial_ms

    def __call__(self) -> int:
        return self.now

    def advance_ms(self, delta_ms: int) -> None:
        self.now += delta_ms


class _HashEmbeddingClient:
    """确定性关键词哈希向量桩，用于离线验证见闻库向量召回。"""

    def __init__(self, dims: int = 16) -> None:
        self.model_name = "fake-topic-embed"
        self._dims = dims

    async def embed_texts(self, texts: List[str]) -> List[List[float]]:
        out: List[List[float]] = []
        for text in texts:
            vec = [0.0] * self._dims
            low = text.lower()
            for idx, kw in enumerate(
                ("星光", "演唱会", "香港", "医院", "复查", "机械", "飞艇", "唱片", "模组", "传闻")
            ):
                if kw in low:
                    vec[idx % self._dims] += 1.0
            norm = sum(v * v for v in vec) ** 0.5
            if norm > 0:
                vec = [v / norm for v in vec]
            else:
                vec[self._dims - 1] = 1.0
            out.append(vec)
        return out


async def test_v8_to_v9_migration_backfills_topics_and_enables_interests(tmp_path: Path) -> None:
    """验证旧版 v8 SQLite 数据库平滑升级到 v9：回填存量话题维度、建 FTS5/Trigram、扩展向量约束并启用兴趣表。"""
    db_file = tmp_path / "legacy_v8.sqlite3"
    conn = sqlite3.connect(str(db_file))
    conn.executescript(
        """
        CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY, applied_at_ms INTEGER NOT NULL);
        INSERT INTO schema_migrations VALUES (1, 1000), (2, 1000), (3, 1000), (4, 1000),
            (5, 1000), (6, 1000), (7, 1000), (8, 1000);
        CREATE TABLE experience_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            idempotency_key TEXT NOT NULL,
            branch_id TEXT NOT NULL,
            occurred_at_ms INTEGER NOT NULL,
            ingested_at_ms INTEGER NOT NULL,
            kind TEXT NOT NULL,
            actor_role TEXT NOT NULL,
            visibility TEXT NOT NULL,
            context_scope TEXT NOT NULL DEFAULT '',
            actors_json TEXT NOT NULL DEFAULT '[]',
            summary TEXT NOT NULL,
            verbatim TEXT NOT NULL DEFAULT '',
            reaction TEXT NOT NULL DEFAULT '',
            save_id TEXT,
            metadata_json TEXT NOT NULL DEFAULT '{}',
            synthesized_at_ms INTEGER
        );
        INSERT INTO experience_events (
            id, idempotency_key, branch_id, occurred_at_ms, ingested_at_ms,
            kind, actor_role, visibility, context_scope, summary
        ) VALUES (
            10, 'legacy-qq-1', 'maibot', 1796000000000, 1796000000000,
            'speech', 'self', 'group', 'group:stream-alpha', '群里聊到风车机关'
        );
        CREATE TABLE topic_seeds (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT NOT NULL,
            summary TEXT NOT NULL,
            reaction TEXT NOT NULL DEFAULT '',
            source_branch TEXT NOT NULL,
            source_event_id INTEGER,
            visibility TEXT NOT NULL DEFAULT 'public',
            consumed_branches_json TEXT NOT NULL DEFAULT '[]',
            status TEXT NOT NULL DEFAULT 'active',
            created_at_ms INTEGER NOT NULL,
            updated_at_ms INTEGER NOT NULL,
            expires_at_ms INTEGER NOT NULL
        );
        INSERT INTO topic_seeds VALUES
            (1, '风车机关讨论', '在群里聊了风车转速', '', 'maibot', 10, 'group', '[]', 'active', 1000, 1000, 9999999999999),
            (2, '新番预告片', '刷到春季新番公开 PV', '画风不错', 'bilibili_ops', NULL, 'public', '[]', 'active', 2000, 2000, 9999999999999);
        CREATE TABLE memory_embeddings (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            item_type TEXT NOT NULL CHECK (item_type IN ('event', 'anchor', 'arc', 'episode', 'record', 'relation')),
            item_id INTEGER NOT NULL,
            model TEXT NOT NULL,
            dims INTEGER NOT NULL,
            vector_blob BLOB NOT NULL,
            content_hash TEXT NOT NULL,
            updated_at_ms INTEGER NOT NULL,
            UNIQUE (item_type, item_id, model)
        );
        """
    )
    conn.commit()
    conn.close()

    db = MaiGODatabase(db_file)
    await db.initialize()

    def _verify(c: sqlite3.Connection) -> tuple[int, dict, dict, int]:
        ver = int(c.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0])
        r1 = dict(c.execute("SELECT scope_type, source_platform, origin_scope FROM topic_seeds WHERE id = 1").fetchone())
        r2 = dict(c.execute("SELECT scope_type, source_platform, origin_scope FROM topic_seeds WHERE id = 2").fetchone())
        # 验证升级后 memory_embeddings 允许写入 topic 类型向量，且 FTS 可检索旧记录
        c.execute(
            "INSERT INTO memory_embeddings (item_type, item_id, model, dims, vector_blob, content_hash, updated_at_ms) "
            "VALUES ('topic', 2, 'demo', 1, X'0000803F', 'h1', 3000)"
        )
        fts_hits = int(
            c.execute("SELECT COUNT(*) FROM topic_seeds_trigram WHERE topic_seeds_trigram MATCH '\"新番预告\"'").fetchone()[0]
        )
        c.commit()
        return ver, r1, r2, fts_hits

    ver, row1, row2, fts_hits = await db.run(_verify)
    assert ver == SCHEMA_VERSION == 11
    assert row1 == {"scope_type": "self", "source_platform": "qq", "origin_scope": "group:stream-alpha"}
    assert row2 == {"scope_type": "world", "source_platform": "bilibili", "origin_scope": ""}
    assert fts_hits == 1
    await db.close()


def test_world_sighting_dual_timestamps_calendar_separation_and_resurface(tmp_path: Path) -> None:
    """验证外界见闻双时间戳（得知日 vs 事件日）、与个人日程物理分栏、过期后仍可翻查且临近日期自动浮起。"""
    clock = _Clock(_ts_ms(2026, 12, 7, 14, 0))
    cfg = MaiGOConfig(
        db_path=str(tmp_path / "world.sqlite3"),
        synthesizer=SynthesizerConfig(auto_background=False, topic_ttl_ms=3 * 24 * 3600 * 1000),
        embedding=EmbeddingConfig(auto_index=True),
    )
    app = create_app(cfg, clock_ms=clock, embedding_client=_HashEmbeddingClient())

    with TestClient(app) as client:
        # 1. 12月7日在 X 上刷到 2027-01-03 的外界演唱会公告
        ing = client.post(
            "/api/v1/sightings",
            json={
                "idempotency_key": "x-concert-20270103",
                "branch_id": "x_ops",
                "title": "星光乐队香港演唱会定档",
                "summary": "官方宣布星光乐队将于2027年1月3日在香港举办专场演唱会",
                "reaction": "舞台视觉挺戳我的，直播杂谈可以顺手聊聊",
                "scope_type": "world",
                "epistemic": "confirmed",
                "visibility": "public",
                "event_date": "2027-01-03",
                "event_time_label": "晚间",
                "source_platform": "x",
                "source_author": "星光乐队官号",
                "source_url": "https://example.com/concert",
                "tags": ["星光乐队", "演唱会"],
            },
        )
        assert ing.status_code == 200
        assert ing.json()["deduplicated"] is False

        # 幂等重放不重复入库
        dup = client.post(
            "/api/v1/sightings",
            json={
                "idempotency_key": "x-concert-20270103",
                "branch_id": "x_ops",
                "title": "星光乐队香港演唱会定档",
                "summary": "官方宣布星光乐队将于2027年1月3日在香港举办专场演唱会",
                "scope_type": "world",
                "epistemic": "confirmed",
                "visibility": "public",
                "event_date": "2027-01-03",
                "source_platform": "x",
            },
        )
        assert dup.status_code == 200
        assert dup.json()["deduplicated"] is True

        # 2. 按事件日期查时间表（2027-01-03）：同时给出「麦麦暂未排定本人日程」+「外界节点」
        tt = client.get(
            "/api/v1/views/recall",
            params={"time_range": "2027-01-03", "target_visibility": "public", "branch_id": "amaidesu"},
        )
        assert tt.status_code == 200
        tt_text = tt.json()["text"]
        assert "暂未排定具体日程或开播时间" in tt_text
        assert "外界节点" in tt_text
        assert "星光乐队香港演唱会定档" in tt_text
        assert "并非麦麦本人的行程" in tt_text

        # 3. 看板月历接口：个人 occurrences 保持空，sightings 单独带回该外界节点
        cal = client.get("/api/v1/dashboard/schedule", params={"start_date": "2027-01-01", "end_date": "2027-01-31"})
        assert cal.status_code == 200
        assert cal.json()["occurrences"] == []
        assert len(cal.json()["sightings"]) == 1
        assert cal.json()["sightings"][0]["event_date"] == "2027-01-03"

        # 4. 推进 15 天（早已超过 3 天普通话题 TTL）：主题检索仍能搜到（含 source=world / source=x）
        clock.advance_ms(15 * 24 * 3600 * 1000)
        rec = client.get(
            "/api/v1/views/recall",
            params={"query": "香港演唱会", "source": "x", "days": 0, "target_visibility": "public"},
        )
        assert rec.status_code == 200
        assert "星光乐队香港演唱会定档" in rec.json()["text"]
        assert "外界资讯 · 已证实" in rec.json()["text"]

        # 5. 推进到 2027-01-02（演出现场前夕，远超 3 天普通 TTL）：临近事件日自动重新浮起进入主动供材池
        clock.now = _ts_ms(2027, 1, 2, 16, 0)
        proactive = client.get(
            "/api/v1/views/sightings",
            params={"branch_id": "maibot", "target_visibility": "group", "mode": "fresh", "limit": 5},
        )
        assert proactive.status_code == 200
        titles = [item["title"] for item in proactive.json()["items"]]
        assert "星光乐队香港演唱会定档" in titles


def test_peer_personal_isolation_and_rumor_guard_across_all_views(tmp_path: Path) -> None:
    """验证群友近况严守原群隔离绝不跨群或进直播间，小道传闻绝不入公开视图也不反哺兴趣。"""
    clock = _Clock(_ts_ms(2026, 12, 7, 15, 0))
    cfg = MaiGOConfig(
        db_path=str(tmp_path / "privacy.sqlite3"),
        synthesizer=SynthesizerConfig(auto_background=False),
    )
    app = create_app(cfg, clock_ms=clock)

    with TestClient(app) as client:
        # 群 A 群友个人近况（即使误传 visibility=public 也必须被服务端强制降级为 group 且禁止跨端）
        r_peer = client.post(
            "/api/v1/sightings",
            json={
                "idempotency_key": "qq-peer-hosp-1",
                "branch_id": "maibot",
                "title": "群友小林明天可能去医院复查",
                "summary": "群友小林在群里随口说2026年12月8日可能要去医院复查",
                "scope_type": "peer",
                "epistemic": "tentative",
                "visibility": "public",
                "event_date": "2026-12-08",
                "origin_scope": "qq:group:alpha-100",
                "source_platform": "qq",
                "tags": ["医院复查"],
            },
        )
        assert r_peer.status_code == 200

        # 群里听到的未证实小道消息
        r_rumor = client.post(
            "/api/v1/sightings",
            json={
                "idempotency_key": "qq-rumor-1",
                "branch_id": "maibot",
                "title": "传闻某模组下周大改",
                "summary": "小道消息听说某模组下周要重构配方，目前还没官宣",
                "scope_type": "world",
                "epistemic": "rumor",
                "visibility": "group",
                "source_platform": "qq",
                "tags": ["小道八卦"],
            },
        )
        assert r_rumor.status_code == 200

        # 1. 公开直播间（amaidesu, public）在上下文、供材与回忆中都绝不能看到群友近况或传闻
        live_ctx = client.get(
            "/api/v1/views/context",
            params={"branch_id": "amaidesu", "target_visibility": "public"},
        ).json()
        assert all("小林" not in t["title"] and "大改" not in t["title"] for t in live_ctx["fresh_topics"])

        live_rec = client.get(
            "/api/v1/views/recall",
            params={"time_range": "2026-12-08", "branch_id": "amaidesu", "target_visibility": "public"},
        ).json()
        assert "小林" not in live_rec["text"]

        # 2. 群 B（不同 context_scope）检索或拉取主动见闻时绝不泄露群 A 的群友近况
        beta_sight = client.get(
            "/api/v1/views/sightings",
            params={
                "branch_id": "maibot",
                "target_visibility": "group",
                "context_scope": "qq:group:beta-200",
            },
        ).json()
        assert all("小林" not in t["title"] for t in beta_sight["items"])

        beta_rec = client.get(
            "/api/v1/views/recall",
            params={
                "time_range": "2026-12-08",
                "branch_id": "maibot",
                "target_visibility": "group",
                "context_scope": "qq:group:beta-200",
            },
        ).json()
        assert "小林" not in beta_rec["text"]

        # 3. 群 A 本群可以正确查到群友近况与带未证实口吻的小道消息
        alpha_rec = client.get(
            "/api/v1/views/recall",
            params={
                "time_range": "2026-12-08",
                "branch_id": "maibot",
                "target_visibility": "group",
                "context_scope": "qq:group:alpha-100",
            },
        ).json()
        assert "小林" in alpha_rec["text"]
        assert "仅限原群知晓" in alpha_rec["text"]

        rumor_rec = client.get(
            "/api/v1/views/recall",
            params={
                "query": "重构配方",
                "branch_id": "maibot",
                "target_visibility": "group",
                "context_scope": "qq:group:alpha-100",
            },
        ).json()
        assert "传闻·未证实" in rumor_rec["text"]
        assert "切勿当成官方事实播报" in rumor_rec["text"]

        # 4. 小道传闻标签绝不反哺进兴趣画像表
        interests = client.get("/api/v1/dashboard/interests").json()["items"]
        assert all(i["tag"] != "小道八卦" for i in interests)


def test_interest_evolution_threshold_pin_mute_and_ranking(tmp_path: Path) -> None:
    """验证兴趣渐进演化：单靠刷到不进稳定背景；多次正向聊起高阈值升格；运营一键置顶与屏蔽立即生效。"""
    clock = _Clock(_ts_ms(2026, 12, 7, 10, 0))
    cfg = MaiGOConfig(
        db_path=str(tmp_path / "interests.sqlite3"),
        synthesizer=SynthesizerConfig(auto_background=False),
    )
    app = create_app(cfg, clock_ms=clock)

    with TestClient(app) as client:
        ctx = app.state.maigo_ctx

        # 1. 仅刷到 3 次同类见闻 -> 升为 active，但绝不自动升格 promoted 进稳定背景
        for idx in range(3):
            client.post(
                "/api/v1/sightings",
                json={
                    "idempotency_key": f"bili-mod-{idx}",
                    "branch_id": "bilibili_ops",
                    "title": f"机械动力新扩展演示 {idx}",
                    "summary": f"刷到机械动力扩展齿轮箱演示第 {idx} 期",
                    "scope_type": "world",
                    "epistemic": "confirmed",
                    "visibility": "public",
                    "source_platform": "bilibili",
                    "tags": ["机械动力"],
                },
            )
            clock.advance_ms(60_000)

        brief1 = client.get(
            "/api/v1/views/context",
            params={"branch_id": "amaidesu", "target_visibility": "public"},
        ).json()["stable_brief"]
        assert "机械动力" not in brief1

        # 2. 麦麦本人在聊天中 3 次带原话正向互动某标签 -> 达到高阈值自动升格为 promoted 并进入稳定背景
        def _engage_three_times(conn: sqlite3.Connection) -> None:
            for step in range(3):
                ctx.interest_engine.record_self_engagement(
                    conn,
                    ["星光乐队"],
                    sentiment="positive",
                    event_id=100 + step,
                    has_self_verbatim=True,
                    now_ms_val=clock() + step * 1000,
                )

        # 复用 TestClient 所在事件循环调度数据库写入，避免与后台往来记录循环跨 loop 争用同一把锁
        assert client.portal is not None
        client.portal.call(ctx.db.run, _engage_three_times)

        view_after_promote = client.get(
            "/api/v1/views/context",
            params={"branch_id": "amaidesu", "target_visibility": "public"},
        ).json()
        assert "【近期关注与兴趣方向】" in view_after_promote["stable_brief"]
        assert "星光乐队" in view_after_promote["stable_brief"]

        # 3. 运营新增置顶方向 + 屏蔽方向
        pin_res = client.post(
            "/api/v1/dashboard/interests",
            json={"display_name": "航空飞艇", "category": "game", "status": "pinned", "notes": "近期主推主题"},
        )
        assert pin_res.status_code == 200
        mute_res = client.post(
            "/api/v1/dashboard/interests",
            json={"display_name": "低质引战", "category": "general", "status": "muted", "notes": "严禁主动聊"},
        )
        assert mute_res.status_code == 200

        # 录入一条命中置顶标签的见闻、一条普通见闻、一条命中屏蔽标签的见闻
        client.post(
            "/api/v1/sightings",
            json={
                "idempotency_key": "s-airship",
                "branch_id": "bilibili_ops",
                "title": "航空飞艇浮空引擎实测",
                "summary": "社区玩家用新引擎拼出超稳浮空飞艇",
                "scope_type": "world",
                "epistemic": "confirmed",
                "visibility": "public",
                "source_platform": "bilibili",
                "tags": ["航空飞艇"],
            },
        )
        clock.advance_ms(10_000)
        client.post(
            "/api/v1/sightings",
            json={
                "idempotency_key": "s-muted",
                "branch_id": "x_ops",
                "title": "某圈低质引战吵架",
                "summary": "网上又因为低质引战吵成一团",
                "scope_type": "world",
                "epistemic": "confirmed",
                "visibility": "public",
                "source_platform": "x",
                "tags": ["低质引战"],
            },
        )
        clock.advance_ms(10_000)
        client.post(
            "/api/v1/sightings",
            json={
                "idempotency_key": "s-plain",
                "branch_id": "rss_collector",
                "title": "普通工具小更新",
                "summary": "某常用软件发了例行小版本",
                "scope_type": "world",
                "epistemic": "confirmed",
                "visibility": "public",
                "source_platform": "rss",
                "tags": ["例行更新"],
            },
        )

        # 屏蔽方向不会自动回温，也不会出现在主动供材列表中；置顶方向排在普通更新之前
        ranked = client.get(
            "/api/v1/views/sightings",
            params={"branch_id": "maibot", "target_visibility": "group", "mode": "fresh", "limit": 10},
        ).json()["items"]
        ranked_titles = [item["title"] for item in ranked]
        assert "某圈低质引战吵架" not in ranked_titles
        assert ranked_titles.index("航空飞艇浮空引擎实测") < ranked_titles.index("普通工具小更新")

        # 稳定背景同时展示运营置顶与高阈值升格方向，且绝不包含已屏蔽方向
        brief_final = client.get(
            "/api/v1/views/context",
            params={"branch_id": "amaidesu", "target_visibility": "public"},
        ).json()["stable_brief"]
        assert "航空飞艇" in brief_final
        assert "星光乐队" in brief_final
        assert "低质引战" not in brief_final


def test_digest_rule_sighting_extraction_and_self_chat_feedback_loop(tmp_path: Path) -> None:
    """验证整理引擎闭环：browsed 事件整理成带事件日/标签的见闻 -> 后续麦麦发言聊及自动标消费并累计正向互动次数。"""
    clock = _Clock(_ts_ms(2026, 12, 7, 13, 0))
    cfg = MaiGOConfig(
        db_path=str(tmp_path / "loop.sqlite3"),
        synthesizer=SynthesizerConfig(auto_background=False),
    )
    app = create_app(cfg, clock_ms=clock)

    with TestClient(app) as client:
        # 1. 上报一条携带见闻元数据的浏览事件
        ev1 = client.post(
            "/api/v1/events",
            json={
                "idempotency_key": "browsed-vinyl-1",
                "branch_id": "bilibili_ops",
                "occurred_at_ms": clock(),
                "kind": "browsed",
                "actor_role": "self",
                "visibility": "public",
                "summary": "刷到星海黑胶唱片展定于2026年12月20日开展",
                "reaction": "封面设计太好看了",
                "metadata": {
                    "topic_title": "星海黑胶唱片展",
                    "event_date": "2026-12-20",
                    "tags": ["黑胶唱片"],
                    "source_url": "https://example.com/vinyl",
                },
            },
        )
        assert ev1.status_code == 200
        syn1 = client.post("/api/v1/dashboard/synthesize")
        assert syn1.status_code == 200
        assert syn1.json()["report"]["created_topics"] == 1

        topics = client.get("/api/v1/dashboard/topics").json()["items"]
        assert len(topics) == 1
        assert topics[0]["scope_type"] == "world"
        assert topics[0]["event_date"] == "2026-12-20"
        assert topics[0]["tags"] == ["黑胶唱片"]

        # 2. 半小时后麦麦在 QQ 群主动聊到这个唱片展 -> 自动标已消费并把正向聊过次数推进
        clock.advance_ms(1800_000)
        ev2 = client.post(
            "/api/v1/events",
            json={
                "idempotency_key": "qq-chat-vinyl-1",
                "branch_id": "maibot",
                "occurred_at_ms": clock(),
                "kind": "speech",
                "actor_role": "self",
                "visibility": "group",
                "context_scope": "group:stream-1",
                "summary": "在群里跟大家聊起星海黑胶唱片展",
                "verbatim": "我刚刷到星海黑胶唱片展12月20号开展，封面超好看你们知道吗",
            },
        )
        assert ev2.status_code == 200
        syn2 = client.post("/api/v1/dashboard/synthesize")
        assert syn2.status_code == 200
        assert syn2.json()["report"]["marked_topic_consumptions"] >= 1

        topics_after = client.get("/api/v1/dashboard/topics").json()["items"]
        assert "maibot" in topics_after[0]["consumed_branches"]

        interests = client.get("/api/v1/dashboard/interests").json()["items"]
        vinyl = next((i for i in interests if i["tag"] == "黑胶唱片"), None)
        assert vinyl is not None
        assert vinyl["positive_chat_count"] >= 2  # 首次带反应 + 群聊再次正向提及


def test_recall_includes_public_source_url_and_hides_private_url(tmp_path: Path) -> None:
    """公开见闻在关键词召回与日期召回时原样保留公开链接，私密见闻绝不透传链接。"""
    assert branch_label("hermes_research") == "后台查证"

    clock = _Clock(_ts_ms(2026, 12, 3, 16, 0))
    cfg = MaiGOConfig(
        db_path=str(tmp_path / "url_recall.sqlite3"),
        synthesizer=SynthesizerConfig(auto_background=False),
    )
    app = create_app(cfg, clock_ms=clock)
    public_url = "https://www.bilibili.com/video/BV1demo987654321"
    private_url = "https://example.com/private-note-12345678"

    with TestClient(app) as client:
        r1 = client.post(
            "/api/v1/sightings",
            json={
                "branch_id": "bilibili_ops",
                "idempotency_key": "url-recall-public-1",
                "title": "星穹模组魔性鬼畜合集",
                "summary": "B站刷到星穹模组魔性鬼畜合集，评论区都在刷同款洗脑旋律。",
                "reaction": "笑到停不下来",
                "scope_type": "world",
                "epistemic": "confirmed",
                "visibility": "public",
                "event_date": "2026-12-05",
                "source_platform": "bilibili",
                "source_url": public_url,
                "tags": ["鬼畜", "星穹模组"],
            },
        )
        assert r1.status_code == 200

        r2 = client.post(
            "/api/v1/sightings",
            json={
                "branch_id": "tg_channels",
                "idempotency_key": "url-recall-private-1",
                "title": "私密暗号测试笔记",
                "summary": "仅限私聊备忘的暗号测试笔记。",
                "scope_type": "world",
                "epistemic": "confirmed",
                "visibility": "private",
                "source_platform": "telegram",
                "source_url": private_url,
            },
        )
        assert r2.status_code == 200

        # 关键词召回：保留公开视频完整 URL（不被数字脱敏破坏）
        rec_kw = client.get(
            "/api/v1/views/recall",
            params={
                "query": "星穹模组魔性鬼畜",
                "branch_id": "maibot",
                "target_visibility": "group",
                "limit": 5,
            },
        )
        assert rec_kw.status_code == 200
        kw_text = rec_kw.json()["text"]
        assert f"链接：{public_url}" in kw_text
        assert private_url not in kw_text

        # 日期直查召回：同样透传公开链接
        rec_date = client.get(
            "/api/v1/views/recall",
            params={
                "query": "12月5号星穹模组",
                "branch_id": "maibot",
                "target_visibility": "public",
                "time_range": "2026-12-05",
                "limit": 5,
            },
        )
        assert rec_date.status_code == 200
        assert f"链接：{public_url}" in rec_date.json()["text"]

        # 私密召回：虽能查到私密记录，但也不外泄私密链接
        rec_priv = client.get(
            "/api/v1/views/recall",
            params={
                "query": "私密暗号测试笔记",
                "branch_id": "maibot",
                "target_visibility": "private",
                "limit": 5,
            },
        )
        assert rec_priv.status_code == 200
        assert "私密暗号测试笔记" in rec_priv.json()["text"]
        assert private_url not in rec_priv.json()["text"]


def test_heartbeat_embodied_load_and_incremental_cross_branch_topics(tmp_path: Path) -> None:
    """验证心跳上报身体负荷会透传进常驻端视图，且按游标只向直播端增量下发非本端的公开与群聊话题。"""
    clock = _Clock(_ts_ms(2026, 12, 8, 21, 0))
    cfg = MaiGOConfig(
        db_path=str(tmp_path / "embodied_hb.sqlite3"),
        synthesizer=SynthesizerConfig(auto_background=False),
    )
    app = create_app(cfg, clock_ms=clock)

    with TestClient(app) as client:
        # 1. 开播前先入库一条基准话题，确定签出游标
        base_resp = client.post(
            "/api/v1/sightings",
            json={
                "branch_id": "bilibili_ops",
                "idempotency_key": "base-topic-1",
                "title": "开播前看的新番资讯",
                "summary": "开播前刷到的新番情报。",
                "scope_type": "world",
                "epistemic": "confirmed",
                "visibility": "public",
            },
        )
        assert base_resp.status_code == 200
        base_topic_id = int(base_resp.json()["topic_id"])

        # 2. 直播端开播签出
        co = client.post(
            "/api/v1/sessions/checkout",
            json={
                "branch_id": "amaidesu",
                "external_session_id": "live-embodied-1",
                "kind": "live",
                "visibility": "public",
                "title": "晚间杂谈联动",
                "platform": "bilibili",
                "room_id": "1001",
            },
        )
        assert co.status_code == 200
        checkout_id = co.json()["checkout_id"]

        # 3. 播中上报高占用身体负荷，并在另一个常驻端写入 1 条公开公共话题与 3 条应严格过滤的隐私/传闻/本端话题
        hb1 = client.post(
            f"/api/v1/sessions/{checkout_id}/heartbeat",
            json={
                "segment_title": "造机械工厂",
                "live_activity": {
                    "game": "Minecraft",
                    "current_activity": "正在连接风车齿轮箱",
                    "speaking": True,
                    "hands_busy": True,
                    "attention_load": "high",
                    "last_speech_end_ms": clock(),
                },
            },
        )
        assert hb1.status_code == 200

        ctx_resp = client.get(
            "/api/v1/views/context",
            params={"branch_id": "maibot", "target_visibility": "group"},
        )
        assert ctx_resp.status_code == 200
        ctx_data = ctx_resp.json()
        assert len(ctx_data["active_sessions"]) == 1
        live_st = ctx_data["active_sessions"][0]["live_status"]
        assert live_st["speaking"] is True
        assert live_st["hands_busy"] is True
        assert live_st["attention_load"] == "high"
        assert "双手正在游戏操作中" in ctx_data["live_context"]
        assert "正在对着直播间开口说话" in ctx_data["live_context"]

        # 播中各分支写入候选题：只有 public/group + world + 非本端 的这两条允许上推给直播间
        assert (
            client.post(
                "/api/v1/sightings",
                json={
                    "branch_id": "maibot",
                    "idempotency_key": "hb-pub-world",
                    "title": "群里刚聊到的开源向量引擎",
                    "summary": "群里好几位都在讨论新的端侧向量检索基准测试。",
                    "scope_type": "world",
                    "epistemic": "confirmed",
                    "visibility": "public",
                    "source_platform": "qq",
                },
            ).status_code
            == 200
        )
        assert (
            client.post(
                "/api/v1/sightings",
                json={
                    "branch_id": "maibot",
                    "idempotency_key": "hb-grp-only",
                    "title": "群内专属梗图",
                    "summary": "仅限白名单群内流转的闲聊。",
                    "scope_type": "world",
                    "epistemic": "confirmed",
                    "visibility": "group",
                },
            ).status_code
            == 200
        )
        assert (
            client.post(
                "/api/v1/sightings",
                json={
                    "branch_id": "maibot",
                    "idempotency_key": "hb-peer-priv",
                    "title": "群友私人日程",
                    "summary": "群友甲明天要去体检。",
                    "scope_type": "peer",
                    "epistemic": "confirmed",
                    "visibility": "group",
                    "origin_scope": "qq:group:10001",
                },
            ).status_code
            == 200
        )
        assert (
            client.post(
                "/api/v1/sightings",
                json={
                    "branch_id": "bilibili_ops",
                    "idempotency_key": "hb-rumor-1",
                    "title": "小道未证实传闻",
                    "summary": "传闻某活动下个月改期。",
                    "scope_type": "world",
                    "epistemic": "rumor",
                    "visibility": "public",
                },
            ).status_code
            == 200
        )
        assert (
            client.post(
                "/api/v1/sightings",
                json={
                    "branch_id": "amaidesu",
                    "idempotency_key": "hb-self-branch",
                    "title": "直播端自己的见闻",
                    "summary": "本端自己的记录不重复回推。",
                    "scope_type": "world",
                    "epistemic": "confirmed",
                    "visibility": "public",
                },
            ).status_code
            == 200
        )

        # 4. 直播端带增量游标发心跳：拿到公开与群聊两条安全话题，群友私事/传闻/本端记录仍被拦
        hb2 = client.post(
            f"/api/v1/sessions/{checkout_id}/heartbeat",
            json={
                "include_fresh_topics": True,
                "last_topic_id": base_topic_id,
            },
        )
        assert hb2.status_code == 200
        topics = hb2.json()["fresh_topics"]
        # group + world 话题与 public 话题一并按 id 升序下发；peer 群友私事、传闻与本端记录不在其中
        assert [t["title"] for t in topics] == ["群里刚聊到的开源向量引擎", "群内专属梗图"]
        assert topics[0]["source_branch"] == "maibot"

        # 5. 推进游标后再次心跳不再重复下发同一条
        new_cursor = topics[-1]["id"]
        hb3 = client.post(
            f"/api/v1/sessions/{checkout_id}/heartbeat",
            json={
                "include_fresh_topics": True,
                "last_topic_id": new_cursor,
            },
        )
        assert hb3.status_code == 200
        assert hb3.json()["fresh_topics"] == []


def test_sighting_supersedes_archives_old_topic_and_blocks_event_ghost_recall(tmp_path: Path) -> None:
    """验证新见闻声明 supersedes_ids 时自动归档旧误读条，且召回同时排除旧见闻及其直写浏览事件。"""
    clock = _Clock(_ts_ms(2026, 12, 8, 12, 0))
    cfg = MaiGOConfig(
        db_path=str(tmp_path / "supersede.sqlite3"),
        synthesizer=SynthesizerConfig(auto_background=False),
        embedding=EmbeddingConfig(auto_index=True),
    )
    app = create_app(cfg, clock_ms=clock, embedding_client=_HashEmbeddingClient())

    with TestClient(app) as client:
        # 1. 先写入一条把机械飞艇事故猜成谐音段子的误读见闻
        old_res = client.post(
            "/api/v1/sightings",
            json={
                "idempotency_key": "sup-old-wrong-1",
                "branch_id": "tg_channels",
                "title": "机械飞艇谐音梗猜测",
                "summary": "频道里的机械飞艇四号秘密只是一个谐音梗冷笑话。",
                "scope_type": "world",
                "epistemic": "tentative",
                "visibility": "public",
                "source_platform": "telegram",
                "tags": ["机械", "飞艇"],
            },
        )
        assert old_res.status_code == 200
        old_id = int(old_res.json()["topic_id"])
        clock.advance_ms(60_000)

        # 2. 查清后上报新见闻并声明 supersedes_ids=[old_id]
        new_res = client.post(
            "/api/v1/sightings",
            json={
                "idempotency_key": "sup-new-verified-1",
                "branch_id": "hermes_research",
                "title": "机械飞艇四号实为测试事故",
                "summary": "经查证，机械飞艇四号是虚构试飞场的真实结构故障事件，并非纯谐音段子。",
                "scope_type": "world",
                "epistemic": "confirmed",
                "visibility": "public",
                "source_platform": "hermes_research",
                "source_url": "https://example.com/airship-report",
                "tags": ["机械", "飞艇"],
                "supersedes_ids": [old_id],
            },
        )
        assert new_res.status_code == 200
        new_body = new_res.json()
        new_id = int(new_body["topic_id"])
        assert new_body["superseded_ids"] == [old_id]

        # 3. 验证看板中旧条已归档
        archived_items = client.get("/api/v1/dashboard/topics", params={"status": "archived"}).json()["items"]
        assert [it["id"] for it in archived_items] == [old_id]

        # 4. 验证 recall_life（含稀疏 FTS/Trigram 与稠密向量两路）只返带 #new_id 的新见闻，
        #    旧误读文字和底层 sighting_direct 事件均不再出现
        recall_res = client.get(
            "/api/v1/views/recall",
            params={
                "query": "机械飞艇谐音梗",
                "branch_id": "maibot",
                "target_visibility": "group",
                "limit": 8,
            },
        )
        assert recall_res.status_code == 200
        recalled_text = recall_res.json()["text"]
        assert f"[#{new_id} ·" in recalled_text
        assert "虚构试飞场的真实结构故障事件" in recalled_text
        assert "只是一个谐音梗冷笑话" not in recalled_text
        assert f"[#{old_id} ·" not in recalled_text
