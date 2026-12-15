"""SQLite 表结构定义与唯一事实源。

所有时间戳字段均采用 Unix epoch 毫秒整数（``*_ms``）。
"""

from __future__ import annotations

SCHEMA_VERSION: int = 11

EXPECTED_TABLES: tuple[str, ...] = (
    "schema_migrations",
    "experience_events",
    "experience_events_fts",
    "experience_events_trigram",
    "daily_chronicles",
    "life_arcs",
    "persona_anchors",
    "persona_anchors_fts",
    "topic_seeds",
    "topic_seeds_fts",
    "topic_seeds_trigram",
    "interest_profiles",
    "persons",
    "person_identities",
    "person_interactions",
    "bind_tokens",
    "identity_candidates",
    "forget_identities",
    "checkout_sessions",
    "session_signals",
    "branch_presence",
    "save_states",
    "memory_embeddings",
    "episodes",
    "episode_records",
    "episode_records_fts",
    "episode_records_trigram",
    "knowledge_entities",
    "knowledge_relations",
    "knowledge_relations_fts",
    "interaction_log",
    "board_messages",
    "board_targets",
    "board_materials",
    "schedule_items",
    "schedule_exceptions",
)

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS schema_migrations (
    version INTEGER PRIMARY KEY,
    applied_at_ms INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS experience_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    idempotency_key TEXT NOT NULL,
    branch_id TEXT NOT NULL,
    occurred_at_ms INTEGER NOT NULL,
    ingested_at_ms INTEGER NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('speech', 'interaction', 'browsed', 'milestone', 'promise_update', 'forget_request')),
    actor_role TEXT NOT NULL CHECK (actor_role IN ('self', 'peer', 'system')),
    visibility TEXT NOT NULL CHECK (visibility IN ('public', 'group', 'private')),
    context_scope TEXT NOT NULL DEFAULT '',
    actors_json TEXT NOT NULL DEFAULT '[]',
    summary TEXT NOT NULL,
    verbatim TEXT NOT NULL DEFAULT '',
    reaction TEXT NOT NULL DEFAULT '',
    save_id TEXT,
    metadata_json TEXT NOT NULL DEFAULT '{}',
    synthesized_at_ms INTEGER,
    UNIQUE (branch_id, idempotency_key)
);

CREATE INDEX IF NOT EXISTS idx_events_occurred ON experience_events (occurred_at_ms DESC);
CREATE INDEX IF NOT EXISTS idx_events_unsynth ON experience_events (synthesized_at_ms, occurred_at_ms ASC);
CREATE INDEX IF NOT EXISTS idx_events_save ON experience_events (save_id, occurred_at_ms DESC);

CREATE VIRTUAL TABLE IF NOT EXISTS experience_events_fts USING fts5(
    summary,
    verbatim,
    reaction,
    context_scope,
    content='experience_events',
    content_rowid='id'
);

CREATE TRIGGER IF NOT EXISTS trg_events_ai AFTER INSERT ON experience_events BEGIN
    INSERT INTO experience_events_fts(rowid, summary, verbatim, reaction, context_scope)
    VALUES (new.id, new.summary, new.verbatim, new.reaction, new.context_scope);
END;

CREATE TRIGGER IF NOT EXISTS trg_events_ad AFTER DELETE ON experience_events BEGIN
    INSERT INTO experience_events_fts(experience_events_fts, rowid, summary, verbatim, reaction, context_scope)
    VALUES ('delete', old.id, old.summary, old.verbatim, old.reaction, old.context_scope);
END;

CREATE TRIGGER IF NOT EXISTS trg_events_au AFTER UPDATE ON experience_events BEGIN
    INSERT INTO experience_events_fts(experience_events_fts, rowid, summary, verbatim, reaction, context_scope)
    VALUES ('delete', old.id, old.summary, old.verbatim, old.reaction, old.context_scope);
    INSERT INTO experience_events_fts(rowid, summary, verbatim, reaction, context_scope)
    VALUES (new.id, new.summary, new.verbatim, new.reaction, new.context_scope);
END;

CREATE VIRTUAL TABLE IF NOT EXISTS experience_events_trigram USING fts5(
    summary,
    verbatim,
    reaction,
    context_scope,
    content='experience_events',
    content_rowid='id',
    tokenize='trigram'
);

CREATE TRIGGER IF NOT EXISTS trg_events_tri_ai AFTER INSERT ON experience_events BEGIN
    INSERT INTO experience_events_trigram(rowid, summary, verbatim, reaction, context_scope)
    VALUES (new.id, new.summary, new.verbatim, new.reaction, new.context_scope);
END;

