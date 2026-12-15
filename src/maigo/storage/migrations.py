"""SQLite 数据库迁移管理。"""

from __future__ import annotations

import sqlite3
from typing import Callable, List, Tuple

from maigo.runtime import ClockMs, get_logger, now_ms
from maigo.storage.schema import EXPECTED_TABLES, SCHEMA_VERSION, build_schema_sql

logger = get_logger("storage.migrations")

MigrationFn = Callable[[sqlite3.Connection], None]


def _column_names(conn: sqlite3.Connection, table_name: str) -> set[str]:
    rows = conn.execute(f"PRAGMA table_info({table_name})").fetchall()
    return {str(row[1]) for row in rows}


def _migrate_v1(conn: sqlite3.Connection) -> None:
    """初始化版本 1：通过幂等 DDL 建立基础业务表与 FTS5 索引。"""
    conn.executescript(build_schema_sql())


def _rebuild_persona_anchors_v2(conn: sqlite3.Connection) -> None:
    """将旧版 persona_anchors 表无损升级为支持 superseded/stale 与替换指针的新表结构。"""
    conn.execute("PRAGMA foreign_keys = OFF")
    try:
        conn.executescript(
            """
            DROP TRIGGER IF EXISTS trg_anchors_ai;
            DROP TRIGGER IF EXISTS trg_anchors_ad;
            DROP TRIGGER IF EXISTS trg_anchors_au;
            DROP INDEX IF EXISTS idx_anchors_status;

            ALTER TABLE persona_anchors RENAME TO _persona_anchors_v1;

            CREATE TABLE persona_anchors (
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

            INSERT INTO persona_anchors (
                id, anchor_type, content, verbatim, source_event_id, branch_id,
                visibility, save_id, target_person_id, status, superseded_by_id,
                note, created_at_ms, updated_at_ms
            )
            SELECT
                id, anchor_type, content, verbatim, source_event_id, branch_id,
                visibility, save_id, target_person_id, status, NULL,
                note, created_at_ms, updated_at_ms
            FROM _persona_anchors_v1;

            DROP TABLE _persona_anchors_v1;

            CREATE INDEX IF NOT EXISTS idx_anchors_status ON persona_anchors (anchor_type, status, updated_at_ms DESC);

            CREATE TRIGGER trg_anchors_ai AFTER INSERT ON persona_anchors BEGIN
                INSERT INTO persona_anchors_fts(rowid, content, verbatim, note)
                VALUES (new.id, new.content, new.verbatim, new.note);
            END;

            CREATE TRIGGER trg_anchors_ad AFTER DELETE ON persona_anchors BEGIN
                INSERT INTO persona_anchors_fts(persona_anchors_fts, rowid, content, verbatim, note)
                VALUES ('delete', old.id, old.content, old.verbatim, old.note);
            END;

            CREATE TRIGGER trg_anchors_au AFTER UPDATE ON persona_anchors BEGIN
                INSERT INTO persona_anchors_fts(persona_anchors_fts, rowid, content, verbatim, note)
                VALUES ('delete', old.id, old.content, old.verbatim, old.note);
                INSERT INTO persona_anchors_fts(rowid, content, verbatim, note)
                VALUES (new.id, new.content, new.verbatim, new.note);
            END;

            INSERT INTO persona_anchors_fts(persona_anchors_fts) VALUES('rebuild');
            """
        )
    finally:
        conn.execute("PRAGMA foreign_keys = ON")


def _migrate_v2(conn: sqlite3.Connection) -> None:
    """升级版本 2：补齐情绪标注与未完事项列、观点与约定演化链、中文 trigram 检索、持续主线与向量表。"""
    chronicle_cols = _column_names(conn, "daily_chronicles")
    if "mood_tag" not in chronicle_cols:
        conn.execute("ALTER TABLE daily_chronicles ADD COLUMN mood_tag TEXT NOT NULL DEFAULT ''")
    if "unfinished_thread" not in chronicle_cols:
        conn.execute("ALTER TABLE daily_chronicles ADD COLUMN unfinished_thread TEXT NOT NULL DEFAULT ''")

    anchor_cols = _column_names(conn, "persona_anchors")
    if "superseded_by_id" not in anchor_cols:
        _rebuild_persona_anchors_v2(conn)

    # 保证历史遗留事件也可被中文 trigram 索引命中
    conn.execute("INSERT INTO experience_events_trigram(experience_events_trigram) VALUES('rebuild')")
    conn.commit()


