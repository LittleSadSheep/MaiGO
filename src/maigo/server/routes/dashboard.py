"""可视化看板与运维管理 HTTP 路由（``/api/v1/dashboard/*``）。"""

from __future__ import annotations

import asyncio
import sqlite3
import uuid
from dataclasses import asdict
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Response

from datetime import timedelta
from maigo.core.context import parse_active_actors
from maigo.core.digest_rules import SLOT_LABELS, compute_day_and_slot, compute_day_window_ms
from maigo.core.interactions import (
    ANCHOR_STATUS_LABELS,
    KIND_OPERATOR,
    note_interaction,
)
from maigo.core.models import BoardMessageRow
from maigo.core.privacy import branch_label, known_branch_labels, normalize_visibility
from maigo.core.schedule import (
    expand_schedule_range,
    format_time_label,
    parse_iso_date,
)
from maigo.runtime import get_logger
from maigo.server.auth import CtxDep, require_auth
from maigo.server.schemas import (
    AnchorCreateIn,
    AnchorPatchIn,
    BindTokenIssueIn,
    BindTokenRedeemIn,
    BoardTargetOut,
    BoardListOut,
    BoardMaterialOut,
    BoardMessageDetailOut,
    EventIn,
    ForgetIdentityIn,
    IdentityBindIn,
    IdentityUnbindIn,
    InterestCreateIn,
    InterestPatchIn,
    LifeArcCreateIn,
    LifeArcPatchIn,
    PersonCreateIn,
    QuickNoteIn,
    ScheduleExceptionPutIn,
    ScheduleItemCreateIn,
    ScheduleItemPatchIn,
    TopicCreateIn,
    TopicPatchIn,
    to_new_event,
)
from maigo.storage import NewExperienceEvent

router = APIRouter(prefix="/api/v1/dashboard", dependencies=[Depends(require_auth)])

logger = get_logger("server.routes.dashboard")

# 往来查询：since_ms 缺省时的默认窗口长度（一小时）
_INTERACTION_WINDOW_MS = 3_600_000


def _resolve_interaction_window(
    ctx: CtxDep,
    since_ms: Optional[int],
    until_ms: Optional[int],
    last_ms: Optional[int] = None,
) -> tuple[int, int]:
    """解析往来查询的实际时间窗口。

    until_ms 缺省用服务端当前时间；since_ms 缺省取 until_ms 往前一小时；
    last_ms 是“最近多长一段时间”的长度，优先级最低：显式给了 since_ms/until_ms 就按它们算。
    """
    now = int(ctx.clock_ms())
    end = int(until_ms) if until_ms is not None else now
    if since_ms is not None:
        start = int(since_ms)
    elif last_ms is not None:
        start = end - int(last_ms)
    else:
        start = end - _INTERACTION_WINDOW_MS
    return start, end

_QUICK_NOTE_KIND_MAP = {
    "browsed": "browsed",
    "note": "browsed",
    "speech": "speech",
    "game_moment": "milestone",
}

# 快捷录入种类的中文叫法（供往来要点使用）
_QUICK_NOTE_KIND_LABELS = {
    "browsed": "见闻",
    "note": "笔记",
    "speech": "发言",
    "game_moment": "游戏片段",
}


@router.get("/timeline")
async def get_timeline(
    ctx: CtxDep,
    day_key: Optional[str] = Query(default=None),
    limit_events: int = Query(default=60, ge=1, le=300),
    events_for_day: bool = Query(default=False),
) -> Dict[str, Any]:
    """获取指定作息日的日内时间线各时段纪要、近期持续主线、在线场次与底层原始事件流。"""
    now = int(ctx.clock_ms())
    current_day, current_slot = compute_day_and_slot(
        now,
        day_rollover_hour=ctx.config.day_rollover_hour,
        timezone_offset_hours=ctx.config.timezone_offset_hours,
    )
    target_day = (day_key or "").strip() or current_day

    # 作息日时间窗口与 compute_day_and_slot 共用同一套口径，避免两处日期逻辑漂移
    try:
        window_start_ms, window_end_ms = compute_day_window_ms(
            target_day,
            day_rollover_hour=ctx.config.day_rollover_hour,
            timezone_offset_hours=ctx.config.timezone_offset_hours,
        )
    except ValueError as exc:
        # 用户传入的 day_key 不是 YYYY-MM-DD 格式时直接拒绝，并记录带上下文的日志
        logger.warning(f"看板时间线收到非法 day_key 参数: day_key={target_day!r} 错误={exc}")
        raise HTTPException(status_code=400, detail=f"day_key 需为 YYYY-MM-DD 格式: {target_day}") from exc

    def _op(conn: sqlite3.Connection) -> Dict[str, Any]:
        slots = ctx.chronicle_repo.list_by_day(conn, day_key=target_day)
        arcs = ctx.arcs_repo.list_arcs(conn, statuses=("active", "paused"), limit=20)
        if events_for_day:
            # 按目标作息日窗口取最新事件（从新到旧），供前端铺开某一天完整时间线
            events = ctx.events_repo.list_range_recent(
                conn,
                start_ms=window_start_ms,
                end_ms=window_end_ms,
                limit=limit_events,
            )
            events_total: Optional[int] = ctx.events_repo.count_range(
                conn,
                start_ms=window_start_ms,
                end_ms=window_end_ms,
            )
        else:
            # 保持既有行为：返回全局最近 limit_events 条，条数统计不适用故置空
            events = ctx.events_repo.list_recent(conn, limit=limit_events)
            events_total = None
        active = ctx.sessions_repo.list_active_checkouts(conn)
        branches = ctx.sessions_repo.list_branches(conn)
        days = ctx.chronicle_repo.list_recent_days(conn, limit_days=14)
        schedule_items = ctx.schedule_repo.list_items(conn, limit=300)
        schedule_excs = (
            ctx.schedule_repo.list_exceptions(conn, item_ids=[item.id for item in schedule_items])
            if schedule_items
            else []
        )
        day_schedule = expand_schedule_range(
            schedule_items,
            schedule_excs,
            start_date=target_day,
            end_date=target_day,
            include_cancelled=True,
            include_done=True,
        )
        day_sightings = ctx.topics_repo.list_by_event_date_range(
            conn,
            start_date=target_day,
            end_date=target_day,
            visibilities=None,
            include_archived=False,
            limit=30,
        )
        return {
            "day_key": target_day,
            "current_day": current_day,
            "current_slot": current_slot,
            "day_window": {"start_ms": window_start_ms, "end_ms": window_end_ms},
            "events_total": events_total,
            "available_days": days if target_day in days else [target_day, *days],
            "slots": [
                {
                    **asdict(slot),
                    "slot_label": SLOT_LABELS.get(slot.slot_key, slot.slot_key),
                }
                for slot in slots
            ],
            "arcs": [asdict(a) for a in arcs],
            "events": [asdict(ev) for ev in events],
            "active_sessions": [asdict(s) for s in active],
            "branches": [
                {
                    **asdict(b),
                    # 附带各接入端中文名，前端无需复制后端隐私模块里的映射表
                    "label": branch_label(b.branch_id),
                }
                for b in branches
            ],
            "schedule_occurrences": [
                {
                    **asdict(occ),
                    "time_label": format_time_label(occ.time_mode, occ.slot_key, occ.start_time, occ.end_time),
                }
                for occ in day_schedule
            ],
            "day_sightings": [asdict(s) for s in day_sightings],
        }

    return await ctx.db.run(_op)


