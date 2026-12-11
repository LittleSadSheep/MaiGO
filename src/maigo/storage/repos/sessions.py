"""场次签出句柄、分支在线状态与游戏存档状态仓储。"""

from __future__ import annotations

import json
import sqlite3
from typing import Any, Dict, List, Optional, Sequence

from maigo.core.models import BranchPresenceRow, CheckoutSessionRow, SaveStateRow
from maigo.runtime import ClockMs, now_ms


def _row_to_checkout(row: sqlite3.Row) -> CheckoutSessionRow:
    raw_status = row["live_status_json"] if "live_status_json" in row.keys() else "{}"
    parsed = json.loads(raw_status or "{}")
    live_status: Dict[str, Any] = parsed if isinstance(parsed, dict) else {}
    return CheckoutSessionRow(
        checkout_id=str(row["checkout_id"]),
        branch_id=str(row["branch_id"]),
        external_session_id=str(row["external_session_id"]),
        kind=str(row["kind"]),
        title=str(row["title"]),
        platform=str(row["platform"]),
        room_id=str(row["room_id"]),
        segment_title=str(row["segment_title"]),
        save_id=str(row["save_id"]) if row["save_id"] is not None else None,
        visibility=str(row["visibility"]),
        active=bool(row["active"]),
        started_at_ms=int(row["started_at_ms"]),
        last_heartbeat_ms=int(row["last_heartbeat_ms"]),
        ended_at_ms=int(row["ended_at_ms"]) if row["ended_at_ms"] is not None else None,
        live_status=live_status,
        phase=str(row["phase"]) if "phase" in row.keys() else "live",
        countdown_ends_at_ms=(
            int(row["countdown_ends_at_ms"])
            if "countdown_ends_at_ms" in row.keys() and row["countdown_ends_at_ms"] is not None
            else None
        ),
        stream_url=str(row["stream_url"]) if "stream_url" in row.keys() else "",
    )


def _row_to_presence(row: sqlite3.Row) -> BranchPresenceRow:
    raw = json.loads(row["detail_json"] or "{}")
    detail: Dict[str, Any] = raw if isinstance(raw, dict) else {}
    return BranchPresenceRow(
        branch_id=str(row["branch_id"]),
        mode=str(row["mode"]),
        status=str(row["status"]),
        detail=detail,
        last_seen_ms=int(row["last_seen_ms"]),
    )


def _row_to_save(row: sqlite3.Row) -> SaveStateRow:
    raw = json.loads(row["metadata_json"] or "{}")
    meta: Dict[str, Any] = raw if isinstance(raw, dict) else {}
    return SaveStateRow(
        save_id=str(row["save_id"]),
        last_branch_id=str(row["last_branch_id"]),
        summary=str(row["summary"]),
        updated_at_ms=int(row["updated_at_ms"]),
        metadata=meta,
    )