CREATE TRIGGER IF NOT EXISTS trg_events_tri_ad AFTER DELETE ON experience_events BEGIN
    INSERT INTO experience_events_trigram(experience_events_trigram, rowid, summary, verbatim, reaction, context_scope)
    VALUES ('delete', old.id, old.summary, old.verbatim, old.reaction, old.context_scope);
END;

CREATE TRIGGER IF NOT EXISTS trg_events_tri_au AFTER UPDATE ON experience_events BEGIN
    INSERT INTO experience_events_trigram(experience_events_trigram, rowid, summary, verbatim, reaction, context_scope)
    VALUES ('delete', old.id, old.summary, old.verbatim, old.reaction, old.context_scope);
    INSERT INTO experience_events_trigram(rowid, summary, verbatim, reaction, context_scope)
    VALUES (new.id, new.summary, new.verbatim, new.reaction, new.context_scope);
END;

CREATE TABLE IF NOT EXISTS daily_chronicles (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    day_key TEXT NOT NULL,
    slot_key TEXT NOT NULL CHECK (slot_key IN ('yesterday_carry', 'morning', 'afternoon', 'evening', 'late_night')),
    status TEXT NOT NULL CHECK (status IN ('open', 'sealed')),
    body TEXT NOT NULL DEFAULT '',
    public_body TEXT NOT NULL DEFAULT '',
    group_body TEXT NOT NULL DEFAULT '',
    mood_tag TEXT NOT NULL DEFAULT '',
    unfinished_thread TEXT NOT NULL DEFAULT '',
    draft_source TEXT NOT NULL DEFAULT 'llm' CHECK (draft_source IN ('llm', 'rule')),
    source_event_ids_json TEXT NOT NULL DEFAULT '[]',
    sealed_at_ms INTEGER,
    updated_at_ms INTEGER NOT NULL,
    UNIQUE (day_key, slot_key)
);

CREATE TABLE IF NOT EXISTS life_arcs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    summary TEXT NOT NULL,
    public_summary TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'paused', 'completed')),
    visibility TEXT NOT NULL DEFAULT 'public' CHECK (visibility IN ('public', 'group', 'private')),
    save_id TEXT,
    mood_hint TEXT NOT NULL DEFAULT '',
    source_event_ids_json TEXT NOT NULL DEFAULT '[]',
    last_event_at_ms INTEGER NOT NULL,
    created_at_ms INTEGER NOT NULL,
    updated_at_ms INTEGER NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_life_arcs_active ON life_arcs (status, last_event_at_ms DESC);

