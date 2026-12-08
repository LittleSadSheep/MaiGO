"""见闻与待聊话题仓储（topic_seeds）。

职责边界：
在兼容原有话题池与跨分支消费轨迹的基础上，承接多维语义字段：
- 视角归属（``world`` 外界资讯 / ``peer`` 身边人近况 / ``self`` 本人见闻）
- 信源可信度（``confirmed`` 已证实 / ``tentative`` 待定 / ``rumor`` 传闻）
- 独立事件日期（``event_date`` / ``event_end_date`` / ``event_time_label``）
- 群级隐私隔离（``origin_scope``）与跨端传播守卫（``cross_branch_allowed``）
- FTS5 + Trigram 全文检索与按事件日期区间直查
"""

from __future__ import annotations

from datetime import date, timedelta
import json
import sqlite3
from typing import Any, List, Optional, Sequence

from maigo.core.models import TopicSeedRow
from maigo.runtime import ClockMs, now_ms
from maigo.storage.repos._text import build_fts_match, build_trigram_match, extract_query_terms

VALID_SCOPE_TYPES: tuple[str, ...] = ("world", "peer", "self")
VALID_EPISTEMICS: tuple[str, ...] = ("confirmed", "tentative", "rumor")


def infer_source_platform(source_branch: str, explicit_platform: str = "") -> str:
    """根据显式来源平台或来源分支名推断标准平台标识。"""
    clean_exp = (explicit_platform or "").strip().lower()
    if clean_exp:
        return clean_exp[:32]
    low = (source_branch or "").strip().lower()
    if not low:
        return ""
    if "maibot" in low or "qq" in low:
        return "qq"
    if "amaidesu" in low or "live" in low:
        return "live"
    if "bili" in low:
        return "bilibili"
    if low in ("x", "twitter") or "twitter" in low or low.startswith("x_"):
        return "x"
    if "telegram" in low or low.startswith("tg_") or low == "tg":
        return "telegram"
    if "rss" in low:
        return "rss"
    if "minecraft" in low or low == "mc":
        return "minecraft"
    if "daily" in low:
        return "daily"
    if low == "operator":
        return "manual"
    return low[:32]


def _normalize_iso_date(raw: Optional[str]) -> Optional[str]:
    text = (raw or "").strip()
    if not text:
        return None
    try:
        return date.fromisoformat(text).isoformat()
    except ValueError:
        return None


def _clean_tags(tags: Optional[Sequence[str]]) -> List[str]:
    out: List[str] = []
    seen: set[str] = set()
    for item in tags or ():
        clean = " ".join(str(item or "").strip().split())[:32]
        if not clean:
            continue
        key = clean.lower()
        if key in seen:
            continue
        seen.add(key)
        out.append(clean)
        if len(out) >= 8:
            break
    return out


def _scopes_match(origin_scope: str, caller_scope: str) -> bool:
    """判断调用方会话作用域是否与见闻原始会话一致（兼容全串与同群号尾段）。"""
    orig = (origin_scope or "").strip().lower()
    cur = (caller_scope or "").strip().lower()
    if not orig or not cur:
        return False
    if orig == cur:
        return True
    # 兼容一方为 qq:group:12345、另一方为 group:12345 或纯群号尾段的情况
    orig_parts = [p for p in orig.split(":") if p]
    cur_parts = [p for p in cur.split(":") if p]
    if len(orig_parts) >= 2 and len(cur_parts) >= 2 and orig_parts[-2:] == cur_parts[-2:]:
        return True
    return False