@router.get("/status")
async def get_system_status(ctx: CtxDep) -> Dict[str, Any]:
    """获取数据库完整度、各子系统运行模式（LLM/规则、混合/稀疏）及近期热备份状态。"""
    return await ctx.maintenance.doctor_report(
        synthesizer_mode=ctx.synthesizer.mode,
        retrieval_mode=ctx.retrieval.mode,
    )


@router.post("/backup")
async def trigger_backup(ctx: CtxDep) -> Dict[str, Any]:
    """在看板立即执行一次 SQLite 在线热备份并清理超期旧备份。"""
    path = await ctx.maintenance.create_backup()
    size_bytes, backups = await asyncio.to_thread(lambda: (path.stat().st_size, ctx.maintenance.list_backups()))
    return {
        "ok": True,
        "filename": path.name,
        "size_bytes": size_bytes,
        "backups": backups,
    }


@router.get("/diary/export")
async def export_diary(
    ctx: CtxDep,
    day_key: Optional[str] = Query(default=None),
    days: int = Query(default=1, ge=1, le=30),
    target_visibility: str = Query(default="public"),
) -> Dict[str, Any]:
    """导出连续若干个作息日的脱敏 Markdown 记录。"""
    current_day, _ = compute_day_and_slot(
        int(ctx.clock_ms()),
        day_rollover_hour=ctx.config.day_rollover_hour,
        timezone_offset_hours=ctx.config.timezone_offset_hours,
    )
    effective_day = (day_key or "").strip() or current_day
    vis = normalize_visibility(target_visibility, default="public")
    markdown = await ctx.maintenance.export_diary_markdown(
        day_key=effective_day,
        days=days,
        target_visibility=vis,
    )
    return {
        "ok": True,
        "day_key": effective_day,
        "days": days,
        "target_visibility": vis,
        "markdown": markdown,
    }


@router.post("/quick-note")
async def submit_quick_note(payload: QuickNoteIn, ctx: CtxDep) -> Dict[str, Any]:
    """快捷录入一条见闻、灵感或游戏片段，按需立即跑一轮日内整理。"""
    # 往来要点：“快捷录入：{种类}”；这条记录算在哪个端、要求立即整理时分别接上。
    # 种类前加冒号，否则“快捷录入笔记”连在一起，分不清是录入了笔记还是录了一个叫“笔记”的东西
    attributed_branch = payload.branch_id.strip() or "operator"
    quick_summary = f"快捷录入：{_QUICK_NOTE_KIND_LABELS.get(payload.kind, payload.kind)}"
    if attributed_branch != "operator":
        quick_summary += f"，算在{branch_label(attributed_branch)}"
    if payload.synthesize_now:
        quick_summary += "，并整理了一轮"
    note_interaction(kind=KIND_OPERATOR, summary=quick_summary)
    now = int(ctx.clock_ms())
    clean_content = payload.content.strip()
    stored_kind = _QUICK_NOTE_KIND_MAP[payload.kind]
    metadata: Dict[str, Any] = {"manual_quick_note": True, "note_kind": payload.kind}
    if payload.kind == "game_moment":
        metadata["highlight"] = True

    event_in = EventIn(
        idempotency_key=f"quick-note-{now}-{uuid.uuid4().hex[:12]}",
        branch_id=payload.branch_id.strip() or "operator",
        occurred_at_ms=now,
        kind=stored_kind,
        actor_role="self",
        visibility=payload.visibility,
        summary=clean_content,
        verbatim=clean_content if payload.kind == "speech" else "",
        reaction=payload.reaction.strip(),
        save_id=payload.save_id,
        metadata=metadata,
    )
    ingest_res = await ctx.event_ingest.ingest_events([to_new_event(event_in)])
    synthesis_dict: Optional[Dict[str, Any]] = None
    if payload.synthesize_now:
        report = await ctx.bg_synthesizer.trigger_now(force_seal=False, trigger="看板上手动触发")
        synthesis_dict = asdict(report)
    ctx.broker.publish("brief_updated", {"ts_ms": now})
    return {
        "ok": True,
        "event_id": ingest_res.inserted_ids[0] if ingest_res.inserted_ids else None,
        "synthesis": synthesis_dict,
    }


# ---- 近期持续主线 ----


@router.get("/arcs")
async def list_arcs(
    ctx: CtxDep,
    status: Optional[str] = Query(default=None),
) -> Dict[str, Any]:
    """列出跨日持续的近期主线（按最近推进时间倒序）。"""
    statuses = [status] if status else None
    rows = await ctx.db.run(lambda c: ctx.arcs_repo.list_arcs(c, statuses=statuses, limit=100))
    return {"items": [asdict(item) for item in rows]}


@router.post("/arcs")
async def create_arc(payload: LifeArcCreateIn, ctx: CtxDep) -> Dict[str, Any]:
    """新建或延续一条近期主线。"""
    created = await ctx.db.run(
        lambda c: ctx.arcs_repo.upsert_or_create(
            c,
            title=payload.title,
            summary=payload.summary,
            public_summary=payload.public_summary,
            visibility=payload.visibility,
            save_id=payload.save_id,
            mood_hint=payload.mood_hint,
        )
    )
    ctx.broker.publish("brief_updated", {"ts_ms": int(ctx.clock_ms())})
    return {"item": asdict(created)}