CREATE TABLE IF NOT EXISTS persons (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    display_name TEXT NOT NULL,
    notes TEXT NOT NULL DEFAULT '',
    visibility_tier TEXT NOT NULL DEFAULT 'public' CHECK (visibility_tier IN ('public', 'group', 'private')),
    created_at_ms INTEGER NOT NULL,
    updated_at_ms INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS persona_anchors (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    anchor_type TEXT NOT NULL CHECK (anchor_type IN ('stance', 'promise')),
    content TEXT NOT NULL,
    verbatim TEXT NOT NULL DEFAULT '',
    source_event_id INTEGER REFERENCES experience_events(id) ON DELETE SET NULL,
    branch_id TEXT NOT NULL,
    visibility TEXT NOT NULL DEFAULT 'public' CHECK (visibility IN ('public', 'group', 'private')),
    save_id TEXT,
    target_person_id INTEGER REFERENCES persons(id) ON DELETE SET NULL,
    status TEXT NOT NULL CHECK (status IN ('active', 'open', 'closed', 'void', 'superseded', 'stale')),
    superseded_by_id INTEGER REFERENCES persona_anchors(id) ON DELETE SET NULL,
    note TEXT NOT NULL DEFAULT '',
    created_at_ms INTEGER NOT NULL,
    updated_at_ms INTEGER NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_anchors_status ON persona_anchors (anchor_type, status, updated_at_ms DESC);

CREATE VIRTUAL TABLE IF NOT EXISTS persona_anchors_fts USING fts5(
    content,
    verbatim,
    note,
    content='persona_anchors',
    content_rowid='id'
);

CREATE TRIGGER IF NOT EXISTS trg_anchors_ai AFTER INSERT ON persona_anchors BEGIN
    INSERT INTO persona_anchors_fts(rowid, content, verbatim, note)
    VALUES (new.id, new.content, new.verbatim, new.note);
END;

CREATE TRIGGER IF NOT EXISTS trg_anchors_ad AFTER DELETE ON persona_anchors BEGIN
    INSERT INTO persona_anchors_fts(persona_anchors_fts, rowid, content, verbatim, note)
    VALUES ('delete', old.id, old.content, old.verbatim, old.note);
END;

CREATE TRIGGER IF NOT EXISTS trg_anchors_au AFTER UPDATE ON persona_anchors BEGIN
    INSERT INTO persona_anchors_fts(persona_anchors_fts, rowid, content, verbatim, note)
    VALUES ('delete', old.id, old.content, old.verbatim, old.note);
    INSERT INTO persona_anchors_fts(rowid, content, verbatim, note)
    VALUES (new.id, new.content, new.verbatim, new.note);
END;

-- 见闻与待聊话题库：承载 B站/X/RSS 外界资讯、群友近况与跨端经历谈资，独立于个人排期
CREATE TABLE IF NOT EXISTS topic_seeds (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    summary TEXT NOT NULL,
    reaction TEXT NOT NULL DEFAULT '',
    source_branch TEXT NOT NULL,
    source_event_id INTEGER REFERENCES experience_events(id) ON DELETE SET NULL,
    visibility TEXT NOT NULL DEFAULT 'public' CHECK (visibility IN ('public', 'group', 'private')),
    consumed_branches_json TEXT NOT NULL DEFAULT '[]',
    status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'archived', 'expired')),
    scope_type TEXT NOT NULL DEFAULT 'world' CHECK (scope_type IN ('world', 'peer', 'self')),
    epistemic TEXT NOT NULL DEFAULT 'confirmed' CHECK (epistemic IN ('confirmed', 'tentative', 'rumor')),
    event_date TEXT,
    event_end_date TEXT,
    event_time_label TEXT NOT NULL DEFAULT '',
    origin_scope TEXT NOT NULL DEFAULT '',
    source_platform TEXT NOT NULL DEFAULT '',
    source_url TEXT NOT NULL DEFAULT '',
    source_author TEXT NOT NULL DEFAULT '',
    subject_person_id INTEGER REFERENCES persons(id) ON DELETE SET NULL,
    tags_json TEXT NOT NULL DEFAULT '[]',
    cross_branch_allowed INTEGER NOT NULL DEFAULT 1,
    created_at_ms INTEGER NOT NULL,
    updated_at_ms INTEGER NOT NULL,
    expires_at_ms INTEGER NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_topics_active ON topic_seeds (status, expires_at_ms, updated_at_ms DESC);
CREATE INDEX IF NOT EXISTS idx_topics_event_date ON topic_seeds (event_date, status);
CREATE INDEX IF NOT EXISTS idx_topics_scope ON topic_seeds (scope_type, visibility, status, updated_at_ms DESC);

CREATE VIRTUAL TABLE IF NOT EXISTS topic_seeds_fts USING fts5(
    title,
    summary,
    reaction,
    tags_json,
    source_author,
    content='topic_seeds',
    content_rowid='id'
);

CREATE TRIGGER IF NOT EXISTS trg_topics_ai AFTER INSERT ON topic_seeds BEGIN
    INSERT INTO topic_seeds_fts(rowid, title, summary, reaction, tags_json, source_author)
    VALUES (new.id, new.title, new.summary, new.reaction, new.tags_json, new.source_author);
END;

CREATE TRIGGER IF NOT EXISTS trg_topics_ad AFTER DELETE ON topic_seeds BEGIN
    INSERT INTO topic_seeds_fts(topic_seeds_fts, rowid, title, summary, reaction, tags_json, source_author)
    VALUES ('delete', old.id, old.title, old.summary, old.reaction, old.tags_json, old.source_author);
END;

CREATE TRIGGER IF NOT EXISTS trg_topics_au AFTER UPDATE ON topic_seeds BEGIN
    INSERT INTO topic_seeds_fts(topic_seeds_fts, rowid, title, summary, reaction, tags_json, source_author)
    VALUES ('delete', old.id, old.title, old.summary, old.reaction, old.tags_json, old.source_author);
    INSERT INTO topic_seeds_fts(rowid, title, summary, reaction, tags_json, source_author)
    VALUES (new.id, new.title, new.summary, new.reaction, new.tags_json, new.source_author);
END;

CREATE VIRTUAL TABLE IF NOT EXISTS topic_seeds_trigram USING fts5(
    title,
    summary,
    reaction,
    tags_json,
    source_author,
    content='topic_seeds',
    content_rowid='id',
    tokenize='trigram'
);

CREATE TRIGGER IF NOT EXISTS trg_topics_tri_ai AFTER INSERT ON topic_seeds BEGIN
    INSERT INTO topic_seeds_trigram(rowid, title, summary, reaction, tags_json, source_author)
    VALUES (new.id, new.title, new.summary, new.reaction, new.tags_json, new.source_author);
END;

CREATE TRIGGER IF NOT EXISTS trg_topics_tri_ad AFTER DELETE ON topic_seeds BEGIN
    INSERT INTO topic_seeds_trigram(topic_seeds_trigram, rowid, title, summary, reaction, tags_json, source_author)
    VALUES ('delete', old.id, old.title, old.summary, old.reaction, old.tags_json, old.source_author);
END;

CREATE TRIGGER IF NOT EXISTS trg_topics_tri_au AFTER UPDATE ON topic_seeds BEGIN
    INSERT INTO topic_seeds_trigram(topic_seeds_trigram, rowid, title, summary, reaction, tags_json, source_author)
    VALUES ('delete', old.id, old.title, old.summary, old.reaction, old.tags_json, old.source_author);
    INSERT INTO topic_seeds_trigram(rowid, title, summary, reaction, tags_json, source_author)
    VALUES (new.id, new.title, new.summary, new.reaction, new.tags_json, new.source_author);
END;

-- 兴趣热度与偏好培养表：由外部见闻接触与麦麦自身正向聊天互动渐进演化，支持运营一键置顶或屏蔽
CREATE TABLE IF NOT EXISTS interest_profiles (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tag TEXT NOT NULL UNIQUE,
    display_name TEXT NOT NULL,
    category TEXT NOT NULL DEFAULT 'general',
    heat_score REAL NOT NULL DEFAULT 0.0,
    exposure_count INTEGER NOT NULL DEFAULT 0,
    positive_chat_count INTEGER NOT NULL DEFAULT 0,
    negative_count INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'emerging' CHECK (status IN ('emerging', 'active', 'promoted', 'pinned', 'muted')),
    last_seen_ms INTEGER NOT NULL,
    last_chatted_ms INTEGER,
    evidence_event_ids_json TEXT NOT NULL DEFAULT '[]',
    notes TEXT NOT NULL DEFAULT '',
    created_at_ms INTEGER NOT NULL,
    updated_at_ms INTEGER NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_interests_status_heat
    ON interest_profiles (status, heat_score DESC, updated_at_ms DESC);

CREATE TABLE IF NOT EXISTS person_identities (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    person_id INTEGER NOT NULL REFERENCES persons(id) ON DELETE CASCADE,
    platform TEXT NOT NULL,
    external_id TEXT NOT NULL,
    external_name TEXT NOT NULL DEFAULT '',
    bind_source TEXT NOT NULL DEFAULT 'manual',
    bound_at_ms INTEGER NOT NULL,
    UNIQUE (platform, external_id)
);

CREATE INDEX IF NOT EXISTS idx_person_identities_pid ON person_identities (person_id);

CREATE TABLE IF NOT EXISTS person_interactions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    person_id INTEGER NOT NULL REFERENCES persons(id) ON DELETE CASCADE,
    branch_id TEXT NOT NULL,
    platform TEXT NOT NULL,
    visibility TEXT NOT NULL DEFAULT 'public' CHECK (visibility IN ('public', 'group', 'private')),
    summary TEXT NOT NULL,
    occurred_at_ms INTEGER NOT NULL,
    source_event_id INTEGER REFERENCES experience_events(id) ON DELETE SET NULL
);

CREATE INDEX IF NOT EXISTS idx_person_interactions_pid ON person_interactions (person_id, occurred_at_ms DESC);

CREATE TABLE IF NOT EXISTS bind_tokens (
    token TEXT PRIMARY KEY,
    person_id INTEGER NOT NULL REFERENCES persons(id) ON DELETE CASCADE,
    platform_hint TEXT NOT NULL DEFAULT '',
    created_at_ms INTEGER NOT NULL,
    expires_at_ms INTEGER NOT NULL,
    used_at_ms INTEGER
);

CREATE TABLE IF NOT EXISTS identity_candidates (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    person_id INTEGER NOT NULL REFERENCES persons(id) ON DELETE CASCADE,
    platform TEXT NOT NULL,
    external_id TEXT NOT NULL,
    external_name TEXT NOT NULL DEFAULT '',
    reason TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'approved', 'rejected')),
    created_at_ms INTEGER NOT NULL,
    resolved_at_ms INTEGER,
    UNIQUE (person_id, platform, external_id)
);