def is_sighting_allowed_for_context(
    topic: TopicSeedRow,
    *,
    visibilities: Sequence[str],
    target_visibility: str = "public",
    branch_id: str = "",
    context_scope: str = "",
    strict_scope: bool = True,
) -> bool:
    """统一执行见闻的可见性、群友近况隔离、小道消息边界与跨端传播守卫。

    执行顺序：
    1. 基础 visibility 白名单校验；
    2. 小道传闻（rumor）严禁进入 public 场合（直播间/公开动态），且默认不跨端播报；
    3. 身边人近况（peer）严禁进入 public 场合、严禁跨端传播；当存在 origin_scope 时，
       仅在原群/原会话内可见（strict_scope=False 时仅允许同源端后台缓存带回并在本地按群过滤）；
    4. cross_branch_allowed=False 时禁止非来源端读取。
    """
    if topic.visibility not in visibilities:
        return False

    vis_level = (target_visibility or "public").strip().lower()
    caller_branch = (branch_id or "").strip().lower()
    src_branch = (topic.source_branch or "").strip().lower()
    same_branch = (not caller_branch) or (not src_branch) or (caller_branch == src_branch)

    # 小道消息严禁在公开场合播报，防止把未证实爆料当官宣说出去
    if topic.epistemic == "rumor":
        if vis_level == "public":
            return False
        if not same_branch and not topic.cross_branch_allowed:
            return False

    # 身边人私事/近况严格隔离：绝不外传到公开场合或其他接入端，且按原群作用域隔离
    if topic.scope_type == "peer":
        if vis_level == "public":
            return False
        if not same_branch:
            return False
        if topic.origin_scope.strip():
            if context_scope.strip():
                if not _scopes_match(topic.origin_scope, context_scope):
                    return False
            elif strict_scope:
                return False

    # 显式禁跨端的见闻只对来源端可见
    if not topic.cross_branch_allowed and not same_branch:
        return False

    return True


def _row_to_topic(row: sqlite3.Row) -> TopicSeedRow:
    consumed = json.loads(row["consumed_branches_json"] or "[]")
    keys = set(row.keys())
    raw_tags = json.loads(row["tags_json"] or "[]") if "tags_json" in keys else []
    source_branch = str(row["source_branch"])
    raw_platform = str(row["source_platform"] or "") if "source_platform" in keys else ""
    return TopicSeedRow(
        id=int(row["id"]),
        title=str(row["title"]),
        summary=str(row["summary"]),
        reaction=str(row["reaction"]),
        source_branch=source_branch,
        source_event_id=int(row["source_event_id"]) if row["source_event_id"] is not None else None,
        visibility=str(row["visibility"]),
        consumed_branches=[str(x) for x in consumed],
        status=str(row["status"]),
        created_at_ms=int(row["created_at_ms"]),
        updated_at_ms=int(row["updated_at_ms"]),
        expires_at_ms=int(row["expires_at_ms"]),
        scope_type=str(row["scope_type"] or "world") if "scope_type" in keys else "world",
        epistemic=str(row["epistemic"] or "confirmed") if "epistemic" in keys else "confirmed",
        event_date=str(row["event_date"]) if ("event_date" in keys and row["event_date"]) else None,
        event_end_date=str(row["event_end_date"]) if ("event_end_date" in keys and row["event_end_date"]) else None,
        event_time_label=str(row["event_time_label"] or "") if "event_time_label" in keys else "",
        origin_scope=str(row["origin_scope"] or "") if "origin_scope" in keys else "",
        source_platform=infer_source_platform(source_branch, raw_platform),
        source_url=str(row["source_url"] or "") if "source_url" in keys else "",
        source_author=str(row["source_author"] or "") if "source_author" in keys else "",
        subject_person_id=(
            int(row["subject_person_id"])
            if ("subject_person_id" in keys and row["subject_person_id"] is not None)
            else None
        ),
        tags=[str(x) for x in raw_tags if str(x).strip()],
        cross_branch_allowed=bool(int(row["cross_branch_allowed"])) if "cross_branch_allowed" in keys else True,
    )