@router.patch("/arcs/{arc_id}")
async def patch_arc(
    arc_id: int,
    payload: LifeArcPatchIn,
    ctx: CtxDep,
) -> Dict[str, Any]:
    """更新近期主线的内容或生命周期状态（active/paused/completed/archived）。"""
    updated = await ctx.db.run(
        lambda c: ctx.arcs_repo.update(
            c,
            arc_id,
            title=payload.title,
            summary=payload.summary,
            public_summary=payload.public_summary,
            status=payload.status,
            mood_hint=payload.mood_hint,
        )
    )
    if updated is None:
        raise HTTPException(status_code=404, detail=f"主线不存在: {arc_id}")
    ctx.broker.publish("brief_updated", {"ts_ms": int(ctx.clock_ms())})
    return {"item": asdict(updated)}


@router.delete("/arcs/{arc_id}")
async def delete_arc(arc_id: int, ctx: CtxDep) -> Dict[str, Any]:
    """删除指定近期主线。"""
    ok = await ctx.db.run(lambda c: ctx.arcs_repo.delete(c, arc_id))
    if not ok:
        raise HTTPException(status_code=404, detail=f"主线不存在: {arc_id}")
    ctx.broker.publish("brief_updated", {"ts_ms": int(ctx.clock_ms())})
    return {"ok": True}


@router.post("/synthesize")
async def trigger_synthesize(
    ctx: CtxDep,
    force_seal: bool = Query(default=False),
) -> Dict[str, Any]:
    """在看板上手动立即触发一轮日内整理。"""
    # 往来要点：要求封存已过时段时接在动作名后面
    note_interaction(
        kind=KIND_OPERATOR,
        summary="手动整理，并封存已过的时段" if force_seal else "手动整理",
    )
    report = await ctx.bg_synthesizer.trigger_now(force_seal=force_seal, trigger="看板上手动触发")
    return {"ok": True, "report": asdict(report)}


# ---- 观点与约定条目 ----


@router.get("/anchors")
async def list_anchors(
    ctx: CtxDep,
    anchor_type: Optional[str] = Query(default=None),
    status: Optional[str] = Query(default=None),
) -> Dict[str, Any]:
    """列出观点与约定条目。"""
    statuses = [status] if status else None
    rows = await ctx.db.run(
        lambda c: ctx.anchors_repo.list_anchors(c, anchor_type=anchor_type, statuses=statuses, limit=200)
    )
    return {"items": [asdict(item) for item in rows]}


@router.post("/anchors")
async def create_anchor(payload: AnchorCreateIn, ctx: CtxDep) -> Dict[str, Any]:
    """运营手工创建条目（同步记一条 self 证据事件以保证可追溯）。"""
    # 往来要点：按条目种类写“新建观点”或“新建约定”
    note_interaction(kind=KIND_OPERATOR, summary="新建约定" if payload.anchor_type == "promise" else "新建观点")

    def _op(conn: sqlite3.Connection) -> Dict[str, Any]:
        ev_res = ctx.events_repo.ingest_batch(
            conn,
            [
                NewExperienceEvent(
                    idempotency_key=f"manual-anchor-{int(ctx.clock_ms())}-{uuid.uuid4().hex[:12]}",
                    branch_id=payload.branch_id,
                    occurred_at_ms=int(ctx.clock_ms()),
                    kind="promise_update" if payload.anchor_type == "promise" else "speech",
                    actor_role="self",
                    visibility=payload.visibility,
                    summary=payload.content,
                    verbatim=payload.verbatim,
                    save_id=payload.save_id,
                    metadata={"manual_operator": True},
                )
            ],
        )
        src_id = ev_res.inserted_ids[0] if ev_res.inserted_ids else None
        created = ctx.anchors_repo.create(
            conn,
            anchor_type=payload.anchor_type,
            content=payload.content,
            verbatim=payload.verbatim,
            source_event_id=src_id,
            branch_id=payload.branch_id,
            visibility=payload.visibility,
            save_id=payload.save_id,
            note=payload.note,
        )
        return {"item": asdict(created)}

    res = await ctx.db.run(_op)
    ctx.broker.publish("brief_updated", {"ts_ms": int(ctx.clock_ms())})
    return res


@router.patch("/anchors/{anchor_id}")
async def patch_anchor(
    anchor_id: int,
    payload: AnchorPatchIn,
    ctx: CtxDep,
) -> Dict[str, Any]:
    """编辑条目内容、标已兑现或判误记作废。"""
    updated = await ctx.db.run(
        lambda c: ctx.anchors_repo.update(
            c, anchor_id, content=payload.content, status=payload.status, note=payload.note
        )
    )
    if updated is None:
        raise HTTPException(status_code=404, detail=f"条目不存在: {anchor_id}")
    ctx.broker.publish("brief_updated", {"ts_ms": int(ctx.clock_ms())})
    # 往来要点：按改完后那条的类型写“修改观点/约定”，指定了状态再接状态中文名
    patch_summary = "修改约定" if updated.anchor_type == "promise" else "修改观点"
    if payload.status:
        patch_summary += f"，改为{ANCHOR_STATUS_LABELS.get(payload.status, payload.status)}"
    note_interaction(kind=KIND_OPERATOR, summary=patch_summary)
    return {"item": asdict(updated)}


@router.delete("/anchors/{anchor_id}")
async def delete_anchor(anchor_id: int, ctx: CtxDep) -> Dict[str, Any]:
    """删除指定条目。"""
    ok = await ctx.db.run(lambda c: ctx.anchors_repo.delete(c, anchor_id))
    if not ok:
        raise HTTPException(status_code=404, detail=f"条目不存在: {anchor_id}")
    ctx.broker.publish("brief_updated", {"ts_ms": int(ctx.clock_ms())})
    return {"ok": True}


# ---- 见闻与待聊话题 ----