CREATE TABLE IF NOT EXISTS forget_identities (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    identity_hash TEXT NOT NULL UNIQUE,
    platform TEXT NOT NULL,
    created_at_ms INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS checkout_sessions (
    checkout_id TEXT PRIMARY KEY,
    branch_id TEXT NOT NULL,
    external_session_id TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'live' CHECK (kind IN ('live', 'rehearsal')),
    title TEXT NOT NULL DEFAULT '',
    platform TEXT NOT NULL DEFAULT '',
    room_id TEXT NOT NULL DEFAULT '',
    segment_title TEXT NOT NULL DEFAULT '',
    save_id TEXT,
    visibility TEXT NOT NULL DEFAULT 'public' CHECK (visibility IN ('public', 'group', 'private')),
    active INTEGER NOT NULL DEFAULT 1,
    started_at_ms INTEGER NOT NULL,
    last_heartbeat_ms INTEGER NOT NULL,
    ended_at_ms INTEGER,
    live_status_json TEXT NOT NULL DEFAULT '{}',
    -- 直播阶段：prelive=开播前候场倒计时，live=正式直播，maintenance=直播中临时维护调整
    phase TEXT NOT NULL DEFAULT 'live' CHECK (phase IN ('prelive', 'live', 'maintenance')),
    -- 候场阶段的预计正式开播时刻（Unix 毫秒）；非候场阶段为空
    countdown_ends_at_ms INTEGER,
    -- 直播端自报的观众可访问直播间地址；原样透传给其他端（不经模型文本脱敏）
    stream_url TEXT NOT NULL DEFAULT ''
);

CREATE INDEX IF NOT EXISTS idx_checkout_active ON checkout_sessions (active, last_heartbeat_ms DESC);

-- 场次级双向实时信令表：承载常驻社交端与进行中直播/游戏场次之间的秒级行动请求、轻想法、进度回执与主动发声（含可选中转图片引用）
CREATE TABLE IF NOT EXISTS session_signals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    checkout_id TEXT NOT NULL REFERENCES checkout_sessions(checkout_id) ON DELETE CASCADE,
    direction TEXT NOT NULL CHECK (direction IN ('to_live', 'from_live')),
    kind TEXT NOT NULL CHECK (kind IN ('action', 'idea', 'note', 'post', 'recap')),
    source_branch TEXT NOT NULL,
    source_scope TEXT NOT NULL DEFAULT '',
    target_branch TEXT NOT NULL DEFAULT '',
    target_scope TEXT NOT NULL DEFAULT '',
    visibility TEXT NOT NULL DEFAULT 'group' CHECK (visibility IN ('public', 'group', 'private')),
    requester TEXT NOT NULL DEFAULT '',
    content TEXT NOT NULL,
    media_id TEXT NOT NULL DEFAULT '',
    reply_back INTEGER NOT NULL DEFAULT 1,
    status TEXT NOT NULL DEFAULT 'pending' CHECK (
        status IN ('pending', 'delivered', 'accepted', 'done', 'deferred', 'expired')
    ),
    reply_note TEXT NOT NULL DEFAULT '',
    idempotency_key TEXT NOT NULL DEFAULT '',
    notified_at_ms INTEGER,
    created_at_ms INTEGER NOT NULL,
    updated_at_ms INTEGER NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_signals_checkout_dir ON session_signals (checkout_id, direction, id ASC);
CREATE INDEX IF NOT EXISTS idx_signals_status ON session_signals (status, updated_at_ms DESC);

CREATE TABLE IF NOT EXISTS branch_presence (
    branch_id TEXT PRIMARY KEY,
    mode TEXT NOT NULL DEFAULT 'streaming',
    status TEXT NOT NULL DEFAULT 'online',
    detail_json TEXT NOT NULL DEFAULT '{}',
    last_seen_ms INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS save_states (
    save_id TEXT PRIMARY KEY,
    last_branch_id TEXT NOT NULL DEFAULT '',
    summary TEXT NOT NULL DEFAULT '',
    updated_at_ms INTEGER NOT NULL,
    metadata_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS memory_embeddings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    item_type TEXT NOT NULL CHECK (item_type IN ('event', 'anchor', 'arc', 'episode', 'record', 'relation', 'topic')),
    item_id INTEGER NOT NULL,
    model TEXT NOT NULL,
    dims INTEGER NOT NULL,
    vector_blob BLOB NOT NULL,
    content_hash TEXT NOT NULL,
    updated_at_ms INTEGER NOT NULL,
    UNIQUE (item_type, item_id, model)
);

CREATE INDEX IF NOT EXISTS idx_embeddings_type_model ON memory_embeddings (item_type, model, updated_at_ms DESC);

-- L0 原件书库：按场次归档高粒度一手证据，不进日常摘要，仅供按需全文与向量翻查
CREATE TABLE IF NOT EXISTS episodes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    branch_id TEXT NOT NULL,
    external_episode_id TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'live' CHECK (kind IN ('live', 'chat_window', 'game', 'browse')),
    title TEXT NOT NULL DEFAULT '',
    platform TEXT NOT NULL DEFAULT '',
    save_id TEXT,
    visibility TEXT NOT NULL DEFAULT 'public' CHECK (visibility IN ('public', 'group', 'private')),
    started_at_ms INTEGER NOT NULL,
    ended_at_ms INTEGER,
    overview TEXT NOT NULL DEFAULT '',
    metadata_json TEXT NOT NULL DEFAULT '{}',
    updated_at_ms INTEGER NOT NULL,
    UNIQUE (branch_id, external_episode_id)
);

CREATE INDEX IF NOT EXISTS idx_episodes_time ON episodes (started_at_ms DESC);
CREATE INDEX IF NOT EXISTS idx_episodes_save ON episodes (save_id, started_at_ms DESC);

CREATE TABLE IF NOT EXISTS episode_records (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    idempotency_key TEXT NOT NULL,
    episode_id INTEGER REFERENCES episodes(id) ON DELETE SET NULL,
    branch_id TEXT NOT NULL,
    record_type TEXT NOT NULL CHECK (
        record_type IN ('game_event', 'speech', 'timeline_chunk', 'work_doc', 'creature', 'archive_line', 'interaction_fact')
    ),
    actor_role TEXT NOT NULL DEFAULT 'self' CHECK (actor_role IN ('self', 'peer', 'system')),
    visibility TEXT NOT NULL DEFAULT 'public' CHECK (visibility IN ('public', 'group', 'private')),
    occurred_at_ms INTEGER NOT NULL,
    save_id TEXT,
    title TEXT NOT NULL DEFAULT '',
    content TEXT NOT NULL,
    verbatim TEXT NOT NULL DEFAULT '',
    metadata_json TEXT NOT NULL DEFAULT '{}',
    ingested_at_ms INTEGER NOT NULL,
    UNIQUE (branch_id, idempotency_key)
);

CREATE INDEX IF NOT EXISTS idx_ep_records_ep ON episode_records (episode_id, occurred_at_ms ASC);
CREATE INDEX IF NOT EXISTS idx_ep_records_time ON episode_records (occurred_at_ms DESC);
CREATE INDEX IF NOT EXISTS idx_ep_records_save ON episode_records (save_id, occurred_at_ms DESC);

CREATE VIRTUAL TABLE IF NOT EXISTS episode_records_fts USING fts5(
    title,
    content,
    verbatim,
    content='episode_records',
    content_rowid='id'
);

CREATE TRIGGER IF NOT EXISTS trg_ep_records_ai AFTER INSERT ON episode_records BEGIN
    INSERT INTO episode_records_fts(rowid, title, content, verbatim)
    VALUES (new.id, new.title, new.content, new.verbatim);
END;

CREATE TRIGGER IF NOT EXISTS trg_ep_records_ad AFTER DELETE ON episode_records BEGIN
    INSERT INTO episode_records_fts(episode_records_fts, rowid, title, content, verbatim)
    VALUES ('delete', old.id, old.title, old.content, old.verbatim);
END;

CREATE TRIGGER IF NOT EXISTS trg_ep_records_au AFTER UPDATE ON episode_records BEGIN
    INSERT INTO episode_records_fts(episode_records_fts, rowid, title, content, verbatim)
    VALUES ('delete', old.id, old.title, old.content, old.verbatim);
    INSERT INTO episode_records_fts(rowid, title, content, verbatim)
    VALUES (new.id, new.title, new.content, new.verbatim);
END;

CREATE VIRTUAL TABLE IF NOT EXISTS episode_records_trigram USING fts5(
    title,
    content,
    verbatim,
    content='episode_records',
    content_rowid='id',
    tokenize='trigram'
);

CREATE TRIGGER IF NOT EXISTS trg_ep_records_tri_ai AFTER INSERT ON episode_records BEGIN
    INSERT INTO episode_records_trigram(rowid, title, content, verbatim)
    VALUES (new.id, new.title, new.content, new.verbatim);
END;

CREATE TRIGGER IF NOT EXISTS trg_ep_records_tri_ad AFTER DELETE ON episode_records BEGIN
    INSERT INTO episode_records_trigram(episode_records_trigram, rowid, title, content, verbatim)
    VALUES ('delete', old.id, old.title, old.content, old.verbatim);
END;

CREATE TRIGGER IF NOT EXISTS trg_ep_records_tri_au AFTER UPDATE ON episode_records BEGIN
    INSERT INTO episode_records_trigram(episode_records_trigram, rowid, title, content, verbatim)
    VALUES ('delete', old.id, old.title, old.content, old.verbatim);
    INSERT INTO episode_records_trigram(rowid, title, content, verbatim)
    VALUES (new.id, new.title, new.content, new.verbatim);
END;

-- L2 实体与关系图谱：承载人物/玩家/生物/地点/项目实体及其可核验关系事实，避免互动噪音污染时间线
CREATE TABLE IF NOT EXISTS knowledge_entities (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    entity_type TEXT NOT NULL CHECK (entity_type IN ('person', 'player', 'creature', 'place', 'item', 'project', 'concept')),
    name TEXT NOT NULL,
    canonical_key TEXT NOT NULL,
    person_id INTEGER REFERENCES persons(id) ON DELETE SET NULL,
    save_id TEXT,
    visibility TEXT NOT NULL DEFAULT 'public' CHECK (visibility IN ('public', 'group', 'private')),
    summary TEXT NOT NULL DEFAULT '',
    aliases_json TEXT NOT NULL DEFAULT '[]',
    attributes_json TEXT NOT NULL DEFAULT '{}',
    first_seen_ms INTEGER NOT NULL,
    last_seen_ms INTEGER NOT NULL,
    updated_at_ms INTEGER NOT NULL,
    UNIQUE (entity_type, canonical_key)
);

CREATE INDEX IF NOT EXISTS idx_kentities_person ON knowledge_entities (person_id);
CREATE INDEX IF NOT EXISTS idx_kentities_name ON knowledge_entities (name);

CREATE TABLE IF NOT EXISTS knowledge_relations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    idempotency_key TEXT NOT NULL,
    branch_id TEXT NOT NULL,
    subject_entity_id INTEGER NOT NULL REFERENCES knowledge_entities(id) ON DELETE CASCADE,
    predicate TEXT NOT NULL,
    object_entity_id INTEGER REFERENCES knowledge_entities(id) ON DELETE SET NULL,
    object_text TEXT NOT NULL DEFAULT '',
    fact_text TEXT NOT NULL,
    quote TEXT NOT NULL DEFAULT '',
    visibility TEXT NOT NULL DEFAULT 'public' CHECK (visibility IN ('public', 'group', 'private')),
    save_id TEXT,
    episode_id INTEGER REFERENCES episodes(id) ON DELETE SET NULL,
    source_event_id INTEGER REFERENCES experience_events(id) ON DELETE SET NULL,
    confidence REAL NOT NULL DEFAULT 1.0,
    status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'superseded')),
    occurred_at_ms INTEGER NOT NULL,
    updated_at_ms INTEGER NOT NULL,
    UNIQUE (branch_id, idempotency_key)
);