def _rebuild_embeddings_v3(conn: sqlite3.Connection) -> None:
    """无损重建 memory_embeddings，放宽 item_type 约束以容纳 L0 原件、场次与 L2 关系向量。"""
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'memory_embeddings'"
    ).fetchone()
    ddl = str(row[0] or "") if row is not None else ""
    if "'record'" in ddl and "'relation'" in ddl and "'episode'" in ddl:
        return
    conn.execute("PRAGMA foreign_keys = OFF")
    try:
        conn.executescript(
            """
            DROP INDEX IF EXISTS idx_embeddings_type_model;
            ALTER TABLE memory_embeddings RENAME TO _memory_embeddings_v2;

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

            INSERT INTO memory_embeddings (
                id, item_type, item_id, model, dims, vector_blob, content_hash, updated_at_ms
            )
            SELECT id, item_type, item_id, model, dims, vector_blob, content_hash, updated_at_ms
            FROM _memory_embeddings_v2;

            DROP TABLE _memory_embeddings_v2;
            CREATE INDEX IF NOT EXISTS idx_embeddings_type_model
                ON memory_embeddings (item_type, model, updated_at_ms DESC);
            """
        )
    finally:
        conn.execute("PRAGMA foreign_keys = ON")


def _migrate_v3(conn: sqlite3.Connection) -> None:
    """升级版本 3：补齐日内草稿来源列、扩展向量类型约束，并启用 L0 原件书库与 L2 实体关系索引。"""
    chronicle_cols = _column_names(conn, "daily_chronicles")
    if "draft_source" not in chronicle_cols:
        conn.execute("ALTER TABLE daily_chronicles ADD COLUMN draft_source TEXT NOT NULL DEFAULT 'llm'")

    _rebuild_embeddings_v3(conn)
    conn.execute("INSERT INTO episode_records_fts(episode_records_fts) VALUES('rebuild')")
    conn.execute("INSERT INTO episode_records_trigram(episode_records_trigram) VALUES('rebuild')")
    conn.execute("INSERT INTO knowledge_relations_fts(knowledge_relations_fts) VALUES('rebuild')")
    conn.commit()


def _migrate_v4(conn: sqlite3.Connection) -> None:
    """升级版本 4：为签出场次补齐实时近况 JSON 列，并启用场次双向实时信令表 session_signals。"""
    session_cols = _column_names(conn, "checkout_sessions")
    if "live_status_json" not in session_cols:
        conn.execute("ALTER TABLE checkout_sessions ADD COLUMN live_status_json TEXT NOT NULL DEFAULT '{}'")
    conn.commit()


def _migrate_v5(conn: sqlite3.Connection) -> None:
    """升级版本 5：无损重建 session_signals 以支持 kind='idea' 与可选临时图片引用 media_id。"""
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'session_signals'"
    ).fetchone()
    ddl = str(row[0] or "") if row is not None else ""
    cols = _column_names(conn, "session_signals")
    if "media_id" in cols and "'idea'" in ddl:
        return
    media_expr = "media_id" if "media_id" in cols else "''"
    conn.execute("PRAGMA foreign_keys = OFF")
    try:
        conn.executescript(
            f"""
            DROP INDEX IF EXISTS idx_signals_checkout_dir;
            DROP INDEX IF EXISTS idx_signals_status;
            ALTER TABLE session_signals RENAME TO _session_signals_v4;

            CREATE TABLE session_signals (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                checkout_id TEXT NOT NULL REFERENCES checkout_sessions(checkout_id) ON DELETE CASCADE,
                direction TEXT NOT NULL CHECK (direction IN ('to_live', 'from_live')),
                kind TEXT NOT NULL CHECK (kind IN ('action', 'idea', 'note', 'post')),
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

            INSERT INTO session_signals (
                id, checkout_id, direction, kind, source_branch, source_scope,
                target_branch, target_scope, visibility, requester, content, media_id,
                reply_back, status, reply_note, idempotency_key, notified_at_ms,
                created_at_ms, updated_at_ms
            )
            SELECT
                id, checkout_id, direction, kind, source_branch, source_scope,
                target_branch, target_scope, visibility, requester, content, {media_expr},
                reply_back, status, reply_note, idempotency_key, notified_at_ms,
                created_at_ms, updated_at_ms
            FROM _session_signals_v4;

            DROP TABLE _session_signals_v4;
            CREATE INDEX IF NOT EXISTS idx_signals_checkout_dir ON session_signals (checkout_id, direction, id ASC);
            CREATE INDEX IF NOT EXISTS idx_signals_status ON session_signals (status, updated_at_ms DESC);
            """
        )
    finally:
        conn.execute("PRAGMA foreign_keys = ON")
    conn.commit()