@router.get("/topics")
async def list_topics(
    ctx: CtxDep,
    status: Optional[str] = Query(default=None),
    scope_type: Optional[str] = Query(default=None),
    epistemic: Optional[str] = Query(default=None),
    has_event_date: Optional[bool] = Query(default=None),
) -> Dict[str, Any]:
    """列出见闻与待聊话题及消费分支轨迹（支持按视角、信源级别与是否含事件日期筛选）。"""
    rows = await ctx.db.run(
        lambda c: ctx.topics_repo.list_all(
            c,
            status=status,
            scope_type=scope_type,
            epistemic=epistemic,
            has_event_date=has_event_date,
            limit=200,
        )
    )
    return {"items": [asdict(item) for item in rows]}


@router.post("/topics")
async def create_topic(payload: TopicCreateIn, ctx: CtxDep) -> Dict[str, Any]:
    """运营人工录入一条见闻或待聊话题（支持外界节点日期、信源可信度与兴趣标签）。"""
    now = int(ctx.clock_ms())
    ttl = payload.ttl_ms or ctx.config.synthesizer.topic_ttl_ms
    expires_at = now + ttl

    def _op(conn: sqlite3.Connection) -> Any:
        row = ctx.topics_repo.create(
            conn,
            title=payload.title,
            summary=payload.summary,
            reaction=payload.reaction,
            source_branch=payload.source_branch,
            source_event_id=None,
            visibility=payload.visibility,
            expires_at_ms=expires_at,
            scope_type=payload.scope_type,
            epistemic=payload.epistemic,
            event_date=payload.event_date,
            event_end_date=payload.event_end_date,
            event_time_label=payload.event_time_label,
            origin_scope=payload.origin_scope,
            source_platform=payload.source_platform,
            source_url=payload.source_url,
            source_author=payload.source_author,
            tags=payload.tags,
            cross_branch_allowed=payload.cross_branch_allowed,
        )
        if row.epistemic != "rumor" and row.tags:
            ctx.interest_engine.record_exposure(
                conn,
                row.tags,
                event_id=None,
                epistemic=row.epistemic,
                now_ms_val=now,
            )
        return row

    created = await ctx.db.run(_op)
    if ctx.config.embedding.auto_index:
        embed_text = " ".join(p for p in (created.title, created.summary, created.reaction, " ".join(created.tags)) if p)
        if embed_text:
            try:
                await ctx.retrieval.index_items([("topic", created.id, embed_text)])
            except Exception as exc:
                logger.warning(f"看板新增见闻后补齐向量失败: topic_id={created.id} err={exc}")
    ctx.broker.publish("brief_updated", {"reason": "topic_created", "topic_id": created.id, "ts_ms": now})
    return {"item": asdict(created)}


@router.patch("/topics/{topic_id}")
async def patch_topic(
    topic_id: int,
    payload: TopicPatchIn,
    ctx: CtxDep,
) -> Dict[str, Any]:
    """更新或归档见闻与待聊话题。"""
    fields = payload.model_fields_set
    updated = await ctx.db.run(
        lambda c: ctx.topics_repo.update(
            c,
            topic_id,
            title=payload.title,
            summary=payload.summary,
            reaction=payload.reaction,
            status=payload.status,
            visibility=payload.visibility,
            scope_type=payload.scope_type,
            epistemic=payload.epistemic,
            event_date=payload.event_date,
            clear_event_date="event_date" in fields and payload.event_date is None,
            event_end_date=payload.event_end_date,
            clear_event_end_date="event_end_date" in fields and payload.event_end_date is None,
            event_time_label=payload.event_time_label,
            origin_scope=payload.origin_scope,
            source_platform=payload.source_platform,
            source_url=payload.source_url,
            source_author=payload.source_author,
            tags=payload.tags,
            cross_branch_allowed=payload.cross_branch_allowed,
        )
    )
    if updated is None:
        raise HTTPException(status_code=404, detail=f"待聊话题不存在: {topic_id}")
    ctx.broker.publish("brief_updated", {"reason": "topic_updated", "topic_id": updated.id, "ts_ms": int(ctx.clock_ms())})
    return {"item": asdict(updated)}


@router.delete("/topics/{topic_id}")
async def delete_topic(topic_id: int, ctx: CtxDep) -> Dict[str, Any]:
    """删除待聊话题。"""
    ok = await ctx.db.run(lambda c: ctx.topics_repo.delete(c, topic_id))
    if not ok:
        raise HTTPException(status_code=404, detail=f"待聊话题不存在: {topic_id}")
    ctx.broker.publish("brief_updated", {"reason": "topic_deleted", "topic_id": topic_id, "ts_ms": int(ctx.clock_ms())})
    return {"ok": True}


# ---- 兴趣热度与偏好培养 ----


@router.get("/interests")
async def list_interests(
    ctx: CtxDep,
    status: Optional[str] = Query(default=None),
) -> Dict[str, Any]:
    """列出麦麦的兴趣热度与偏好培养方向（含运营置顶、自动升格、活跃关注、萌芽与已屏蔽）。"""
    statuses = [status] if status else None
    rows = await ctx.db.run(lambda c: ctx.interests_repo.list_all(c, statuses=statuses, limit=200))
    return {"items": [asdict(item) for item in rows]}


@router.post("/interests")
async def create_interest(payload: InterestCreateIn, ctx: CtxDep) -> Dict[str, Any]:
    """运营手动新增一条置顶关注方向或屏蔽方向。"""
    initial_heat = 5.0 if payload.status == "pinned" else (0.0 if payload.status == "muted" else 2.0)
    created = await ctx.db.run(
        lambda c: ctx.interests_repo.create_or_update(
            c,
            tag=payload.tag or payload.display_name,
            display_name=payload.display_name,
            category=payload.category,
            heat_score=initial_heat,
            status=payload.status,
            notes=payload.notes,
        )
    )
    note_interaction(kind=KIND_OPERATOR, summary=f"维护兴趣方向 · #{created.id}")
    ctx.broker.publish("brief_updated", {"reason": "interest_created", "interest_id": created.id, "ts_ms": int(ctx.clock_ms())})
    return {"item": asdict(created)}