CREATE INDEX IF NOT EXISTS idx_krel_subject ON knowledge_relations (subject_entity_id, status, occurred_at_ms DESC);
CREATE INDEX IF NOT EXISTS idx_krel_object ON knowledge_relations (object_entity_id, status, occurred_at_ms DESC);
CREATE INDEX IF NOT EXISTS idx_krel_time ON knowledge_relations (status, occurred_at_ms DESC);

CREATE VIRTUAL TABLE IF NOT EXISTS knowledge_relations_fts USING fts5(
    predicate,
    object_text,
    fact_text,
    quote,
    content='knowledge_relations',
    content_rowid='id',
    tokenize='trigram'
);

CREATE TRIGGER IF NOT EXISTS trg_krel_ai AFTER INSERT ON knowledge_relations BEGIN
    INSERT INTO knowledge_relations_fts(rowid, predicate, object_text, fact_text, quote)
    VALUES (new.id, new.predicate, new.object_text, new.fact_text, new.quote);
END;

CREATE TRIGGER IF NOT EXISTS trg_krel_ad AFTER DELETE ON knowledge_relations BEGIN
    INSERT INTO knowledge_relations_fts(knowledge_relations_fts, rowid, predicate, object_text, fact_text, quote)
    VALUES ('delete', old.id, old.predicate, old.object_text, old.fact_text, old.quote);