class SessionRepo:
    """管理签出场次、分支在线状态与按存档隔离的游戏世界摘要。"""

    def __init__(self, *, clock_ms: ClockMs = now_ms) -> None:
        self._clock_ms = clock_ms

    def create_checkout(
        self,
        conn: sqlite3.Connection,
        *,
        checkout_id: str,
        branch_id: str,
        external_session_id: str,
        kind: str,
        title: str,
        platform: str,
        room_id: str,
        segment_title: str,
        save_id: Optional[str],
        visibility: str,
        phase: str = "live",
        countdown_ends_at_ms: Optional[int] = None,
        stream_url: str = "",
    ) -> CheckoutSessionRow:
        """创建场次签出记录，并同步把同一分支之前的孤儿活跃签出标为结束。"""
        now = int(self._clock_ms())
        conn.execute(
            """
            UPDATE checkout_sessions
            SET active = 0, ended_at_ms = COALESCE(ended_at_ms, ?)
            WHERE branch_id = ? AND active = 1
            """,
            (now, branch_id),
        )
        conn.execute(
            """
            INSERT INTO checkout_sessions (
                checkout_id, branch_id, external_session_id, kind, title, platform,
                room_id, segment_title, save_id, visibility, active,
                started_at_ms, last_heartbeat_ms, ended_at_ms,
                phase, countdown_ends_at_ms, stream_url
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?, NULL, ?, ?, ?)
            """,
            (
                checkout_id,
                branch_id,
                external_session_id,
                kind,
                title,
                platform,
                room_id,
                segment_title,
                save_id,
                visibility,
                now,
                now,
                phase,
                countdown_ends_at_ms,
                stream_url,
            ),
        )
        created = self.get_checkout(conn, checkout_id)
        assert created is not None
        return created

    def get_checkout(self, conn: sqlite3.Connection, checkout_id: str) -> Optional[CheckoutSessionRow]:
        """按签出句柄查询场次记录。"""
        row = conn.execute(
            "SELECT * FROM checkout_sessions WHERE checkout_id = ?",
            (checkout_id,),
        ).fetchone()
        return _row_to_checkout(row) if row is not None else None

    def update_heartbeat(
        self,
        conn: sqlite3.Connection,
        *,
        checkout_id: str,
        segment_title: Optional[str] = None,
        save_id: Optional[str] = None,
        title: Optional[str] = None,
        live_status: Optional[Dict[str, Any]] = None,
        phase: Optional[str] = None,
        countdown_ends_at_ms: Optional[int] = None,
        stream_url: Optional[str] = None,
        external_session_id: Optional[str] = None,
        started_at_ms: Optional[int] = None,
    ) -> Optional[CheckoutSessionRow]:
        """刷新进行中场次的心跳时间、当前环节、实时动态快照与直播阶段。

        直播阶段语义：``phase`` 为 None 表示本次心跳不改阶段；阶段切到 ``live``
        （候场倒计时结束、临时维护结束）时自动清空候场倒计时。``countdown_ends_at_ms``
        传 0 表示主动清空倒计时，传正数表示改写预计开播时刻。``external_session_id``
        与 ``started_at_ms`` 供候场转正式开播时回写真实场次编号与正式开播时刻。
        """
        existing = self.get_checkout(conn, checkout_id)
        if existing is None:
            return None
        now = int(self._clock_ms())
        merged_status = existing.live_status if live_status is None else live_status

        final_phase = existing.phase if phase is None else phase
        final_countdown = existing.countdown_ends_at_ms
        if countdown_ends_at_ms is not None:
            final_countdown = None if countdown_ends_at_ms <= 0 else int(countdown_ends_at_ms)
        if phase is not None and phase == "live":
            # 正式开播或维护结束：倒计时不再是有效信息，清掉避免其他端误判仍在候场
            final_countdown = None
        final_stream_url = existing.stream_url if stream_url is None else stream_url
        final_external = existing.external_session_id if external_session_id is None else external_session_id
        final_started_at = existing.started_at_ms if started_at_ms is None else int(started_at_ms)

        conn.execute(
            """
            UPDATE checkout_sessions
            SET segment_title = ?, save_id = ?, title = ?, last_heartbeat_ms = ?, live_status_json = ?,
                phase = ?, countdown_ends_at_ms = ?, stream_url = ?, external_session_id = ?, started_at_ms = ?
            WHERE checkout_id = ?
            """,
            (
                existing.segment_title if segment_title is None else segment_title,
                existing.save_id if save_id is None else save_id,
                existing.title if title is None else title,
                now,
                json.dumps(merged_status or {}, ensure_ascii=False),
                final_phase,
                final_countdown,
                final_stream_url,
                final_external,
                final_started_at,
                checkout_id,
            ),
        )
        return self.get_checkout(conn, checkout_id)

    def append_live_highlight(
        self,
        conn: sqlite3.Connection,
        *,
        checkout_id: str,
        highlight: str,
        max_highlights: int = 6,
    ) -> Optional[CheckoutSessionRow]:
        """向活跃场次的实时近况追加一条高信号进展（保留最近若干条，不膨胀）。"""
        existing = self.get_checkout(conn, checkout_id)
        clean = highlight.strip()
        if existing is None or not clean:
            return existing
        status = dict(existing.live_status)
        raw_list = status.get("recent_highlights")
        items: List[str] = [str(x).strip() for x in raw_list if str(x).strip()] if isinstance(raw_list, list) else []
        if clean not in items:
            items.append(clean)
        status["recent_highlights"] = items[-max(1, int(max_highlights)) :]
        status["updated_at_ms"] = int(self._clock_ms())
        conn.execute(
            "UPDATE checkout_sessions SET live_status_json = ? WHERE checkout_id = ?",
            (json.dumps(status, ensure_ascii=False), checkout_id),
        )
        return self.get_checkout(conn, checkout_id)

    def finish_checkout(self, conn: sqlite3.Connection, *, checkout_id: str) -> Optional[CheckoutSessionRow]:
        """签入完成后关闭签出场次。"""
        now = int(self._clock_ms())
        conn.execute(
            """
            UPDATE checkout_sessions
            SET active = 0, ended_at_ms = COALESCE(ended_at_ms, ?), last_heartbeat_ms = ?
            WHERE checkout_id = ?
            """,
            (now, now, checkout_id),
        )
        return self.get_checkout(conn, checkout_id)

    def list_active_checkouts(self, conn: sqlite3.Connection) -> List[CheckoutSessionRow]:
        """列出全部进行中的正式签出场次（过滤彩排场）。"""
        rows = conn.execute(
            """
            SELECT * FROM checkout_sessions
            WHERE active = 1 AND kind = 'live'
            ORDER BY started_at_ms DESC
            """
        ).fetchall()
        return [_row_to_checkout(row) for row in rows]

    def list_active_game_sessions(
        self,
        conn: sqlite3.Connection,
        *,
        stale_before_ms: int,
    ) -> List[CheckoutSessionRow]:
        """列出进行中且心跳新鲜的非直播游戏游玩场次（与正式直播场次隔离，不触发开播喊人）。"""
        rows = conn.execute(
            """
            SELECT * FROM checkout_sessions
            WHERE active = 1
              AND kind = 'rehearsal'
              AND (lower(platform) = 'minecraft' OR lower(branch_id) IN ('maicraft', 'mc_runner'))
              AND last_heartbeat_ms >= ?
            ORDER BY started_at_ms DESC
            """,
            (int(stale_before_ms),),
        ).fetchall()
        return [_row_to_checkout(row) for row in rows]

    def list_recent_checkouts(
        self,
        conn: sqlite3.Connection,
        *,
        limit: int = 10,
        kinds: Sequence[str] = ("live",),
    ) -> List[CheckoutSessionRow]:
        """列出最近的签出场次（含已结束的）。

        ``kinds`` 限定场次种类，缺省只取正式直播：面向模型的“刚下播”提示只能把直播说成直播，
        所以不传时行为不变；看板要连游戏场次一起列时传 ``("live", "rehearsal")``。
        """
        wanted = tuple(sorted({str(kind).strip() for kind in kinds if str(kind).strip()}))
        if not wanted:
            return []
        # 占位符的个数由调用方给定的种类数决定，种类值本身走参数绑定
        placeholders = ",".join("?" for _ in wanted)
        rows = conn.execute(
            f"""
            SELECT * FROM checkout_sessions
            WHERE kind IN ({placeholders})
            ORDER BY started_at_ms DESC
            LIMIT ?
            """,
            (*wanted, max(1, int(limit))),
        ).fetchall()
        return [_row_to_checkout(row) for row in rows]

    def touch_branch(
        self,
        conn: sqlite3.Connection,
        *,
        branch_id: str,
        mode: str = "streaming",
        status: str = "online",
        detail: Optional[Dict[str, Any]] = None,
    ) -> BranchPresenceRow:
        """更新分支在线心跳与状态。"""
        now = int(self._clock_ms())
        conn.execute(
            """
            INSERT INTO branch_presence (branch_id, mode, status, detail_json, last_seen_ms)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(branch_id) DO UPDATE SET
                mode = excluded.mode,
                status = excluded.status,
                detail_json = excluded.detail_json,
                last_seen_ms = excluded.last_seen_ms
            """,
            (
                branch_id.strip(),
                mode,
                status,
                json.dumps(detail or {}, ensure_ascii=False),
                now,
            ),
        )
        row = conn.execute("SELECT * FROM branch_presence WHERE branch_id = ?", (branch_id.strip(),)).fetchone()
        assert row is not None
        return _row_to_presence(row)

    def list_branches(self, conn: sqlite3.Connection) -> List[BranchPresenceRow]:
        """列出全部分支当前在线状态。"""
        rows = conn.execute("SELECT * FROM branch_presence ORDER BY last_seen_ms DESC").fetchall()
        return [_row_to_presence(row) for row in rows]

    def upsert_save_state(
        self,
        conn: sqlite3.Connection,
        *,
        save_id: str,
        branch_id: str,
        summary: str,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> SaveStateRow:
        """更新指定游戏存档的最新世界摘要。"""
        now = int(self._clock_ms())
        conn.execute(
            """
            INSERT INTO save_states (save_id, last_branch_id, summary, updated_at_ms, metadata_json)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(save_id) DO UPDATE SET
                last_branch_id = excluded.last_branch_id,
                summary = excluded.summary,
                updated_at_ms = excluded.updated_at_ms,
                metadata_json = excluded.metadata_json
            """,
            (
                save_id.strip(),
                branch_id.strip(),
                summary.strip(),
                now,
                json.dumps(metadata or {}, ensure_ascii=False),
            ),
        )
        row = self.get_save_state(conn, save_id)
        assert row is not None
        return row

    def get_save_state(self, conn: sqlite3.Connection, save_id: str) -> Optional[SaveStateRow]:
        """按存档 ID 读取跨宿主世界近况。"""
        row = conn.execute("SELECT * FROM save_states WHERE save_id = ?", (save_id.strip(),)).fetchone()
        return _row_to_save(row) if row is not None else None