@router.patch("/interests/{interest_id}")
async def patch_interest(
    interest_id: int,
    payload: InterestPatchIn,
    ctx: CtxDep,
) -> Dict[str, Any]:
    """局部更新兴趣方向（支持运营一键置顶、屏蔽、恢复活跃或改备注）。"""
    updated = await ctx.db.run(
        lambda c: ctx.interests_repo.update(
            c,
            interest_id,
            display_name=payload.display_name,
            category=payload.category,
            status=payload.status,
            heat_score=payload.heat_score,
            notes=payload.notes,
        )
    )
    if updated is None:
        raise HTTPException(status_code=404, detail=f"兴趣方向不存在: {interest_id}")
    note_interaction(kind=KIND_OPERATOR, summary=f"调整兴趣方向 · #{updated.id}")
    ctx.broker.publish("brief_updated", {"reason": "interest_updated", "interest_id": updated.id, "ts_ms": int(ctx.clock_ms())})
    return {"item": asdict(updated)}


@router.delete("/interests/{interest_id}")
async def delete_interest(interest_id: int, ctx: CtxDep) -> Dict[str, Any]:
    """删除一条兴趣画像记录。"""
    ok = await ctx.db.run(lambda c: ctx.interests_repo.delete(c, interest_id))
    if not ok:
        raise HTTPException(status_code=404, detail=f"兴趣方向不存在: {interest_id}")
    note_interaction(kind=KIND_OPERATOR, summary=f"删除兴趣方向 · #{interest_id}")
    ctx.broker.publish("brief_updated", {"reason": "interest_deleted", "interest_id": interest_id, "ts_ms": int(ctx.clock_ms())})
    return {"ok": True}


# ---- 跨端人物档案 ----


@router.get("/persons")
async def list_persons(ctx: CtxDep) -> Dict[str, Any]:
    """列出跨端人物档案及关联平台账号与待审候选。"""
    people = await ctx.identity.list_persons_with_identities()
    candidates = await ctx.identity.list_candidates(status="pending")
    return {
        "persons": [
            {
                **asdict(item.person),
                "identities": [asdict(ident) for ident in item.identities],
            }
            for item in people
        ],
        "candidates": [asdict(cand) for cand in candidates],
    }


@router.post("/persons")
async def create_person(payload: PersonCreateIn, ctx: CtxDep) -> Dict[str, Any]:
    """创建统一人物档案。"""
    person = await ctx.identity.create_person(
        display_name=payload.display_name,
        notes=payload.notes,
        visibility_tier=payload.visibility_tier,
    )
    return {"person": asdict(person)}


@router.delete("/persons/{person_id}")
async def delete_person(person_id: int, ctx: CtxDep) -> Dict[str, Any]:
    """删除人物档案。"""
    ok = await ctx.identity.delete_person(person_id)
    if not ok:
        raise HTTPException(status_code=404, detail=f"人物不存在: {person_id}")
    return {"ok": True}


@router.post("/persons/bind")
async def bind_person_identity(payload: IdentityBindIn, ctx: CtxDep) -> Dict[str, Any]:
    """显式绑定平台账号到人物。"""
    try:
        ident = await ctx.identity.bind_identity(
            person_id=payload.person_id,
            platform=payload.platform,
            external_id=payload.external_id,
            external_name=payload.external_name,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"identity": asdict(ident)}


@router.post("/persons/unbind")
async def unbind_person_identity(payload: IdentityUnbindIn, ctx: CtxDep) -> Dict[str, Any]:
    """解除平台账号绑定。"""
    ok = await ctx.identity.unbind_identity(platform=payload.platform, external_id=payload.external_id)
    return {"ok": ok}


@router.post("/persons/bind-tokens")
async def issue_bind_token(payload: BindTokenIssueIn, ctx: CtxDep) -> Dict[str, Any]:
    """签发用户自助绑定口令。"""
    try:
        tok = await ctx.identity.issue_bind_token(
            person_id=payload.person_id,
            platform_hint=payload.platform_hint,
            ttl_ms=payload.ttl_ms,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"token": asdict(tok)}


@router.post("/persons/bind-tokens/redeem")
async def redeem_bind_token(payload: BindTokenRedeemIn, ctx: CtxDep) -> Dict[str, Any]:
    """核销自助绑定口令。"""
    try:
        ident = await ctx.identity.redeem_bind_token(
            token=payload.token,
            platform=payload.platform,
            external_id=payload.external_id,
            external_name=payload.external_name,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"identity": asdict(ident)}


@router.post("/persons/candidates/{candidate_id}/approve")
async def approve_candidate(candidate_id: int, ctx: CtxDep) -> Dict[str, Any]:
    """批准疑似同人候选并完成绑定。"""
    resolved = await ctx.identity.resolve_candidate(candidate_id=candidate_id, approve=True)
    if resolved is None:
        raise HTTPException(status_code=404, detail=f"候选不存在: {candidate_id}")
    return {"candidate": asdict(resolved)}


@router.post("/persons/candidates/{candidate_id}/reject")
async def reject_candidate(candidate_id: int, ctx: CtxDep) -> Dict[str, Any]:
    """驳回疑似同人候选。"""
    resolved = await ctx.identity.resolve_candidate(candidate_id=candidate_id, approve=False)
    if resolved is None:
        raise HTTPException(status_code=404, detail=f"候选不存在: {candidate_id}")
    return {"candidate": asdict(resolved)}


@router.get("/persons/{person_id}/preview")
async def preview_person_projection(
    person_id: int,
    ctx: CtxDep,
    target_visibility: str = Query(default="public"),
) -> Dict[str, Any]:
    """按可见性等级预览某位跨端人物送给模型看的脱敏卡片。"""
    card = await ctx.identity.preview_person(person_id=person_id, target_visibility=target_visibility)
    if card is None:
        raise HTTPException(status_code=404, detail=f"人物不存在: {person_id}")
    return {"card": asdict(card)}


@router.post("/persons/forget")
async def forget_person_identity(payload: ForgetIdentityIn, ctx: CtxDep) -> Dict[str, Any]:
    """执行跨端遗忘，永久停止记录并擦除关联互动。"""
    res = await ctx.identity.forget_identity(
        platform=payload.platform,
        external_id=payload.external_id,
        wipe_person=payload.wipe_person,
    )
    ctx.broker.publish("brief_updated", {"ts_ms": int(ctx.clock_ms())})
    return {"ok": True, **res}


# ---- 接入监控与调试 ----