END;

CREATE TRIGGER IF NOT EXISTS trg_krel_au AFTER UPDATE ON knowledge_relations BEGIN
    INSERT INTO knowledge_relations_fts(rowid, predicate, object_text, fact_text, quote)
    VALUES ('delete', old.id, old.predicate, old.object_text, old.fact_text, old.quote);
    INSERT INTO knowledge_relations_fts(rowid, predicate, object_text, fact_text, quote)
    VALUES (new.id, new.predicate, new.object_text, new.fact_text, new.quote);
END;

-- 往来记录表：只追加，记各端与 MaiGO 之间每一次往来的时间、种类、要点与结果；不含任何上报原文等敏感内容
CREATE TABLE IF NOT EXISTS interaction_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    occurred_ms INTEGER NOT NULL,
    branch_id TEXT NOT NULL DEFAULT '',
    kind TEXT NOT NULL,
    shape TEXT NOT NULL DEFAULT '',
    scope TEXT NOT NULL DEFAULT '',
    summary TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL,
    status_code INTEGER,
    duration_ms INTEGER NOT NULL DEFAULT 0,
    detail TEXT NOT NULL DEFAULT ''
);

CREATE INDEX IF NOT EXISTS idx_interaction_log_id ON interaction_log (id DESC);
CREATE INDEX IF NOT EXISTS idx_interaction_log_time ON interaction_log (occurred_ms, id);