def _migrate_v6(conn: sqlite3.Connection) -> None:
    """升级版本 6：启用往来记录表 interaction_log。

    建表语句已随 apply_migrations 开头的幂等建表脚本执行，这里只兜底确认表与索引就位，
    避免异常残留的旧库带着残缺表运行。
    """
    conn.executescript(
        """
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
        """
    )
    conn.commit()


def _migrate_v7(conn: sqlite3.Connection) -> None:
    """升级版本 7：启用留言板的三张表 board_messages、board_targets、board_materials。

    建表语句已随 apply_migrations 开头的幂等建表脚本执行，这里只兜底确认表与索引就位，
    避免异常残留的旧库带着残缺表运行。
    """
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS board_messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            source_event_id INTEGER NOT NULL REFERENCES experience_events(id) ON DELETE CASCADE,
            source_branch TEXT NOT NULL,
            visibility TEXT NOT NULL CHECK (visibility IN ('public', 'group', 'private')),
            created_at_ms INTEGER NOT NULL
        );

        CREATE INDEX IF NOT EXISTS idx_board_messages_created
            ON board_messages (created_at_ms DESC, id DESC);

        CREATE TABLE IF NOT EXISTS board_targets (
            message_id INTEGER NOT NULL REFERENCES board_messages(id) ON DELETE CASCADE,
            target_branch TEXT NOT NULL,
            read_at_ms INTEGER,
            checkout_id TEXT NOT NULL DEFAULT '',
            PRIMARY KEY (message_id, target_branch)
        );

        CREATE INDEX IF NOT EXISTS idx_board_targets_unread
            ON board_targets (target_branch, read_at_ms);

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
        """
    )
    conn.commit()


def _migrate_v8(conn: sqlite3.Connection) -> None:
    """升级版本 8：启用日程安排主表 schedule_items 与定期单次例外表 schedule_exceptions。

    建表语句已随 apply_migrations 开头的幂等建表脚本执行，这里兜底确保旧库表与索引齐备。
    """
    conn.executescript(
        """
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
    )
    conn.commit()


def _table_exists(conn: sqlite3.Connection, table_name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
        (table_name,),
    ).fetchone()
    return row is not None


def _ensure_topic_seeds_v9_columns(conn: sqlite3.Connection) -> None:
    """在执行建表脚本前为旧库 topic_seeds 补齐 v9 新增列，避免索引与 FTS 触发器引用缺列报错。"""
    if not _table_exists(conn, "topic_seeds"):
        return
    cols = _column_names(conn, "topic_seeds")
    additions = (
        ("scope_type", "TEXT NOT NULL DEFAULT 'self'"),
        ("epistemic", "TEXT NOT NULL DEFAULT 'confirmed'"),
        ("event_date", "TEXT"),
        ("event_end_date", "TEXT"),
        ("event_time_label", "TEXT NOT NULL DEFAULT ''"),
        ("origin_scope", "TEXT NOT NULL DEFAULT ''"),
        ("source_platform", "TEXT NOT NULL DEFAULT ''"),
        ("source_url", "TEXT NOT NULL DEFAULT ''"),
        ("source_author", "TEXT NOT NULL DEFAULT ''"),
        ("subject_person_id", "INTEGER REFERENCES persons(id) ON DELETE SET NULL"),
        ("tags_json", "TEXT NOT NULL DEFAULT '[]'"),
        ("cross_branch_allowed", "INTEGER NOT NULL DEFAULT 1"),
    )
    changed = False
    for col_name, col_def in additions:
        if col_name not in cols:
            conn.execute(f"ALTER TABLE topic_seeds ADD COLUMN {col_name} {col_def}")
            changed = True
    if changed:
        conn.commit()