@router.get("/branches")
async def list_branches(ctx: CtxDep) -> Dict[str, Any]:
    """列出各接入分支当前状态与近期签出场次。"""

    def _op(conn: sqlite3.Connection) -> Dict[str, Any]:
        return {
            "branches": [
                {
                    **asdict(b),
                    # 附带各接入端中文名，取值口径与 timeline 接口一致
                    "label": branch_label(b.branch_id),
                }
                for b in ctx.sessions_repo.list_branches(conn)
            ],
            # 近期场次连已结束的游戏场次一起列：看板的各端时间图要把它画成一块，
            # 而各端一律平等，不能只看直播。面向模型的“刚下播”提示不走这条路径，仍只认直播。
            "recent_sessions": [
                asdict(s) for s in ctx.sessions_repo.list_recent_checkouts(conn, limit=10, kinds=("live", "rehearsal"))
            ],
            # 透出后端维护的接入端中文名映射表全量条目，按定义顺序返回
            "known_branches": [
                {"branch_id": branch_id, "label": label} for branch_id, label in known_branch_labels()
            ],
        }

    return await ctx.db.run(_op)


@router.post("/simulate-event")
async def simulate_event(
    payload: EventIn,
    ctx: CtxDep,
    synthesize_now: bool = Query(default=True),
    force_seal: bool = Query(default=True),
) -> Dict[str, Any]:
    """接入调试：投递一条模拟事件，并可立即运行一轮日内整理查看效果。"""
    # 往来要点：“投递模拟事件，算作{端的中文名}”，要求立即整理时再接上
    simulate_summary = f"投递模拟事件，算作{branch_label(payload.branch_id)}"
    if synthesize_now:
        simulate_summary += "，并整理了一轮"
    note_interaction(kind=KIND_OPERATOR, summary=simulate_summary)
    ingest_res = await ctx.event_ingest.ingest_events([to_new_event(payload)])
    report_dict: Optional[Dict[str, Any]] = None
    if synthesize_now:
        report = await ctx.bg_synthesizer.trigger_now(force_seal=force_seal, trigger="看板上手动触发")
        report_dict = asdict(report)
    # 保持既有响应结构不变：把用例结果对象映射回原来的 ingest 字段
    return {
        "ingest": {
            "ok": True,
            "accepted": ingest_res.accepted,
            "deduplicated": ingest_res.deduplicated,
            "inserted_ids": ingest_res.inserted_ids,
        },
        "synthesis": report_dict,
    }


@router.get("/preview-view")
async def preview_view(
    ctx: CtxDep,
    branch_id: str = Query(default="amaidesu"),
    target_visibility: str = Query(default="public"),
    save_id: Optional[str] = Query(default=None),
    active_actors: str = Query(default=""),
) -> Dict[str, Any]:
    """接入调试：实时预览指定分支与场合下模型将收到的完整稳定背景与实时动态文本。"""
    proj = await ctx.projector.build_context(
        branch_id=branch_id,
        target_visibility=target_visibility,
        save_id=save_id,
        active_actors=parse_active_actors(active_actors),
        include_topics=True,
        include_directory=True,
    )
    return {
        "brief_etag": proj.brief_etag,
        "stable_brief": proj.stable_brief or "",
        "live_context": proj.live_context,
        "actor_cards": [asdict(c) for c in proj.actor_cards],
        "fresh_topics": [asdict(t) for t in proj.fresh_topics],
        "open_promises": [asdict(p) for p in proj.open_promises],
        "save_brief": proj.save_brief,
    }


# ---- 往来记录查询 ----


def _split_csv(raw: Optional[str]) -> Optional[List[str]]:
    """把逗号分隔的筛选参数拆成列表；全空返回 None 表示不过滤。"""
    items = [part.strip() for part in (raw or "").split(",") if part.strip()]
    return items or None


@router.get("/interactions")
async def list_interactions(
    ctx: CtxDep,
    since_ms: Optional[int] = Query(default=None, ge=0),
    until_ms: Optional[int] = Query(default=None, ge=0),
    branch_id: Optional[str] = Query(default=None),
    kind: str = Query(default=""),
    status: str = Query(default=""),
    limit: int = Query(default=300, ge=1, le=1000),
    before_id: Optional[int] = Query(default=None, ge=1),
) -> Dict[str, Any]:
    """按时间倒序分页查往来记录（新的在前，只取编号小于 before_id 的）。

    总数按同一套筛选条件（含 before_id）计算，和这一页出自同一个事务，供前端判断还有没有更多。
    """
    start, end = _resolve_interaction_window(ctx, since_ms, until_ms)
    items, total = await ctx.interactions.page_entries(
        since_ms=start,
        until_ms=end,
        branch_id=(branch_id or "").strip() or None,
        kinds=_split_csv(kind),
        statuses=_split_csv(status),
        limit=limit,
        before_id=before_id,
    )
    return {
        "items": [asdict(entry) for entry in items],
        "total": total,
        "has_more": total > len(items),
    }


@router.get("/interactions/summary")
async def interactions_summary(
    ctx: CtxDep,
    since_ms: Optional[int] = Query(default=None, ge=0),
    until_ms: Optional[int] = Query(default=None, ge=0),
    last_ms: Optional[int] = Query(default=None, ge=1000),
) -> Dict[str, Any]:
    """汇总一段时间里的往来概况：总数、按种类与结果、各端计数与 MaiGO 自身整理轮次。"""
    start, end = _resolve_interaction_window(ctx, since_ms, until_ms, last_ms)
    summary = await ctx.interactions.summarize(since_ms=start, until_ms=end)
    now = int(ctx.clock_ms())
    # 当前作息日的起止与 /dashboard/timeline 的 day_window 同一套口径
    current_day, _ = compute_day_and_slot(
        now,
        day_rollover_hour=ctx.config.day_rollover_hour,
        timezone_offset_hours=ctx.config.timezone_offset_hours,
    )
    window_start_ms, window_end_ms = compute_day_window_ms(
        current_day,
        day_rollover_hour=ctx.config.day_rollover_hour,
        timezone_offset_hours=ctx.config.timezone_offset_hours,
    )
    return {
        "since_ms": start,
        "until_ms": end,
        "now_ms": now,
        "total": summary.total,
        "by_kind": dict(summary.by_kind),
        "by_status": dict(summary.by_status),
        "branches": [asdict(branch) for branch in summary.branches],
        "maigo": (
            {"count": summary.maigo_count, "last_occurred_ms": summary.maigo_last_occurred_ms}
            if summary.maigo_count > 0 and summary.maigo_last_occurred_ms is not None
            else None
        ),
        "today_window": {"start_ms": window_start_ms, "end_ms": window_end_ms},
    }