-- 留言板：一条留言指向它作为原始事件入库的那一行，文字不在这里重复存；
-- source_branch 与 visibility 是从那条事件抄过来的不变值，抄一份是为了每条读取路径都能就地按可见范围过滤
CREATE TABLE IF NOT EXISTS board_messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source_event_id INTEGER NOT NULL REFERENCES experience_events(id) ON DELETE CASCADE,
    source_branch TEXT NOT NULL,
    visibility TEXT NOT NULL CHECK (visibility IN ('public', 'group', 'private')),
    created_at_ms INTEGER NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_board_messages_created ON board_messages (created_at_ms DESC, id DESC);

-- 提及记录：一条留言提及几个端就有几行；read_at_ms 为空表示那个端还没读（未读）
CREATE TABLE IF NOT EXISTS board_targets (
    message_id INTEGER NOT NULL REFERENCES board_messages(id) ON DELETE CASCADE,
    target_branch TEXT NOT NULL,
    read_at_ms INTEGER,
    checkout_id TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (message_id, target_branch)
);

CREATE INDEX IF NOT EXISTS idx_board_targets_unread
    ON board_targets (target_branch, read_at_ms);

-- 留言的材料：链接直接存地址；图片内容存成文件（与临时图片同一套命名），这里只记文件名
CREATE TABLE IF NOT EXISTS board_materials (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    message_id INTEGER NOT NULL REFERENCES board_messages(id) ON DELETE CASCADE,
    kind TEXT NOT NULL CHECK (kind IN ('image', 'link')),
    url TEXT NOT NULL DEFAULT '',
    title TEXT NOT NULL DEFAULT '',
    mime_type TEXT NOT NULL DEFAULT '',
    size_bytes INTEGER NOT NULL DEFAULT 0,
    file_id TEXT NOT NULL DEFAULT '',
    created_at_ms INTEGER NOT NULL
);