def _rebuild_embeddings_v9(conn: sqlite3.Connection) -> None:
    """无损重建 memory_embeddings，扩展 item_type 约束以容纳见闻库（topic）语义向量。"""
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'memory_embeddings'"
    ).fetchone()
    ddl = str(row[0] or "") if row is not None else ""
    if "'topic'" in ddl:
        return
    conn.execute("PRAGMA foreign_keys = OFF")
    try:
        conn.executescript(
            """
            DROP INDEX IF EXISTS idx_embeddings_type_model;
            ALTER TABLE memory_embeddings RENAME TO _memory_embeddings_v8;

            CREATE TABLE memory_embeddings (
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

            INSERT INTO memory_embeddings (
                id, item_type, item_id, model, dims, vector_blob, content_hash, updated_at_ms
            )
            SELECT id, item_type, item_id, model, dims, vector_blob, content_hash, updated_at_ms
            FROM _memory_embeddings_v8;

            DROP TABLE _memory_embeddings_v8;
            CREATE INDEX IF NOT EXISTS idx_embeddings_type_model
                ON memory_embeddings (item_type, model, updated_at_ms DESC);
            """
        )
    finally:
        conn.execute("PRAGMA foreign_keys = ON")


def _migrate_v9(conn: sqlite3.Connection) -> None:
    """升级版本 9：扩展见闻库多维语义列、全文/三元组索引、向量约束与兴趣热度表。

    处理顺序：补齐旧库列 -> 先重建 FTS5/Trigram 索引使其与存量行对齐（避免后续 UPDATE 触发外部内容 FTS 删空报错）
    -> 回填存量话题的来源平台、默认视角与原始会话作用域 -> 放宽 memory_embeddings 约束以支持 topic 向量
    -> 再次重建见闻库 FTS5 与 Trigram 索引。
    """
    _ensure_topic_seeds_v9_columns(conn)
    conn.execute("INSERT INTO topic_seeds_fts(topic_seeds_fts) VALUES('rebuild')")
    conn.execute("INSERT INTO topic_seeds_trigram(topic_seeds_trigram) VALUES('rebuild')")

    # 存量话题按 source_branch 合理回填视角与来源平台：外部浏览端归为 world，其余旧记录保留 self
    conn.execute(
        """
        UPDATE topic_seeds
        SET scope_type = CASE
            WHEN lower(source_branch) IN ('bilibili', 'bilibili_ops', 'rss', 'rss_collector', 'x', 'twitter', 'daily')
            THEN 'world'
            ELSE scope_type
        END
        WHERE scope_type = 'self'
        """
    )
    conn.execute(
        """
        UPDATE topic_seeds
        SET source_platform = CASE
            WHEN lower(source_branch) LIKE '%maibot%' OR lower(source_branch) LIKE '%qq%' THEN 'qq'
            WHEN lower(source_branch) LIKE '%amaidesu%' OR lower(source_branch) LIKE '%live%' THEN 'live'
            WHEN lower(source_branch) LIKE '%bili%' THEN 'bilibili'
            WHEN lower(source_branch) IN ('x', 'twitter') THEN 'x'
            WHEN lower(source_branch) LIKE '%rss%' THEN 'rss'
            WHEN lower(source_branch) LIKE '%mc%' OR lower(source_branch) LIKE '%minecraft%' THEN 'minecraft'
            WHEN lower(source_branch) LIKE '%daily%' THEN 'daily'
            WHEN lower(source_branch) = 'operator' THEN 'manual'
            ELSE source_branch
        END
        WHERE source_platform = ''
        """
    )
    conn.execute(
        """
        UPDATE topic_seeds
        SET origin_scope = COALESCE(
            (SELECT e.context_scope FROM experience_events e WHERE e.id = topic_seeds.source_event_id),
            ''
        )
        WHERE origin_scope = '' AND source_event_id IS NOT NULL
        """
    )

    _rebuild_embeddings_v9(conn)
    conn.execute("INSERT INTO topic_seeds_fts(topic_seeds_fts) VALUES('rebuild')")
    conn.execute("INSERT INTO topic_seeds_trigram(topic_seeds_trigram) VALUES('rebuild')")
    conn.commit()


def _migrate_v10(conn: sqlite3.Connection) -> None:
    """升级版本 10：为签出场次补充直播阶段、候场倒计时与直播间地址三列。

    直播端在开播前可选地先进入候场倒计时（``phase='prelive'``），并在倒计时
    结束后经心跳把阶段切回 ``live``；直播中若临时处理技术问题可切到
    ``maintenance``。这三列全部带默认值，旧库升级即等价于“这些端一直是正式
    直播态”，其他接入端行为不受影响。
    """
    cols = _column_names(conn, "checkout_sessions")
    if "phase" not in cols:
        conn.execute(
            "ALTER TABLE checkout_sessions ADD COLUMN phase TEXT NOT NULL DEFAULT 'live' "
            "CHECK (phase IN ('prelive', 'live', 'maintenance'))"
        )
    if "countdown_ends_at_ms" not in cols:
        conn.execute("ALTER TABLE checkout_sessions ADD COLUMN countdown_ends_at_ms INTEGER")
    if "stream_url" not in cols:
        conn.execute("ALTER TABLE checkout_sessions ADD COLUMN stream_url TEXT NOT NULL DEFAULT ''")
    conn.commit()