def _board_detail_out(row: BoardMessageRow) -> BoardMessageDetailOut:
    """把一条留言连同它的提及记录和材料转成给看板的输出；看板给运营看全部内容，文字不脱敏。"""
    return BoardMessageDetailOut(
        id=row.id,
        source_branch=row.source_branch,
        kind=row.kind,
        visibility=row.visibility,
        summary=row.summary,
        reaction=row.reaction,
        verbatim=row.verbatim,
        created_at_ms=row.created_at_ms,
        event_id=row.source_event_id,
        materials=[
            BoardMaterialOut(
                kind=item.kind,
                url=item.url,
                title=item.title,
                material_id=item.id if item.kind == "image" else None,
                mime_type=item.mime_type,
            )
            for item in row.materials
        ],
        targets=[
            BoardTargetOut(
                target_branch=item.target_branch,
                read_at_ms=item.read_at_ms,
                checkout_id=item.checkout_id,
            )
            for item in row.targets
        ],
    )


@router.get("/board", response_model=BoardListOut)
async def list_board(
    ctx: CtxDep,
    source_branch: Optional[str] = Query(default=None),
    target_branch: Optional[str] = Query(default=None),
    unread_only: bool = Query(default=False),
    limit: int = Query(default=50, ge=1, le=200),
    before_id: Optional[int] = Query(default=None, ge=1),
    since_ms: Optional[int] = Query(default=None, ge=0),
    until_ms: Optional[int] = Query(default=None, ge=0),
) -> BoardListOut:
    """按时间倒序读留言板（新的在前），给看板的“留言板”页；可按贴的端、被提及的端、留言时间段筛。"""
    rows = await ctx.board.list_messages(
        source_branch=(source_branch or "").strip().lower() or None,
        target_branch=(target_branch or "").strip().lower() or None,
        unread_only=unread_only,
        before_id=before_id,
        limit=limit,
        since_ms=since_ms,
        until_ms=until_ms,
    )
    return BoardListOut(messages=[_board_detail_out(row) for row in rows], now_ms=int(ctx.clock_ms()))


@router.get("/board/materials/{material_id}")
async def get_board_material(ctx: CtxDep, material_id: int) -> Response:
    """取一条留言的附图；不是图片或文件已经不在了按 404 回。"""
    found = await ctx.board.read_material(material_id)
    if found is None:
        raise HTTPException(status_code=404, detail="留言附图不存在")
    row, data = found
    return Response(content=data, media_type=row.mime_type or "application/octet-stream")


# ---- 日程规划与定期日历管理 ----


@router.get("/schedule")
async def get_schedule(
    ctx: CtxDep,
    start_date: Optional[str] = Query(default=None),
    end_date: Optional[str] = Query(default=None),
    include_cancelled: bool = Query(default=True),
) -> Dict[str, Any]:
    """查询指定日期区间内展开后的日程实例与全部规划规则，供月历视图与日程管理共用。"""
    now = int(ctx.clock_ms())
    current_day, _current_slot = compute_day_and_slot(
        now,
        day_rollover_hour=ctx.config.day_rollover_hour,
        timezone_offset_hours=ctx.config.timezone_offset_hours,
    )
    try:
        start_d = parse_iso_date(start_date) if start_date else parse_iso_date(current_day)
        end_d = parse_iso_date(end_date) if end_date else (start_d + timedelta(days=34))
    except ValueError as exc:
        logger.warning(f"日程查询参数日期非法: start={start_date!r} end={end_date!r} 错误={exc}")
        raise HTTPException(status_code=400, detail=f"日期需为 YYYY-MM-DD 格式: {exc}") from exc
    if end_d < start_d:
        raise HTTPException(status_code=400, detail="end_date 不能早于 start_date")
    if (end_d - start_d).days > 180:
        raise HTTPException(status_code=400, detail="单次展开日期跨度不能超过 180 天")

    start_key = start_d.isoformat()
    end_key = end_d.isoformat()

    def _op(conn: sqlite3.Connection) -> Dict[str, Any]:
        items = ctx.schedule_repo.list_items(conn, limit=500)
        excs = (
            ctx.schedule_repo.list_exceptions(conn, item_ids=[item.id for item in items])
            if items
            else []
        )
        occurrences = expand_schedule_range(
            items,
            excs,
            start_date=start_key,
            end_date=end_key,
            include_cancelled=include_cancelled,
            include_done=True,
        )
        sightings = ctx.topics_repo.list_by_event_date_range(
            conn,
            start_date=start_key,
            end_date=end_key,
            visibilities=None,
            include_archived=False,
            limit=200,
        )
        excs_by_item: Dict[int, List[Dict[str, Any]]] = {}
        for exc in excs:
            excs_by_item.setdefault(exc.item_id, []).append(asdict(exc))
        return {
            "current_day": current_day,
            "start_date": start_key,
            "end_date": end_key,
            "items": [
                {
                    **asdict(item),
                    "time_label": format_time_label(item.time_mode, item.slot_key, item.start_time, item.end_time),
                    "exceptions": excs_by_item.get(item.id, []),
                }
                for item in items
            ],
            "occurrences": [
                {
                    **asdict(occ),
                    "time_label": format_time_label(occ.time_mode, occ.slot_key, occ.start_time, occ.end_time),
                }
                for occ in occurrences
            ],
            "sightings": [asdict(s) for s in sightings],
        }

    return await ctx.db.run(_op)


@router.post("/schedule")
async def create_schedule_item(payload: ScheduleItemCreateIn, ctx: CtxDep) -> Dict[str, Any]:
    """新建一条一次性或定期日程规划，并立即广播稳定背景变更。"""
    item = await ctx.db.run(
        lambda c: ctx.schedule_repo.create(
            c,
            title=payload.title,
            notes=payload.notes,
            category=payload.category,
            certainty=payload.certainty,
            status=payload.status,
            visibility=payload.visibility,
            start_date=payload.start_date,
            time_mode=payload.time_mode,
            slot_key=payload.slot_key,
            start_time=payload.start_time,
            end_time=payload.end_time,
            recurrence=payload.recurrence,
            weekdays=payload.weekdays,
            month_day=payload.month_day,
            until_date=payload.until_date,
            pin_preview=payload.pin_preview,
        )
    )
    note_interaction(kind=KIND_OPERATOR, scope=item.visibility, summary=f"新增日程规划 · #{item.id}")
    ctx.broker.publish("brief_updated", {"reason": "schedule_created", "item_id": item.id})
    return {
        "ok": True,
        "item": {
            **asdict(item),
            "time_label": format_time_label(item.time_mode, item.slot_key, item.start_time, item.end_time),
        },
    }