-- 日程安排主表：承载运营录入的单次及定期未来规划（模型只读，作为未来档期的单一事实源）
CREATE TABLE IF NOT EXISTS schedule_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    notes TEXT NOT NULL DEFAULT '',
    category TEXT NOT NULL DEFAULT 'task' CHECK (category IN ('live', 'event', 'task', 'rest')),
    certainty TEXT NOT NULL DEFAULT 'confirmed' CHECK (certainty IN ('confirmed', 'tentative')),
    status TEXT NOT NULL DEFAULT 'planned' CHECK (status IN ('planned', 'done', 'cancelled')),
    visibility TEXT NOT NULL DEFAULT 'public' CHECK (visibility IN ('public', 'group', 'private')),
    start_date TEXT NOT NULL,
    time_mode TEXT NOT NULL DEFAULT 'slot' CHECK (time_mode IN ('all_day', 'slot', 'exact')),
    slot_key TEXT NOT NULL DEFAULT 'evening' CHECK (slot_key IN ('', 'morning', 'afternoon', 'evening', 'late_night')),
    start_time TEXT NOT NULL DEFAULT '',
    end_time TEXT NOT NULL DEFAULT '',
    recurrence TEXT NOT NULL DEFAULT 'none' CHECK (recurrence IN ('none', 'daily', 'weekly', 'monthly')),
    weekdays_json TEXT NOT NULL DEFAULT '[]',
    month_day INTEGER,
    until_date TEXT,
    pin_preview INTEGER NOT NULL DEFAULT 0,
    created_at_ms INTEGER NOT NULL,
    updated_at_ms INTEGER NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_schedule_items_active
    ON schedule_items (status, recurrence, start_date);

-- 定期日程单次例外表：对重复规划中的某一天做临时改期、改时间/文案、标记已完成或单次取消，不破坏母规律
CREATE TABLE IF NOT EXISTS schedule_exceptions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    item_id INTEGER NOT NULL REFERENCES schedule_items(id) ON DELETE CASCADE,
    occurrence_date TEXT NOT NULL,
    action TEXT NOT NULL CHECK (action IN ('override', 'cancelled', 'done')),
    override_date TEXT,
    override_title TEXT,
    override_notes TEXT,
    override_time_mode TEXT CHECK (override_time_mode IS NULL OR override_time_mode IN ('all_day', 'slot', 'exact')),
    override_slot_key TEXT CHECK (override_slot_key IS NULL OR override_slot_key IN ('', 'morning', 'afternoon', 'evening', 'late_night')),
    override_start_time TEXT,
    override_end_time TEXT,
    override_certainty TEXT CHECK (override_certainty IS NULL OR override_certainty IN ('confirmed', 'tentative')),
    created_at_ms INTEGER NOT NULL,
    updated_at_ms INTEGER NOT NULL,
    UNIQUE (item_id, occurrence_date)
);

CREATE INDEX IF NOT EXISTS idx_schedule_exceptions_item
    ON schedule_exceptions (item_id, occurrence_date);
"""


def build_schema_sql() -> str:
    """返回完整建表 DDL（幂等）。"""
    return _SCHEMA_SQL