def _migrate_v11(conn: sqlite3.Connection) -> None:
    """升级版本 11：无损重建 session_signals 以支持 kind='recap'（下播小结信令）。

    正式直播签入时 MaiGO 会拼装一条 ``from_live``/``recap`` 小结信令进待外发队列，
    供常驻端发群转述本场；SQLite 无法原地修改 CHECK 约束，只能按既有行重建整表，
    除 kind 枚举扩一项外其余列与数据保持原样。
    """
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'session_signals'"
    ).fetchone()
    ddl = str(row[0] or "") if row is not None else ""
    if "'recap'" in ddl:
        return
    conn.execute("PRAGMA foreign_keys = OFF")
    try:
        conn.executescript(
            """
            DROP INDEX IF EXISTS idx_signals_checkout_dir;
            DROP INDEX IF EXISTS idx_signals_status;
            ALTER TABLE session_signals RENAME TO _session_signals_v10;

            CREATE TABLE session_signals (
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

            INSERT INTO session_signals (
                id, checkout_id, direction, kind, source_branch, source_scope,
                target_branch, target_scope, visibility, requester, content, media_id,
                reply_back, status, reply_note, idempotency_key, notified_at_ms,
                created_at_ms, updated_at_ms
            )
            SELECT
                id, checkout_id, direction, kind, source_branch, source_scope,
                target_branch, target_scope, visibility, requester, content, media_id,
                reply_back, status, reply_note, idempotency_key, notified_at_ms,
                created_at_ms, updated_at_ms
            FROM _session_signals_v10;

            DROP TABLE _session_signals_v10;
            CREATE INDEX IF NOT EXISTS idx_signals_checkout_dir ON session_signals (checkout_id, direction, id ASC);
            CREATE INDEX IF NOT EXISTS idx_signals_status ON session_signals (status, updated_at_ms DESC);
            """
        )
    finally:
        conn.execute("PRAGMA foreign_keys = ON")
    conn.commit()


MIGRATIONS: List[Tuple[int, MigrationFn]] = [
    (1, _migrate_v1),
    (2, _migrate_v2),
    (3, _migrate_v3),
    (4, _migrate_v4),
    (5, _migrate_v5),
    (6, _migrate_v6),
    (7, _migrate_v7),
    (8, _migrate_v8),
    (9, _migrate_v9),
    (10, _migrate_v10),
    (11, _migrate_v11),
]


def apply_migrations(conn: sqlite3.Connection, *, clock_ms: ClockMs = now_ms) -> int:
    """按版本号顺序幂等执行迁移，并返回最终 Schema 版本号。"""
    # 若是升级旧库，需先补齐已有表的新增列，再执行全量幂等 DDL（含新索引与 FTS 触发器）
    _ensure_topic_seeds_v9_columns(conn)
    conn.executescript(build_schema_sql())
    rows = conn.execute("SELECT version FROM schema_migrations ORDER BY version ASC").fetchall()
    applied = {int(row[0]) for row in rows}

    for version, fn in MIGRATIONS:
        if version in applied:
            continue
        fn(conn)
        conn.execute(
            "INSERT OR IGNORE INTO schema_migrations (version, applied_at_ms) VALUES (?, ?)",
            (version, int(clock_ms())),
        )
        conn.commit()
        logger.info(f"数据库迁移已应用至版本 v{version}")

    verify_expected_tables(conn)
    return SCHEMA_VERSION


def verify_expected_tables(conn: sqlite3.Connection) -> None:
    """校验全部预期表存在，缺一即报错，避免带着残缺库运行。"""
    rows = conn.execute("SELECT name FROM sqlite_master WHERE type IN ('table', 'view')").fetchall()
    existing = {str(row[0]) for row in rows}
    missing = [name for name in EXPECTED_TABLES if name not in existing]
    if missing:
        raise RuntimeError(f"数据库缺少必要表或虚表: {', '.join(missing)}")