@router.patch("/schedule/{item_id}")
async def update_schedule_item(item_id: int, payload: ScheduleItemPatchIn, ctx: CtxDep) -> Dict[str, Any]:
    """局部更新一条日程规划（含状态、时间、定期规则与提前预告开关）。"""
    fields = payload.model_fields_set
    # 校验跨字段约束（例如把时间粒度改为具体时刻时须给出 start_time）
    existing = await ctx.db.run(lambda c: ctx.schedule_repo.get_by_id(c, item_id))
    if existing is None:
        raise HTTPException(status_code=404, detail="日程规划不存在")

    eff_tmode = payload.time_mode if payload.time_mode is not None else existing.time_mode
    eff_stime = payload.start_time if payload.start_time is not None else existing.start_time
    if eff_tmode == "exact" and not eff_stime.strip():
        raise HTTPException(status_code=422, detail="选择具体时刻时必须填写 start_time（HH:MM）")
    eff_start = payload.start_date if payload.start_date is not None else existing.start_date
    eff_until = (
        None
        if ("until_date" in fields and payload.until_date is None)
        else (payload.until_date if payload.until_date is not None else existing.until_date)
    )
    if eff_until and eff_until < eff_start:
        raise HTTPException(status_code=422, detail="重复截止日期不能早于开始日期")

    updated = await ctx.db.run(
        lambda c: ctx.schedule_repo.update(
            c,
            item_id,
            title=payload.title,
            notes=payload.notes,
            category=payload.category,
            certainty=payload.certainty,
            status=payload.status,
            visibility=payload.visibility,
            start_date=payload.start_date,
            time_mode=payload.time_mode,
            slot_key=payload.slot_key,
            start_time=payload.start_time,
            end_time=payload.end_time,
            recurrence=payload.recurrence,
            weekdays=payload.weekdays,
            month_day=payload.month_day,
            clear_month_day="month_day" in fields and payload.month_day is None,
            until_date=payload.until_date,
            clear_until_date="until_date" in fields and payload.until_date is None,
            pin_preview=payload.pin_preview,
        )
    )
    if updated is None:
        raise HTTPException(status_code=404, detail="日程规划不存在")
    note_interaction(kind=KIND_OPERATOR, scope=updated.visibility, summary=f"修改日程规划 · #{updated.id}")
    ctx.broker.publish("brief_updated", {"reason": "schedule_updated", "item_id": updated.id})
    return {
        "ok": True,
        "item": {
            **asdict(updated),
            "time_label": format_time_label(updated.time_mode, updated.slot_key, updated.start_time, updated.end_time),
        },
    }


@router.delete("/schedule/{item_id}")
async def delete_schedule_item(item_id: int, ctx: CtxDep) -> Dict[str, Any]:
    """删除一条日程规划及其关联的单次例外记录。"""
    deleted = await ctx.db.run(lambda c: ctx.schedule_repo.delete(c, item_id))
    if not deleted:
        raise HTTPException(status_code=404, detail="日程规划不存在")
    note_interaction(kind=KIND_OPERATOR, summary=f"删除日程规划 · #{item_id}")
    ctx.broker.publish("brief_updated", {"reason": "schedule_deleted", "item_id": item_id})
    return {"ok": True, "deleted": True}


@router.put("/schedule/{item_id}/exceptions/{occurrence_date}")
async def upsert_schedule_exception(
    item_id: int,
    occurrence_date: str,
    payload: ScheduleExceptionPutIn,
    ctx: CtxDep,
) -> Dict[str, Any]:
    """为定期规划的某个发生日写入单次例外（改期、改时间/内容、标完成或单次取消）。"""
    try:
        parse_iso_date(occurrence_date)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=f"occurrence_date 需为 YYYY-MM-DD 格式: {occurrence_date}") from exc

    existing = await ctx.db.run(lambda c: ctx.schedule_repo.get_by_id(c, item_id))
    if existing is None:
        raise HTTPException(status_code=404, detail="日程规划不存在")

    exc_row = await ctx.db.run(
        lambda c: ctx.schedule_repo.upsert_exception(
            c,
            item_id=item_id,
            occurrence_date=occurrence_date,
            action=payload.action,
            override_date=payload.override_date,
            override_title=payload.override_title,
            override_notes=payload.override_notes,
            override_time_mode=payload.override_time_mode,
            override_slot_key=payload.override_slot_key,
            override_start_time=payload.override_start_time,
            override_end_time=payload.override_end_time,
            override_certainty=payload.override_certainty,
        )
    )
    note_interaction(
        kind=KIND_OPERATOR,
        scope=existing.visibility,
        summary=f"调整定期日程单次例外 · #{item_id} {occurrence_date}",
    )
    ctx.broker.publish("brief_updated", {"reason": "schedule_exception_updated", "item_id": item_id})
    return {"ok": True, "exception": asdict(exc_row)}


@router.delete("/schedule/{item_id}/exceptions/{occurrence_date}")
async def delete_schedule_exception(item_id: int, occurrence_date: str, ctx: CtxDep) -> Dict[str, Any]:
    """删除定期日程某天的单次例外，恢复母规划原本的安排。"""
    try:
        parse_iso_date(occurrence_date)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=f"occurrence_date 需为 YYYY-MM-DD 格式: {occurrence_date}") from exc

    deleted = await ctx.db.run(
        lambda c: ctx.schedule_repo.delete_exception(c, item_id=item_id, occurrence_date=occurrence_date)
    )
    if not deleted:
        raise HTTPException(status_code=404, detail="该日期不存在单次例外")
    note_interaction(kind=KIND_OPERATOR, summary=f"恢复定期日程单次安排 · #{item_id} {occurrence_date}")
    ctx.broker.publish("brief_updated", {"reason": "schedule_exception_deleted", "item_id": item_id})
    return {"ok": True, "deleted": True}