class TopicSeedRepo:
    """管理带多维视角、信源级别、事件日期与跨分支消费轨迹的见闻与话题库。"""

    def __init__(self, *, clock_ms: ClockMs = now_ms) -> None:
        self._clock_ms = clock_ms

    def create(
        self,
        conn: sqlite3.Connection,
        *,
        title: str,
        summary: str,
        reaction: str,
        source_branch: str,
        source_event_id: Optional[int],
        visibility: str = "public",
        consumed_branches: Optional[Sequence[str]] = None,
        expires_at_ms: int,
        scope_type: str = "world",
        epistemic: str = "confirmed",
        event_date: Optional[str] = None,
        event_end_date: Optional[str] = None,
        event_time_label: str = "",
        origin_scope: str = "",
        source_platform: str = "",
        source_url: str = "",
        source_author: str = "",
        subject_person_id: Optional[int] = None,
        tags: Optional[Sequence[str]] = None,
        cross_branch_allowed: Optional[bool] = None,
    ) -> TopicSeedRow:
        """创建一条新的见闻或待聊话题；关联相同源事件时幂等复用已有行。"""
        if source_event_id is not None:
            existing = conn.execute(
                "SELECT * FROM topic_seeds WHERE source_event_id = ? LIMIT 1",
                (int(source_event_id),),
            ).fetchone()
            if existing is not None:
                return _row_to_topic(existing)

        eff_scope = scope_type if scope_type in VALID_SCOPE_TYPES else "world"
        eff_epistemic = epistemic if epistemic in VALID_EPISTEMICS else "confirmed"
        eff_vis = visibility if visibility in ("public", "group", "private") else "public"
        # 身边人近况强制不得公开外泄且禁止跨端搬运
        if eff_scope == "peer":
            if eff_vis == "public":
                eff_vis = "group"
            eff_cross = False
        elif eff_epistemic == "rumor":
            # 小道传闻默认不跨端播报，即使显式传 True 也禁止在公开场合跨端扩散
            eff_cross = False if eff_vis == "public" else bool(cross_branch_allowed or False)
        else:
            eff_cross = True if cross_branch_allowed is None else bool(cross_branch_allowed)

        norm_start = _normalize_iso_date(event_date)
        norm_end = _normalize_iso_date(event_end_date)
        if norm_start and norm_end and norm_end < norm_start:
            norm_end = norm_start

        clean_url = (source_url or "").strip()
        if clean_url and not clean_url.lower().startswith(("http://", "https://")):
            clean_url = ""

        now = int(self._clock_ms())
        consumed = list(dict.fromkeys(str(b).strip() for b in (consumed_branches or []) if str(b).strip()))
        clean_tag_list = _clean_tags(tags)
        eff_platform = infer_source_platform(source_branch, source_platform)

        cursor = conn.execute(
            """
            INSERT INTO topic_seeds (
                title, summary, reaction, source_branch, source_event_id,
                visibility, consumed_branches_json, status,
                scope_type, epistemic, event_date, event_end_date, event_time_label,
                origin_scope, source_platform, source_url, source_author,
                subject_person_id, tags_json, cross_branch_allowed,
                created_at_ms, updated_at_ms, expires_at_ms
            ) VALUES (?, ?, ?, ?, ?, ?, ?, 'active', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                title.strip(),
                summary.strip(),
                reaction.strip(),
                source_branch.strip(),
                source_event_id,
                eff_vis,
                json.dumps(consumed, ensure_ascii=False),
                eff_scope,
                eff_epistemic,
                norm_start,
                norm_end,
                (event_time_label or "").strip()[:64],
                (origin_scope or "").strip()[:256],
                eff_platform,
                clean_url[:1024],
                (source_author or "").strip()[:120],
                int(subject_person_id) if subject_person_id is not None else None,
                json.dumps(clean_tag_list, ensure_ascii=False),
                1 if eff_cross else 0,
                now,
                now,
                int(expires_at_ms),
            ),
        )
        assert cursor.lastrowid is not None
        row = self.get_by_id(conn, int(cursor.lastrowid))
        assert row is not None
        return row

    def get_by_id(self, conn: sqlite3.Connection, topic_id: int) -> Optional[TopicSeedRow]:
        """按主键查询见闻与待聊话题。"""
        row = conn.execute("SELECT * FROM topic_seeds WHERE id = ?", (int(topic_id),)).fetchone()
        return _row_to_topic(row) if row is not None else None

    def list_available_for_branch(
        self,
        conn: sqlite3.Connection,
        *,
        branch_id: str,
        visibilities: Sequence[str],
        now_override_ms: Optional[int] = None,
        limit: int = 12,
        target_visibility: str = "public",
        context_scope: str = "",
        strict_scope: bool = True,
        current_day: Optional[str] = None,
        upcoming_window_days: int = 14,
        include_consumed_other: bool = True,
    ) -> List[TopicSeedRow]:
        """查询当前可供某分支聊起的候选见闻池（兼顾刚刷到的新鲜见闻与临近事件日期的外界节点）。"""
        del include_consumed_other
        vis_list = list(visibilities)
        if not vis_list:
            return []
        current_ms = int(self._clock_ms()) if now_override_ms is None else int(now_override_ms)
        placeholders = ",".join("?" for _ in vis_list)

        # 未过期的新鲜见闻 + 虽过普通 TTL 但事件日期临近（前 1 天～未来 N 天）的外界/群友节点都会自动浮出
        time_clause = "expires_at_ms > ?"
        params: List[Any] = [current_ms]
        if current_day:
            try:
                cur_d = date.fromisoformat(current_day)
                near_start = (cur_d - timedelta(days=1)).isoformat()
                near_end = (cur_d + timedelta(days=max(1, upcoming_window_days))).isoformat()
                time_clause = "(expires_at_ms > ? OR (event_date IS NOT NULL AND event_date >= ? AND event_date <= ?))"
                params.extend([near_start, near_end])
            except ValueError:
                pass

        rows = conn.execute(
            f"""
            SELECT * FROM topic_seeds
            WHERE status = 'active'
              AND {time_clause}
              AND visibility IN ({placeholders})
            ORDER BY updated_at_ms DESC, id DESC
            LIMIT ?
            """,
            (*params, *vis_list, max(20, int(limit) * 6)),
        ).fetchall()

        matched: List[TopicSeedRow] = []
        clean_branch = (branch_id or "").strip()
        for row in rows:
            topic = _row_to_topic(row)
            if clean_branch and clean_branch in topic.consumed_branches:
                continue
            if not is_sighting_allowed_for_context(
                topic,
                visibilities=vis_list,
                target_visibility=target_visibility,
                branch_id=clean_branch,
                context_scope=context_scope,
                strict_scope=strict_scope,
            ):
                continue
            matched.append(topic)
            if len(matched) >= limit:
                break
        return matched

    def list_by_event_date_range(
        self,
        conn: sqlite3.Connection,
        *,
        start_date: str,
        end_date: str,
        visibilities: Optional[Sequence[str]] = None,
        target_visibility: str = "private",
        branch_id: str = "",
        context_scope: str = "",
        strict_scope: bool = True,
        include_archived: bool = False,
        limit: int = 60,
    ) -> List[TopicSeedRow]:
        """按独立事件日期区间查询外界节点与身边人日期事项（支撑外界日历视图与双通路时间表直查）。"""
        s_day = _normalize_iso_date(start_date)
        e_day = _normalize_iso_date(end_date)
        if not s_day or not e_day:
            return []
        clauses = [
            "event_date IS NOT NULL",
            "event_date <= ?",
            "COALESCE(event_end_date, event_date) >= ?",
        ]
        params: List[Any] = [e_day, s_day]
        if not include_archived:
            clauses.append("status != 'archived'")
        if visibilities is not None:
            vis_list = list(visibilities)
            if not vis_list:
                return []
            placeholders = ",".join("?" for _ in vis_list)
            clauses.append(f"visibility IN ({placeholders})")
            params.extend(vis_list)
        else:
            vis_list = ["public", "group", "private"]

        rows = conn.execute(
            f"""
            SELECT * FROM topic_seeds
            WHERE {' AND '.join(clauses)}
            ORDER BY event_date ASC, updated_at_ms DESC, id DESC
            LIMIT ?
            """,
            (*params, max(10, int(limit) * 3)),
        ).fetchall()

        results: List[TopicSeedRow] = []
        for row in rows:
            topic = _row_to_topic(row)
            if visibilities is not None and not is_sighting_allowed_for_context(
                topic,
                visibilities=vis_list,
                target_visibility=target_visibility,
                branch_id=branch_id,
                context_scope=context_scope,
                strict_scope=strict_scope,
            ):
                continue
            results.append(topic)
            if len(results) >= limit:
                break
        return results

    def search(
        self,
        conn: sqlite3.Connection,
        *,
        query: str,
        visibilities: Sequence[str],
        target_visibility: str = "public",
        branch_id: str = "",
        context_scope: str = "",
        since_ms: int = 0,
        until_ms: Optional[int] = None,
        date_start: Optional[str] = None,
        date_end: Optional[str] = None,
        limit: int = 20,
    ) -> List[TopicSeedRow]:
        """按全文/三元组/关键词检索见闻库（过普通曝光 TTL 后依然可被历史翻查，严格执行隐私隔离）。"""
        vis_list = list(visibilities)
        if not vis_list or not (query or "").strip():
            return []
        placeholders = ",".join("?" for _ in vis_list)

        # 同时支持按得知时间（created_at_ms）或事件发生日期（event_date）命中时间窗
        time_clauses: List[str] = []
        time_params: List[Any] = []
        if since_ms > 0 or until_ms is not None or (date_start and date_end):
            created_parts: List[str] = []
            created_vals: List[Any] = []
            if since_ms > 0:
                created_parts.append("t.created_at_ms >= ?")
                created_vals.append(int(since_ms))
            if until_ms is not None:
                created_parts.append("t.created_at_ms < ?")
                created_vals.append(int(until_ms))
            or_branches: List[str] = []
            if created_parts:
                or_branches.append(f"({' AND '.join(created_parts)})")
                time_params.extend(created_vals)
            if date_start and date_end:
                or_branches.append("(t.event_date IS NOT NULL AND t.event_date <= ? AND COALESCE(t.event_end_date, t.event_date) >= ?)")
                time_params.extend([date_end, date_start])
            if or_branches:
                time_clauses.append(f"({' OR '.join(or_branches)})")

        extra_where = (" AND " + " AND ".join(time_clauses)) if time_clauses else ""
        fetch_cap = max(20, int(limit) * 4)
        candidate_rows: List[sqlite3.Row] = []
        seen_ids: set[int] = set()

        def _collect(sql: str, params: Sequence[Any]) -> None:
            try:
                rows = conn.execute(sql, params).fetchall()
            except sqlite3.OperationalError:
                return
            for r in rows:
                rid = int(r["id"])
                if rid not in seen_ids:
                    seen_ids.add(rid)
                    candidate_rows.append(r)

        tri_q = build_trigram_match(query)
        if tri_q:
            _collect(
                f"""
                SELECT t.* FROM topic_seeds_trigram f
                JOIN topic_seeds t ON t.id = f.rowid
                WHERE topic_seeds_trigram MATCH ?
                  AND t.status != 'archived'
                  AND t.visibility IN ({placeholders})
                  {extra_where}
                ORDER BY bm25(topic_seeds_trigram) ASC, t.updated_at_ms DESC
                LIMIT ?
                """,
                (tri_q, *vis_list, *time_params, fetch_cap),
            )

        fts_q = build_fts_match(query)
        if fts_q and len(candidate_rows) < fetch_cap:
            _collect(
                f"""
                SELECT t.* FROM topic_seeds_fts f
                JOIN topic_seeds t ON t.id = f.rowid
                WHERE topic_seeds_fts MATCH ?
                  AND t.status != 'archived'
                  AND t.visibility IN ({placeholders})
                  {extra_where}
                ORDER BY bm25(topic_seeds_fts) ASC, t.updated_at_ms DESC
                LIMIT ?
                """,
                (fts_q, *vis_list, *time_params, fetch_cap),
            )

        if len(candidate_rows) < limit:
            terms = extract_query_terms(query)[:6]
            if terms:
                like_clauses = " OR ".join(
                    "(t.title LIKE ? OR t.summary LIKE ? OR t.reaction LIKE ? OR t.tags_json LIKE ? OR t.source_author LIKE ?)"
                    for _ in terms
                )
                like_params: List[Any] = []
                for tok in terms:
                    pat = f"%{tok}%"
                    like_params.extend([pat, pat, pat, pat, pat])
                _collect(
                    f"""
                    SELECT t.* FROM topic_seeds t
                    WHERE ({like_clauses})
                      AND t.status != 'archived'
                      AND t.visibility IN ({placeholders})
                      {extra_where}
                    ORDER BY t.updated_at_ms DESC, t.id DESC
                    LIMIT ?
                    """,
                    (*like_params, *vis_list, *time_params, fetch_cap),
                )

        matched: List[TopicSeedRow] = []
        for row in candidate_rows:
            topic = _row_to_topic(row)
            if not is_sighting_allowed_for_context(
                topic,
                visibilities=vis_list,
                target_visibility=target_visibility,
                branch_id=branch_id,
                context_scope=context_scope,
                strict_scope=True,
            ):
                continue
            matched.append(topic)
            if len(matched) >= limit:
                break
        return matched

    def list_all(
        self,
        conn: sqlite3.Connection,
        *,
        status: Optional[str] = None,
        scope_type: Optional[str] = None,
        epistemic: Optional[str] = None,
        has_event_date: Optional[bool] = None,
        limit: int = 100,
    ) -> List[TopicSeedRow]:
        """供看板展示与管理列出见闻与待聊话题（支持按视角、信源与事件日期筛选）。"""
        clauses: List[str] = []
        params: List[Any] = []
        if status:
            clauses.append("status = ?")
            params.append(status)
        if scope_type and scope_type in VALID_SCOPE_TYPES:
            clauses.append("scope_type = ?")
            params.append(scope_type)
        if epistemic and epistemic in VALID_EPISTEMICS:
            clauses.append("epistemic = ?")
            params.append(epistemic)
        if has_event_date is True:
            clauses.append("event_date IS NOT NULL AND event_date != ''")
        elif has_event_date is False:
            clauses.append("(event_date IS NULL OR event_date = '')")
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = conn.execute(
            f"SELECT * FROM topic_seeds {where_sql} ORDER BY updated_at_ms DESC, id DESC LIMIT ?",
            (*params, max(1, int(limit))),
        ).fetchall()
        return [_row_to_topic(row) for row in rows]

    def mark_consumed(self, conn: sqlite3.Connection, *, topic_id: int, branch_id: str) -> Optional[TopicSeedRow]:
        """将某分支登记为已消费该待聊话题（幂等追加）。"""
        existing = self.get_by_id(conn, topic_id)
        if existing is None:
            return None
        clean_branch = branch_id.strip()
        if not clean_branch:
            return existing
        consumed = list(existing.consumed_branches)
        if clean_branch not in consumed:
            consumed.append(clean_branch)
        now = int(self._clock_ms())
        conn.execute(
            "UPDATE topic_seeds SET consumed_branches_json = ?, updated_at_ms = ? WHERE id = ?",
            (json.dumps(consumed, ensure_ascii=False), now, int(topic_id)),
        )
        return self.get_by_id(conn, topic_id)

    def update(
        self,
        conn: sqlite3.Connection,
        topic_id: int,
        *,
        title: Optional[str] = None,
        summary: Optional[str] = None,
        reaction: Optional[str] = None,
        status: Optional[str] = None,
        visibility: Optional[str] = None,
        scope_type: Optional[str] = None,
        epistemic: Optional[str] = None,
        event_date: Optional[str] = None,
        clear_event_date: bool = False,
        event_end_date: Optional[str] = None,
        clear_event_end_date: bool = False,
        event_time_label: Optional[str] = None,
        origin_scope: Optional[str] = None,
        source_platform: Optional[str] = None,
        source_url: Optional[str] = None,
        source_author: Optional[str] = None,
        tags: Optional[Sequence[str]] = None,
        cross_branch_allowed: Optional[bool] = None,
    ) -> Optional[TopicSeedRow]:
        """更新见闻文本、视角/信源/事件日期、标签或生命周期状态。"""
        existing = self.get_by_id(conn, topic_id)
        if existing is None:
            return None
        eff_scope = scope_type if (scope_type is not None and scope_type in VALID_SCOPE_TYPES) else existing.scope_type
        eff_epistemic = (
            epistemic if (epistemic is not None and epistemic in VALID_EPISTEMICS) else existing.epistemic
        )
        eff_vis = visibility if visibility in ("public", "group", "private") else existing.visibility
        eff_cross = existing.cross_branch_allowed if cross_branch_allowed is None else bool(cross_branch_allowed)
        if eff_scope == "peer":
            if eff_vis == "public":
                eff_vis = "group"
            eff_cross = False
        elif eff_epistemic == "rumor" and eff_vis == "public":
            eff_cross = False

        eff_start = None if clear_event_date else (_normalize_iso_date(event_date) if event_date is not None else existing.event_date)
        eff_end = (
            None
            if clear_event_end_date
            else (_normalize_iso_date(event_end_date) if event_end_date is not None else existing.event_end_date)
        )
        if eff_start and eff_end and eff_end < eff_start:
            eff_end = eff_start

        eff_url = existing.source_url
        if source_url is not None:
            cleaned_u = source_url.strip()
            eff_url = cleaned_u[:1024] if cleaned_u.lower().startswith(("http://", "https://")) else ""

        eff_tags = _clean_tags(tags) if tags is not None else existing.tags
        now = int(self._clock_ms())
        conn.execute(
            """
            UPDATE topic_seeds
            SET title = ?, summary = ?, reaction = ?, status = ?, visibility = ?,
                scope_type = ?, epistemic = ?, event_date = ?, event_end_date = ?,
                event_time_label = ?, origin_scope = ?, source_platform = ?,
                source_url = ?, source_author = ?, tags_json = ?,
                cross_branch_allowed = ?, updated_at_ms = ?
            WHERE id = ?
            """,
            (
                existing.title if title is None else title.strip(),
                existing.summary if summary is None else summary.strip(),
                existing.reaction if reaction is None else reaction.strip(),
                existing.status if status is None else status,
                eff_vis,
                eff_scope,
                eff_epistemic,
                eff_start,
                eff_end,
                existing.event_time_label if event_time_label is None else event_time_label.strip()[:64],
                existing.origin_scope if origin_scope is None else origin_scope.strip()[:256],
                existing.source_platform
                if source_platform is None
                else infer_source_platform(existing.source_branch, source_platform),
                eff_url,
                existing.source_author if source_author is None else source_author.strip()[:120],
                json.dumps(eff_tags, ensure_ascii=False),
                1 if eff_cross else 0,
                now,
                int(topic_id),
            ),
        )
        return self.get_by_id(conn, int(topic_id))

    def delete(self, conn: sqlite3.Connection, topic_id: int) -> bool:
        """删除指定见闻或待聊话题。"""
        cursor = conn.execute("DELETE FROM topic_seeds WHERE id = ?", (int(topic_id),))
        return int(cursor.rowcount) > 0
