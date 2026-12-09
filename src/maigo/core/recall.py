"""双路多源混合检索服务：SQLite FTS5/拆词稀疏召回 + 单机语义向量 RRF 融合。

职责边界：
1. 同时检索 L0 原件书库（episode_records / episodes）、L2 实体关系图谱（knowledge_relations）、
   以及 L1 事件/主线/约定，按综合权重、温和时间衰减与抗同端回声规则排序；
2. 所有命中结果强制附带本地日期与场次/来源锚点，并严格执行可见性裁剪、遗忘过滤与账号脱敏；
3. 提供高置信度结构化召回接口（``high_confidence_only=True``），供接入端自动预召回宁缺毋滥。
"""

from __future__ import annotations

import asyncio
from array import array
from collections import OrderedDict
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hashlib
import math
import sqlite3
from typing import Any, Dict, List, Optional, Protocol, Sequence, Tuple, Union

import httpx

try:
    import numpy as np
except ImportError:  # pragma: no cover - 未安装可选 numpy 时自动退回纯 Python 预归一化路径
    np = None  # type: ignore[assignment]

from maigo.config import EmbeddingConfig
from maigo.core.digest_rules import is_hollow_interaction
from maigo.core.identity import IdentityService
from maigo.core.interests import (
    format_sighting_badge,
    format_sighting_perspective_hint,
)
from maigo.core.models import (
    DailyChronicleRow,
    EpisodeRecordRow,
    EpisodeRow,
    ExperienceEventRow,
    KnowledgeRelationRow,
    LifeArcRow,
    PersonaAnchorRow,
    ScheduleExceptionRow,
    ScheduleItemRow,
    TopicSeedRow,
)
from maigo.core.privacy import (
    allowed_visibilities,
    branch_label,
    describe_visibility_scope,
    normalize_visibility,
    sanitize_for_model,
)
from maigo.core.schedule import (
    SCHEDULE_CATEGORY_LABELS,
    SCHEDULE_CERTAINTY_LABELS,
    expand_schedule_range,
    format_time_label,
    next_occurrence_label,
)
from maigo.core.time_semantics import (
    SLOT_BASE_LABELS,
    ResolvedTimeWindow,
    SourceFilter,
    compute_workday_date,
    extract_time_window_from_query,
    format_cn_date_with_rel,
    format_episode_time_span,
    format_local_datetime,
    has_pre_recall_time_intent,
    is_live_session_intent,
    is_schedule_intent,
    is_timetable_overview_query,
    resolve_source_filter,
    resolve_time_window,
)
from maigo.runtime import ClockMs, get_logger, now_ms
from maigo.storage.db import MaiGODatabase
from maigo.storage.repos import (
    DailyChronicleRepo,
    EmbeddingRepo,
    EpisodeRepo,
    ExperienceEventRepo,
    KnowledgeGraphRepo,
    LifeArcRepo,
    PersonaAnchorRepo,
    PersonRepo,
    ScheduleRepo,
    TopicSeedRepo,
)
from maigo.storage.repos.topics import is_sighting_allowed_for_context
from maigo.storage.repos._text import count_term_hits, extract_query_terms

logger = get_logger("services.retrieval")

_RRF_K = 60.0
# 面向中文向量模型（如 bge-m3）的余弦底线：低于 0.48 不参与融合，杜绝无关记录凑数
_MIN_COSINE_SCORE = 0.48
# 自动预召回的强语义命中门槛：有实词重合需 >=0.56，纯跨词语义命中需 >=0.68，宁缺毋滥
_HIGH_CONF_COSINE_SCORE = 0.56


def _format_public_source_url(topic: TopicSeedRow) -> str:
    """为非私密见闻拼装可原样转发的公开链接片段，供群聊或直播联想时顺手贴出。

    触发条件：见闻命中召回或事件日期直查时调用；
    设计原因：链接本身是有意保存的公开定位地址，若经过通用长数字脱敏会破坏网址里的
    视频/帖子编号，因此仅校验 http(s) 协议头与非私密可见性后原样保留单行链接。
    """
    if topic.visibility == "private":
        return ""
    raw = " ".join((topic.source_url or "").split()).strip()
    if not raw or not (raw.startswith("http://") or raw.startswith("https://")):
        return ""
    return f" 链接：{raw}"
_PURE_SEMANTIC_HIGH_CONF = 0.68
_DECAY_HALF_LIFE_DAYS = 60.0
_DAY_MS = 24 * 3600 * 1000

_RECORD_TYPE_LABELS: Dict[str, str] = {
    "game_event": "游戏记录",
    "speech": "原话",
    "timeline_chunk": "分段实录",
    "work_doc": "存档笔记",
    "creature": "同伴名册",
    "archive_line": "场次档案",
    "interaction_fact": "互动细节",
}

# 按证据信息密度分层加权，让高信噪比笔记/名册/场次档案优先于高频碎事件与碎原话浮出
_RECORD_TYPE_WEIGHTS: Dict[str, float] = {
    "work_doc": 1.45,
    "creature": 1.45,
    "archive_line": 1.38,
    "timeline_chunk": 1.22,
    "interaction_fact": 1.15,
    "game_event": 1.05,
    "speech": 0.95,
}
_NOISY_GAME_EVENT_TYPES: frozenset[str] = frozenset(
    {
        "place_near",
        "place_left",
        "attention_required",
        "delegation_accepted",
        "delegation_queued",
        "delegation_cancelled",
    }
)
_QUERY_VEC_CACHE_MAX = 256
_QUERY_VEC_CACHE_TTL_MS = 10 * 60 * 1000


@dataclass
class _ModelVectorIndex:
    """进程内单模型全量归一化向量缓存，避免每次查询重扫 SQLite BLOB 并消除 4000 条截断。"""

    count: int
    max_updated_at_ms: int
    dims: int
    keys: List[Tuple[str, int]]
    np_matrix: Any = None
    py_vectors: Optional[List[List[float]]] = None


class EmbeddingClient(Protocol):
    """可替换的文本向量化客户端协议（便于离线单测注入确定性向量）。"""

    @property
    def model_name(self) -> str: ...

    async def embed_texts(self, texts: Sequence[str]) -> Optional[List[List[float]]]: ...


class OpenAIEmbeddingClient:
    """基于 OpenAI 兼容 ``/embeddings`` 接口的异步向量化客户端。"""

    def __init__(self, *, base_url: str, api_key: str, model: str, timeout_ms: int = 10_000) -> None:
        self._base_url = base_url.rstrip("/")
        self._api_key = api_key
        self._model = model.strip()
        self._timeout_s = max(0.5, timeout_ms / 1000.0)

    @property
    def model_name(self) -> str:
        return self._model

    async def embed_texts(self, texts: Sequence[str]) -> Optional[List[List[float]]]:
        """批量向量化文本；远端不可达或返回异常时记录告警并返回 None 降级纯稀疏检索。"""
        if not self._base_url or not self._model or not texts:
            return None
        headers = {"Content-Type": "application/json"}
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"
        payload = {"model": self._model, "input": list(texts)}
        try:
            async with httpx.AsyncClient(timeout=self._timeout_s) as client:
                resp = await client.post(f"{self._base_url}/embeddings", headers=headers, json=payload)
                resp.raise_for_status()
                data = resp.json().get("data") or []
            ordered = sorted(data, key=lambda item: int(item.get("index", 0)))
            vectors = [[float(x) for x in (item.get("embedding") or [])] for item in ordered]
            return vectors if len(vectors) == len(texts) and all(vectors) else None
        except Exception as exc:
            logger.warning(f"调用外部 Embedding 服务失败，自动退回纯稀疏检索: {exc}")
            return None


def _pack_vector(vec: Sequence[float]) -> bytes:
    arr = array("f", (float(x) for x in vec))
    return arr.tobytes()


def _unpack_vector(blob: bytes) -> List[float]:
    arr = array("f")
    arr.frombytes(blob)
    return list(arr)


def _cosine_similarity(a: Sequence[float], b: Sequence[float]) -> float:
    if not a or len(a) != len(b):
        return 0.0
    dot = 0.0
    na = 0.0
    nb = 0.0
    for x, y in zip(a, b, strict=True):
        dot += x * y
        na += x * x
        nb += y * y
    denom = math.sqrt(na) * math.sqrt(nb)
    return dot / denom if denom > 1e-12 else 0.0


def _content_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:32]


def _excerpt_around_terms(text: str, terms: Sequence[str], *, max_len: int = 320) -> str:
    """对超长原件（如 2000 字存档工作笔记）按首个命中实词截取上下文窗口，避免单条撑爆召回篇幅。"""
    compact = " ".join(text.split()).strip()
    if len(compact) <= max_len:
        return compact
    lowered = compact.lower()
    hit_pos = -1
    for tok in terms:
        clean_tok = tok.strip().lower()
        if not clean_tok:
            continue
        pos = lowered.find(clean_tok)
        if pos >= 0:
            hit_pos = pos
            break
    if hit_pos < 0 or hit_pos < max_len // 2:
        return compact[: max_len - 1].rstrip() + "…"
    start = max(0, hit_pos - max_len // 3)
    end = min(len(compact), start + max_len - 2)
    snippet = compact[start:end].strip()
    prefix = "…" if start > 0 else ""
    suffix = "…" if end < len(compact) else ""
    return f"{prefix}{snippet}{suffix}"


@dataclass(frozen=True)
class RecallHit:
    """结构化召回单条结果（供高置信自动预召回与 HTTP/MCP 响应共用）。"""

    item_type: str
    item_id: int
    text: str
    score: float
    occurred_at_ms: int
    strong_hit: bool


@dataclass(frozen=True)
class RecallResult:
    """结构化召回总结果。"""

    text: str
    hits: List[RecallHit]
    strong_hit: bool


@dataclass
class _CandidateItem:
    key: Tuple[str, int]
    text: str
    raw_text: str
    occurred_at_ms: int
    weight: float = 1.0
    sparse_rank: Optional[int] = None
    dense_rank: Optional[int] = None
    cosine_score: float = 0.0
    term_hits: int = 0


def should_exclude_recall_item(
    conn: sqlite3.Connection,
    identity: IdentityService,
    row: Union[EpisodeRecordRow, ExperienceEventRow, PersonaAnchorRow],
    *,
    item_type: str,
    echo_branch: str,
    high_confidence_only: bool,
) -> Tuple[bool, bool]:
    """判断单条候选是否应被排除：稀疏采集循环与稠密按主键取数（``_load_dense_item``）共用同一份规则。

    返回 ``(是否整条排除, 是否同端历史发言)``；第二个返回值仅事件在未被排除时会用到，
    供普通召回对同端历史发言做降权。覆盖范围仅为两条召回路此前各写一遍的排除规则：
    1. 事件的遗忘请求、无细节空壳互动、命中遗忘名单账号；
    2. 已作废（void）锚点；
    3. 调用方分支自身的历史“发言”（事件按 ``kind``、原件记录按 ``record_type`` 判定）
       在高置信自动预召回下整条排除。
    可见性与时间窗不在此判断：稀疏路由各仓储 ``search`` 的 SQL 完成，稠密路在取数分支各自校验。

    ``row`` 按 ``item_type`` 传入对应仓储行：``event`` → 事件行（空壳判定需要完整行）、
    ``record`` → 原件行、``anchor`` → 锚点行；其余类型没有跨路重复规则，无需调用本函数。
    """
    if item_type == "event":
        if row.kind == "forget_request" or is_hollow_interaction(row) or identity.has_forgotten_actor_sync(conn, row.actors):
            return True, False
        # 见闻库对应错条已被归档/取代时，联动排除其底层直写浏览事件，避免已纠偏旧闻通过事件路幽灵复现
        if isinstance(row.metadata, dict) and row.metadata.get("sighting_direct"):
            archived_hit = conn.execute(
                "SELECT 1 FROM topic_seeds WHERE source_event_id = ? AND status = 'archived' LIMIT 1",
                (int(row.id),),
            ).fetchone()
            if archived_hit is not None:
                return True, False
        speech_kind = row.kind
    elif item_type == "record":
        speech_kind = row.record_type
    elif item_type == "anchor":
        return row.status == "void", False
    else:
        return False, False
    same_branch_speech = bool(
        echo_branch and row.branch_id.strip().lower() == echo_branch and speech_kind == "speech"
    )
    if high_confidence_only and same_branch_speech:
        return True, same_branch_speech
    return False, same_branch_speech


def is_strong_candidate(item: _CandidateItem, *, query_term_count: int) -> bool:
    """高置信度强命中判定：有实词重合需余弦达到 0.56，纯跨词语义命中需达到 0.68（阈值与历史版本一致）。

    供高置信预召回的池级过滤与 ``RecallHit.strong_hit`` 标记共用；不依赖任何外部状态，可直接单测。
    """
    if item.cosine_score >= _PURE_SEMANTIC_HIGH_CONF:
        return True
    if item.cosine_score >= _HIGH_CONF_COSINE_SCORE and item.term_hits >= 1:
        return True
    if item.term_hits >= 2:
        return True
    return bool(item.sparse_rank is not None and item.term_hits >= 1 and query_term_count <= 2)


def compute_candidate_score(item: _CandidateItem, *, now_ms: int) -> float:
    """候选最终得分：稀疏/稠密秩做 RRF 融合，叠加实词重合加成与 60 天半衰期的温和时间衰减。

    供排序与 ``RecallHit.score`` 共用同一实现；不依赖任何外部状态，可直接单测。
    """
    rrf = 0.0
    if item.sparse_rank is not None:
        rrf += 1.0 / (_RRF_K + item.sparse_rank + 1)
    if item.dense_rank is not None:
        rrf += 1.0 / (_RRF_K + item.dense_rank + 1)
    if item.term_hits >= 2:
        rrf *= 1.0 + min(0.5, 0.12 * item.term_hits)
    age_days = max(0.0, (now_ms - item.occurred_at_ms) / float(_DAY_MS))
    decay = 1.0 / (1.0 + age_days / _DECAY_HALF_LIFE_DAYS)
    return rrf * decay * item.weight


class HybridRecallService:
    """结合稀疏全文、语义向量、实体关系与原件书库的跨端记忆检索器。"""

    def __init__(
        self,
        db: MaiGODatabase,
        *,
        identity: IdentityService,
        embedding_config: Optional[EmbeddingConfig] = None,
        embedding_client: Optional[EmbeddingClient] = None,
        timezone_offset_hours: int = 8,
        day_rollover_hour: int = 4,
        clock_ms: ClockMs = now_ms,
    ) -> None:
        self._db = db
        self._identity = identity
        self._config = embedding_config or EmbeddingConfig()
        self._tz_offset = timezone_offset_hours
        self._rollover_hour = day_rollover_hour
        self._tz = timezone(timedelta(hours=timezone_offset_hours))
        self._clock_ms = clock_ms
        self._events = ExperienceEventRepo(clock_ms=clock_ms)
        self._chronicle = DailyChronicleRepo(clock_ms=clock_ms)
        self._anchors = PersonaAnchorRepo(clock_ms=clock_ms)
        self._arcs = LifeArcRepo(clock_ms=clock_ms)
        self._embeddings = EmbeddingRepo(clock_ms=clock_ms)
        self._persons = PersonRepo(clock_ms=clock_ms)
        self._episodes = EpisodeRepo(clock_ms=clock_ms)
        self._knowledge = KnowledgeGraphRepo(clock_ms=clock_ms)
        self._schedule = ScheduleRepo(clock_ms=clock_ms)
        self._topics = TopicSeedRepo(clock_ms=clock_ms)

        if embedding_client is not None:
            self._client: Optional[EmbeddingClient] = embedding_client
        elif self._config.base_url.strip() and self._config.model.strip():
            self._client = OpenAIEmbeddingClient(
                base_url=self._config.base_url,
                api_key=self._config.api_key,
                model=self._config.model,
                timeout_ms=self._config.timeout_ms,
            )
        else:
            self._client = None

        self._vector_cache: Dict[str, _ModelVectorIndex] = {}
        self._query_vec_cache: OrderedDict[Tuple[str, str], Tuple[int, List[float]]] = OrderedDict()

    def _get_or_build_vector_index(self, conn: sqlite3.Connection, model_name: str) -> Optional[_ModelVectorIndex]:
        """校验向量表统计指纹，未变化时直接复用内存归一化矩阵，有新写入时全量刷新缓存。"""
        cnt, max_ts = self._embeddings.get_model_stats(conn, model=model_name)
        if cnt <= 0:
            self._vector_cache.pop(model_name, None)
            return None
        cached = self._vector_cache.get(model_name)
        if cached is not None and cached.count == cnt and cached.max_updated_at_ms == max_ts:
            return cached

        rows = self._embeddings.list_by_model(conn, model=model_name, limit=None)
        if not rows:
            self._vector_cache.pop(model_name, None)
            return None

        # 过滤异常维度行（以主维度为准），并预先 L2 归一化，后续查询只需纯点积
        dims = rows[0].dims
        valid_keys: List[Tuple[str, int]] = []
        valid_blobs: List[bytes] = []
        expected_bytes = dims * 4
        for erow in rows:
            if erow.dims == dims and len(erow.vector_blob) == expected_bytes:
                valid_keys.append((erow.item_type, erow.item_id))
                valid_blobs.append(erow.vector_blob)
        if not valid_keys:
            return None

        if np is not None:
            raw_buf = b"".join(valid_blobs)
            mat = np.frombuffer(raw_buf, dtype="<f4").reshape(len(valid_keys), dims).astype(np.float32, copy=True)
            norms = np.linalg.norm(mat, axis=1, keepdims=True)
            norms[norms < 1e-12] = 1.0
            mat /= norms
            index = _ModelVectorIndex(
                count=cnt,
                max_updated_at_ms=max_ts,
                dims=dims,
                keys=valid_keys,
                np_matrix=mat,
            )
        else:
            py_vecs: List[List[float]] = []
            for blob in valid_blobs:
                vec = _unpack_vector(blob)
                norm = math.sqrt(sum(v * v for v in vec))
                py_vecs.append([v / norm for v in vec] if norm > 1e-12 else vec)
            index = _ModelVectorIndex(
                count=cnt,
                max_updated_at_ms=max_ts,
                dims=dims,
                keys=valid_keys,
                py_vectors=py_vecs,
            )

        self._vector_cache[model_name] = index
        return index

    async def _embed_query_cached(
        self,
        query_clean: str,
        now_ms_val: int,
        *,
        timeout_s: Optional[float] = None,
    ) -> Optional[List[float]]:
        """对查询句的语义向量做短时 LRU 缓存，避免相同/重复追问反复等待远端 Embedding RTT。"""
        if self._client is None or not query_clean:
            return None
        cache_key = (self._client.model_name, query_clean)
        cached = self._query_vec_cache.get(cache_key)
        if cached is not None:
            ts_ms, vec = cached
            if now_ms_val - ts_ms <= _QUERY_VEC_CACHE_TTL_MS:
                self._query_vec_cache.move_to_end(cache_key)
                return vec
            self._query_vec_cache.pop(cache_key, None)

        try:
            coro = self._client.embed_texts([query_clean])
            vecs = await asyncio.wait_for(coro, timeout=timeout_s) if timeout_s is not None else await coro
        except asyncio.TimeoutError:
            logger.debug(f"高置信预召回查询向量化超过 {timeout_s}s 预算，自动降级为单机 FTS5 稀疏检索")
            return None
        if not vecs or not vecs[0]:
            return None
        self._query_vec_cache[cache_key] = (now_ms_val, vecs[0])
        while len(self._query_vec_cache) > _QUERY_VEC_CACHE_MAX:
            self._query_vec_cache.popitem(last=False)
        return vecs[0]

    @property
    def mode(self) -> str:
        """返回当前检索模式（hybrid=稀疏+向量融合 / sparse=纯单机稀疏）。"""
        return "hybrid" if self._client is not None and bool(self._client.model_name.strip()) else "sparse"

    def _datetime_tag(self, ts_ms: int) -> str:
        if ts_ms <= 0:
            return ""
        return format_local_datetime(ts_ms, timezone_offset_hours=self._tz_offset)

    def _date_tag(self, ts_ms: int) -> str:
        if ts_ms <= 0:
            return ""
        return datetime.fromtimestamp(ts_ms / 1000.0, tz=self._tz).strftime("%Y-%m-%d")

    async def index_items(self, items: Sequence[Tuple[str, int, str]]) -> int:
        """为一批 ``(item_type, item_id, text)`` 条目按内容指纹幂等补齐语义向量。"""
        if self._client is None or not items:
            return 0
        model_name = self._client.model_name
        clean_items: List[Tuple[str, int, str, str]] = []
        for item_type, item_id, text in items:
            cleaned = text.strip()
            if not cleaned:
                continue
            clean_items.append((item_type, int(item_id), cleaned[:2000], _content_hash(cleaned)))
        if not clean_items:
            return 0

        def _filter_changed(conn: sqlite3.Connection) -> List[Tuple[str, int, str, str]]:
            pending: List[Tuple[str, int, str, str]] = []
            for itype, iid, txt, digest in clean_items:
                if self._embeddings.get_hash(conn, item_type=itype, item_id=iid, model=model_name) != digest:
                    pending.append((itype, iid, txt, digest))
            return pending

        to_embed = await self._db.run(_filter_changed)
        if not to_embed:
            return 0

        # 分批向量化防止单次批量过大触发网关超时
        total_saved = 0
        batch_size = 32
        for idx in range(0, len(to_embed), batch_size):
            chunk = to_embed[idx : idx + batch_size]
            vectors = await self._client.embed_texts([entry[2] for entry in chunk])
            if not vectors or len(vectors) != len(chunk):
                continue

            def _persist(
                conn: sqlite3.Connection,
                sub_chunk: Sequence[Tuple[str, int, str, str]] = chunk,
                sub_vecs: Sequence[List[float]] = vectors,
            ) -> int:
                saved = 0
                for (itype, iid, _txt, digest), vec in zip(sub_chunk, sub_vecs, strict=True):
                    if not vec:
                        continue
                    self._embeddings.upsert(
                        conn,
                        item_type=itype,
                        item_id=iid,
                        model=model_name,
                        dims=len(vec),
                        vector_blob=_pack_vector(vec),
                        content_hash=digest,
                    )
                    saved += 1
                return saved

            total_saved += await self._db.run(_persist)
        return total_saved

    async def recall(
        self,
        query: str = "",
        *,
        days: int = 30,
        limit: int = 5,
        target_visibility: str = "public",
        exclude_branch: Optional[str] = None,
        high_confidence_only: bool = False,
        time_range: Optional[str] = None,
        source: Optional[str] = None,
        reference_time_ms: Optional[int] = None,
        context_scope: str = "",
    ) -> str:
        """执行双通路召回（按日期时间表翻看 / 按主题混合检索）并输出带绝对时间锚点的回想文本。"""
        result = await self.recall_structured(
            query,
            days=days,
            limit=limit,
            target_visibility=target_visibility,
            exclude_branch=exclude_branch,
            high_confidence_only=high_confidence_only,
            time_range=time_range,
            source=source,
            reference_time_ms=reference_time_ms,
            context_scope=context_scope,
        )
        if result.text:
            return result.text
        if high_confidence_only:
            return ""
        clean_q = (query or "").strip()
        clean_tr = (time_range or "").strip()
        src_filter = resolve_source_filter(source)
        src_part = f"（来源：{src_filter.label}）" if src_filter is not None else ""
        now = int(reference_time_ms) if reference_time_ms is not None and reference_time_ms > 0 else int(self._clock_ms())
        if clean_tr:
            win = resolve_time_window(
                clean_tr,
                reference_ms=now,
                day_rollover_hour=self._rollover_hour,
                timezone_offset_hours=self._tz_offset,
            )
            if win is None:
                return f"无法识别时间范围「{clean_tr}」，可传如「昨晚」「昨天」「前天」「2026-12-06」「明天」「下周」「最近一场直播」。"
            if clean_q:
                return f"在「{win.label}」{src_part}里没有找到与「{clean_q}」相关的跨端记录。"
            return f"在「{win.label}」{src_part}里没有找到跨端记录。"
        if int(days) > 0:
            return f"最近 {days} 天{src_part}里没有找到与「{clean_q}」相关的跨端记录。"
        return f"没有找到{src_part}与「{clean_q}」相关的跨端记录。"

    async def recall_structured(
        self,
        query: str = "",
        *,
        days: int = 30,
        limit: int = 5,
        target_visibility: str = "public",
        exclude_branch: Optional[str] = None,
        high_confidence_only: bool = False,
        time_range: Optional[str] = None,
        source: Optional[str] = None,
        reference_time_ms: Optional[int] = None,
        context_scope: str = "",
    ) -> RecallResult:
        """执行双通路检索（时间表按日期直查 + 多源稀疏/向量混合检索）并返回结构化结果。

        执行顺序：
        1. 先按显式 ``time_range`` 或自然语言 ``query`` 抽取绝对时间窗 ``[start_ms, end_ms)`` 与来源筛选 ``source``；
        2. 若命中有明确时间窗且剩余查询属泛指时间表/直播时间/日程查询，直接走时间表直查通路（对齐 WebUI 日程表）；
        3. 否则走多源稀疏 + 语义向量混合检索通路，并在全部候选源上严格应用时间上下界与来源筛选。
        """
        vis_level = normalize_visibility(target_visibility, default="public")
        vis_allowed = allowed_visibilities(vis_level)
        now = int(reference_time_ms) if reference_time_ms is not None and reference_time_ms > 0 else int(self._clock_ms())
        current_day = compute_workday_date(
            now, day_rollover_hour=self._rollover_hour, timezone_offset_hours=self._tz_offset
        ).isoformat()
        cap = max(1, int(limit))
        echo_branch = (exclude_branch or "").strip().lower()
        src_filter = resolve_source_filter(source)

        raw_query = (query or "").strip()
        clean_tr = (time_range or "").strip()
        window: Optional[ResolvedTimeWindow] = None
        effective_query = raw_query
        if clean_tr:
            window = resolve_time_window(
                clean_tr,
                reference_ms=now,
                day_rollover_hour=self._rollover_hour,
                timezone_offset_hours=self._tz_offset,
            )
            if window is None and not raw_query:
                return RecallResult(text="", hits=[], strong_hit=False)
        elif raw_query:
            window, remaining_q = extract_time_window_from_query(
                raw_query,
                reference_ms=now,
                day_rollover_hour=self._rollover_hour,
                timezone_offset_hours=self._tz_offset,
            )
            if window is not None:
                effective_query = remaining_q

        # 通路 1：按日期/时段直查时间表（对应 WebUI 日程表视图：规划 + 直播场次精确起止 + 时段纪要 + 高信号记录）
        if window is not None and (window.last_live_only or is_timetable_overview_query(effective_query)):
            if high_confidence_only and not clean_tr and not has_pre_recall_time_intent(raw_query):
                return RecallResult(text="", hits=[], strong_hit=False)
            return await self._recall_timetable(
                window=window,
                raw_query=raw_query,
                current_day=current_day,
                now_ms_val=now,
                cap=cap,
                vis_level=vis_level,
                vis_allowed=vis_allowed,
                echo_branch=echo_branch,
                high_confidence_only=high_confidence_only,
                src_filter=src_filter,
                context_scope=context_scope,
            )

        if not effective_query:
            return RecallResult(text="", hits=[], strong_hit=False)

        # 通路 2：按主题做稀疏 + 语义向量混合检索，同时叠加精确时间上下界与来源筛选
        if window is not None:
            since_ms = window.start_ms
            until_ms: Optional[int] = window.end_ms
            chronicle_start_day: Optional[str] = window.day_keys[0] if window.day_keys else None
            chronicle_end_day: Optional[str] = window.day_keys[-1] if window.day_keys else None
            chronicle_slots = window.slot_keys
        else:
            since_ms = 0 if int(days) <= 0 else now - int(days) * _DAY_MS
            until_ms = None
            chronicle_start_day = (
                compute_workday_date(
                    since_ms, day_rollover_hour=self._rollover_hour, timezone_offset_hours=self._tz_offset
                ).isoformat()
                if since_ms > 0
                else None
            )
            chronicle_end_day = None
            chronicle_slots = None

        terms = extract_query_terms(effective_query)

        def _sparse_collect(conn: sqlite3.Connection) -> tuple[List[str], Dict[Tuple[str, int], _CandidateItem]]:
            all_ext_ids = [item.external_id for item in self._persons.list_all_identities(conn)]
            cands: Dict[Tuple[str, int], _CandidateItem] = {}
            ep_cache: Dict[int, Optional[EpisodeRow]] = {}

            def _get_ep(eid: Optional[int]) -> Optional[EpisodeRow]:
                if eid is None:
                    return None
                if eid not in ep_cache:
                    ep_cache[eid] = self._episodes.get_episode(conn, eid)
                return ep_cache[eid]

            rank = 0
            include_personal_sources = src_filter is None or (
                not src_filter.schedule_only and not src_filter.sightings_only
            )
            # 1. L0 原件书库（适当扩大稀疏候选池，确保高信噪比档案/名册不被大量碎日志挤出初筛）
            if include_personal_sources:
                for rec in self._episodes.search_records(
                    conn,
                    query=effective_query,
                    since_ms=since_ms,
                    until_ms=until_ms,
                    visibilities=vis_allowed,
                    limit=max(cap * 4, 16),
                ):
                    if src_filter is not None and not src_filter.matches_record(rec):
                        continue
                    excluded, _same_speech = should_exclude_recall_item(
                        conn,
                        self._identity,
                        rec,
                        item_type="record",
                        echo_branch=echo_branch,
                        high_confidence_only=high_confidence_only,
                    )
                    if excluded:
                        continue
                    item = self._format_record(rec, _get_ep(rec.episode_id), all_ext_ids, terms, sparse_rank=rank)
                    cands[item.key] = item
                    rank += 1

                # 2. L0 场次概览（直接回答“哪一场直播”并附精确起止时刻与时长）
                for ep in self._episodes.search_episodes(
                    conn,
                    query=effective_query,
                    since_ms=since_ms,
                    until_ms=until_ms,
                    visibilities=vis_allowed,
                    limit=cap,
                ):
                    if src_filter is not None and not src_filter.matches_episode(ep):
                        continue
                    item = self._format_episode(ep, all_ext_ids, terms, sparse_rank=rank)
                    cands[item.key] = item
                    rank += 1

                # 2.5 日内时段纪要（未指定单一非综合平台时纳入检索，补齐整段经历召回盲区）
                if src_filter is None or src_filter.prefer_episodes:
                    for ch in self._chronicle.search(
                        conn,
                        query=effective_query,
                        target_visibility=vis_level,
                        start_day=chronicle_start_day,
                        end_day=chronicle_end_day,
                        slot_keys=chronicle_slots,
                        limit=cap,
                    ):
                        ch_item = self._format_chronicle(
                            ch,
                            target_visibility=vis_level,
                            current_day=current_day,
                            all_ext_ids=all_ext_ids,
                            terms=terms,
                            sparse_rank=rank,
                        )
                        if ch_item is not None:
                            cands[ch_item.key] = ch_item
                            rank += 1

                # 3. L2 实体关系图谱
                for rel in self._knowledge.search_relations(
                    conn,
                    query=effective_query,
                    since_ms=since_ms,
                    until_ms=until_ms,
                    visibilities=vis_allowed,
                    limit=cap * 2,
                ):
                    if src_filter is not None and not src_filter.matches_relation(rel):
                        continue
                    item = self._format_relation(rel, _get_ep(rel.episode_id), all_ext_ids, terms, sparse_rank=rank)
                    cands[item.key] = item
                    rank += 1

                # 4. 观点与约定 & 持续主线
                for anc in self._anchors.search(conn, query=effective_query, visibilities=vis_allowed, limit=cap * 2):
                    if src_filter is not None and not src_filter.matches_anchor(anc):
                        continue
                    if until_ms is not None and (anc.created_at_ms >= until_ms or anc.updated_at_ms < since_ms):
                        continue
                    excluded, _same_speech = should_exclude_recall_item(
                        conn,
                        self._identity,
                        anc,
                        item_type="anchor",
                        echo_branch=echo_branch,
                        high_confidence_only=high_confidence_only,
                    )
                    if excluded:
                        continue
                    item = self._format_anchor(anc, all_ext_ids, terms, sparse_rank=rank)
                    cands[item.key] = item
                    rank += 1

                for arc in self._arcs.search(conn, query=effective_query, visibilities=vis_allowed, limit=cap):
                    if src_filter is not None and not src_filter.matches_arc(arc):
                        continue
                    if until_ms is not None and (arc.last_event_at_ms < since_ms or arc.created_at_ms >= until_ms):
                        continue
                    item = self._format_arc(
                        arc, target_visibility=vis_level, all_ext_ids=all_ext_ids, terms=terms, sparse_rank=rank
                    )
                    cands[item.key] = item
                    rank += 1

            # 4.2 见闻与待聊话题库（外界资讯、群友近况与跨端见闻；严格执行视角/原群隔离与传闻护栏）
            if src_filter is None or not src_filter.schedule_only:
                for topic in self._topics.search(
                    conn,
                    query=effective_query,
                    visibilities=vis_allowed,
                    target_visibility=vis_level,
                    branch_id=echo_branch,
                    context_scope=context_scope,
                    since_ms=since_ms,
                    until_ms=until_ms,
                    date_start=chronicle_start_day,
                    date_end=chronicle_end_day,
                    limit=cap * 2,
                ):
                    if src_filter is not None and not src_filter.matches_topic(topic):
                        continue
                    item = self._format_topic(
                        topic,
                        current_day=current_day,
                        all_ext_ids=all_ext_ids,
                        terms=terms,
                        sparse_rank=rank,
                    )
                    cands[item.key] = item
                    rank += 1

            # 4.5 远期/近期日程规划（当未限定纯历史过去窗口且未限定只查见闻时参与检索）
            if (src_filter is None or src_filter.schedule_only) and (window is None or window.includes_future):
                sched_hits = self._schedule.search(conn, query=effective_query, visibilities=vis_allowed, limit=cap)
                if sched_hits:
                    sched_excs = self._schedule.list_exceptions(conn, item_ids=[s.id for s in sched_hits])
                    exc_by_item: Dict[int, List[ScheduleExceptionRow]] = {}
                    for exc in sched_excs:
                        exc_by_item.setdefault(exc.item_id, []).append(exc)
                    for srow in sched_hits:
                        item = self._format_schedule(
                            srow,
                            exc_by_item.get(srow.id, ()),
                            current_day=current_day,
                            now_ms_val=now,
                            all_ext_ids=all_ext_ids,
                            terms=terms,
                            sparse_rank=rank,
                        )
                        cands[item.key] = item
                        rank += 1

            # 5. L1 原始事件（空壳互动、遗忘请求、遗忘名单与同端回声规则统一走共用排除函数）
            if include_personal_sources:
                for ev in self._events.search(
                    conn,
                    query=effective_query,
                    since_ms=since_ms,
                    until_ms=until_ms,
                    visibilities=vis_allowed,
                    limit=cap * 2,
                ):
                    if src_filter is not None and not src_filter.matches_event(ev):
                        continue
                    excluded, same_speech = should_exclude_recall_item(
                        conn,
                        self._identity,
                        ev,
                        item_type="event",
                        echo_branch=echo_branch,
                        high_confidence_only=high_confidence_only,
                    )
                    if excluded:
                        continue
                    item = self._format_event(ev, all_ext_ids, terms, sparse_rank=rank, echo_penalty=same_speech)
                    cands[item.key] = item
                    rank += 1

            return all_ext_ids, cands

        all_ext_ids, candidates = await self._db.run(_sparse_collect)

        # 语义向量召回分支：高置信自动预召回限制 0.9s 向量计算预算，超时立即优雅降级为已收集的 FTS5 稀疏命中
        query_vec: Optional[List[float]] = (
            None
            if (src_filter is not None and src_filter.schedule_only)
            else await self._embed_query_cached(
                effective_query,
                now,
                timeout_s=0.9 if high_confidence_only else None,
            )
        )

        cos_floor = _HIGH_CONF_COSINE_SCORE if high_confidence_only else _MIN_COSINE_SCORE
        if query_vec is not None and self._client is not None:
            model_name = self._client.model_name
            q_norm_val = math.sqrt(sum(v * v for v in query_vec))
            q_unit = [v / q_norm_val for v in query_vec] if q_norm_val > 1e-12 else []

            def _dense_collect(
                conn: sqlite3.Connection,
            ) -> List[Tuple[float, Tuple[str, int], Optional[_CandidateItem]]]:
                if not q_unit:
                    return []
                vec_index = self._get_or_build_vector_index(conn, model_name)
                if vec_index is None or vec_index.dims != len(q_unit):
                    return []

                # 叠加严格时间窗或来源过滤时适当放宽向量初筛池，避免目标日期的条目被全库更近条目挤出 top_k
                pool_mult = 12 if (window is not None or src_filter is not None) else 6
                top_k = max(cap * pool_mult, 48 if (window is not None or src_filter is not None) else 24)
                scored: List[Tuple[float, Tuple[str, int]]] = []
                if np is not None and vec_index.np_matrix is not None:
                    # 矩阵点积一次扫描全量万级向量（毫秒级），绝不遗漏较早历史原件
                    q_arr = np.asarray(q_unit, dtype=np.float32)
                    sims = vec_index.np_matrix @ q_arr
                    hit_indices = np.flatnonzero(sims >= cos_floor)
                    if hit_indices.size > 0:
                        hit_sims = sims[hit_indices]
                        if hit_indices.size > top_k:
                            part = np.argpartition(hit_sims, -top_k)[-top_k:]
                            hit_indices = hit_indices[part]
                            hit_sims = hit_sims[part]
                        order = np.argsort(hit_sims)[::-1]
                        for pos in order:
                            idx = int(hit_indices[int(pos)])
                            scored.append((float(hit_sims[int(pos)]), vec_index.keys[idx]))
                elif vec_index.py_vectors is not None:
                    for idx, vec in enumerate(vec_index.py_vectors):
                        sim = sum(x * y for x, y in zip(q_unit, vec, strict=True))
                        if sim >= cos_floor:
                            scored.append((sim, vec_index.keys[idx]))
                    scored.sort(key=lambda item: item[0], reverse=True)
                    scored = scored[:top_k]

                resolved: List[Tuple[float, Tuple[str, int], Optional[_CandidateItem]]] = []
                for sim, (itype, iid) in scored:
                    key = (itype, iid)
                    if key in candidates:
                        resolved.append((sim, key, None))
                        continue
                    item = self._load_dense_item(
                        conn,
                        item_type=itype,
                        item_id=iid,
                        since_ms=since_ms,
                        until_ms=until_ms,
                        vis_allowed=vis_allowed,
                        target_visibility=vis_level,
                        all_ext_ids=all_ext_ids,
                        terms=terms,
                        now_ms_val=now,
                        echo_branch=echo_branch,
                        high_confidence_only=high_confidence_only,
                        src_filter=src_filter,
                        context_scope=context_scope,
                        current_day=current_day,
                        date_start=chronicle_start_day,
                        date_end=chronicle_end_day,
                    )
                    if item is not None:
                        resolved.append((sim, key, item))
                return resolved

            dense_hits = await self._db.run(_dense_collect)
            for dense_idx, (sim, key, extra_item) in enumerate(dense_hits):
                if key in candidates:
                    candidates[key].dense_rank = dense_idx
                    candidates[key].cosine_score = max(candidates[key].cosine_score, sim)
                elif extra_item is not None:
                    extra_item.dense_rank = dense_idx
                    extra_item.cosine_score = sim
                    candidates[key] = extra_item

        if not candidates:
            return RecallResult(text="", hits=[], strong_hit=False)

        pool = list(candidates.values())
        if high_confidence_only:
            pool = [c for c in pool if is_strong_candidate(c, query_term_count=len(terms))]
            if not pool:
                return RecallResult(text="", hits=[], strong_hit=False)

        ranked = sorted(pool, key=lambda c: (compute_candidate_score(c, now_ms=now), c.occurred_at_ms), reverse=True)
        # 按正文前缀去重，避免同一件事既在 L0 档案行又在 L1 事件里重复占坑
        selected: List[RecallHit] = []
        seen_sigs: set[str] = set()
        for cand in ranked:
            sig = cand.raw_text.strip()[:48].lower()
            if sig and sig in seen_sigs:
                continue
            if sig:
                seen_sigs.add(sig)
            selected.append(
                RecallHit(
                    item_type=cand.key[0],
                    item_id=cand.key[1],
                    text=cand.text,
                    score=compute_candidate_score(cand, now_ms=now),
                    occurred_at_ms=cand.occurred_at_ms,
                    strong_hit=is_strong_candidate(cand, query_term_count=len(terms)),
                )
            )
            if len(selected) >= cap:
                break

        any_strong = any(h.strong_hit for h in selected)
        body_text = "\n".join(h.text for h in selected)
        if window is not None or src_filter is not None:
            header_parts: List[str] = []
            if window is not None:
                header_parts.append(window.label)
            if src_filter is not None:
                header_parts.append(f"来源：{src_filter.label}")
            header = f"【已按 {' · '.join(header_parts)} 检索】"
            full_text = f"{header}\n{body_text}"
        else:
            full_text = body_text
        return RecallResult(
            text=full_text,
            hits=selected,
            strong_hit=any_strong,
        )

    async def _recall_timetable(
        self,
        *,
        window: ResolvedTimeWindow,
        raw_query: str,
        current_day: str,
        now_ms_val: int,
        cap: int,
        vis_level: str,
        vis_allowed: Sequence[str],
        echo_branch: str,
        high_confidence_only: bool,
        src_filter: Optional[SourceFilter],
        context_scope: str = "",
    ) -> RecallResult:
        """时间表直查通路（对齐 WebUI 日程表）：按绝对窗口返回规划、直播场次精确起止、分时段纪要与高信号事件。"""
        want_live = (
            window.last_live_only
            or is_live_session_intent(raw_query)
            or (src_filter is not None and src_filter.prefer_episodes)
        )
        want_schedule = is_schedule_intent(raw_query) or (src_filter is not None and src_filter.schedule_only)

        def _op(conn: sqlite3.Connection) -> Tuple[List[str], List[RecallHit]]:
            all_ext_ids = [item.external_id for item in self._persons.list_all_identities(conn)]
            lines: List[str] = []
            hits: List[RecallHit] = []

            # 1. 日程规划（当窗口覆盖今天或未来，或显式查询日程规划时展开）
            if (window.includes_future or want_schedule) and window.day_keys and (
                src_filter is None or src_filter.schedule_only or want_schedule
            ):
                sched_items = self._schedule.list_items(
                    conn, statuses=("planned",), visibilities=vis_allowed, limit=200
                )
                sched_excs = (
                    self._schedule.list_exceptions(conn, item_ids=[s.id for s in sched_items]) if sched_items else []
                )
                occs = expand_schedule_range(
                    sched_items,
                    sched_excs,
                    start_date=window.day_keys[0],
                    end_date=window.day_keys[-1],
                )
                if window.slot_keys is not None:
                    allowed_slots = set(window.slot_keys)
                    occs = [
                        occ
                        for occ in occs
                        if occ.time_mode != "slot" or not occ.slot_key or occ.slot_key in allowed_slots
                    ]
                if occs:
                    for occ in occs[: max(cap, 6)]:
                        d_label = format_cn_date_with_rel(
                            occ.date_key, current_day=current_day, include_weekday=True
                        )
                        t_label = format_time_label(occ.time_mode, occ.slot_key, occ.start_time, occ.end_time)
                        cat_label = SCHEDULE_CATEGORY_LABELS.get(occ.category, occ.category)
                        cert_label = SCHEDULE_CERTAINTY_LABELS.get(occ.certainty, occ.certainty)
                        title = sanitize_for_model(occ.title, all_ext_ids)
                        notes = sanitize_for_model(occ.notes, all_ext_ids)
                        note_part = f"：{notes}" if notes else ""
                        line = f"[日程规划 · {d_label} {t_label} · {cert_label} · {cat_label}] {title}{note_part}"
                        lines.append(line)
                        hits.append(
                            RecallHit(
                                item_type="schedule",
                                item_id=occ.item_id,
                                text=line,
                                score=1.0,
                                occurred_at_ms=now_ms_val,
                                strong_hit=True,
                            )
                        )
                elif window.includes_future or (src_filter is not None and src_filter.schedule_only):
                    empty_sched = (
                        f"[日程规划] {window.label}目前暂未排定具体日程或开播时间"
                        "（未排定的未来时间、开播档期与活动均属尚未确定，被问及时如实说明还没定好，切勿自行定档）。"
                    )
                    lines.append(empty_sched)
                    hits.append(
                        RecallHit(
                            item_type="schedule",
                            item_id=0,
                            text=empty_sched,
                            score=0.95,
                            occurred_at_ms=now_ms_val,
                            strong_hit=True,
                        )
                    )

            # 1.5 外界节点与身边人日期事项（独立于个人排期，显式标明仅系听说/刷到、非麦麦本人行程）
            if (
                window.day_keys
                and not window.last_live_only
                and not (high_confidence_only and want_live)
                and (src_filter is None or not src_filter.schedule_only)
            ):
                dated_sightings = self._topics.list_by_event_date_range(
                    conn,
                    start_date=window.day_keys[0],
                    end_date=window.day_keys[-1],
                    visibilities=vis_allowed,
                    target_visibility=vis_level,
                    branch_id=echo_branch,
                    context_scope=context_scope,
                    strict_scope=True,
                    limit=max(cap, 6),
                )
                for topic in dated_sightings:
                    if src_filter is not None and not src_filter.matches_topic(topic):
                        continue
                    badge = format_sighting_badge(topic, current_day=current_day)
                    hint = format_sighting_perspective_hint(topic)
                    clean_title = sanitize_for_model(topic.title, all_ext_ids)
                    clean_sum = sanitize_for_model(topic.summary, all_ext_ids)
                    body = clean_sum if (not clean_title or clean_title in clean_sum) else f"{clean_title}：{clean_sum}"
                    node_label = "群友近况节点" if topic.scope_type == "peer" else (
                        "外界节点" if topic.scope_type == "world" else "见闻节点"
                    )
                    hint_part = f"（{hint}）" if hint else ""
                    url_part = _format_public_source_url(topic)
                    line = f"[{node_label} · {badge}] {body}{hint_part}{url_part}"
                    lines.append(line)
                    hits.append(
                        RecallHit(
                            item_type="topic",
                            item_id=topic.id,
                            text=line,
                            score=0.92 if topic.epistemic != "rumor" else 0.72,
                            occurred_at_ms=topic.updated_at_ms,
                            strong_hit=True,
                        )
                    )

            # 2. 客观场次记录（直播与非直播游戏游玩分开定性，附精确起止时刻与时长，彻底杜绝“播了多久”口胡）
            matched_episodes: List[EpisodeRow] = []
            live_only_intent = window.last_live_only or (is_live_session_intent(raw_query) and src_filter is None)
            if window.includes_past and (src_filter is None or not src_filter.schedule_only):
                if window.last_live_only:
                    recent_eps = self._episodes.list_recent_episodes(conn, visibilities=vis_allowed, limit=10)
                    filtered = [
                        ep
                        for ep in recent_eps
                        if ep.kind == "live" and (src_filter is None or src_filter.matches_episode(ep))
                    ]
                    substantive = [
                        ep
                        for ep in filtered
                        if ep.overview.strip()
                        or (ep.ended_at_ms is not None and (ep.ended_at_ms - ep.started_at_ms) >= 120_000)
                    ]
                    matched_episodes = (substantive or filtered)[:1]
                else:
                    raw_eps = self._episodes.list_episodes_in_range(
                        conn,
                        start_ms=window.start_ms,
                        end_ms=window.end_ms,
                        visibilities=vis_allowed,
                        limit=max(cap, 6),
                    )
                    filtered = [
                        ep
                        for ep in raw_eps
                        if (not live_only_intent or ep.kind == "live")
                        and (src_filter is None or src_filter.matches_episode(ep))
                    ]
                    substantive = [
                        ep
                        for ep in filtered
                        if ep.overview.strip()
                        or (ep.ended_at_ms is not None and (ep.ended_at_ms - ep.started_at_ms) >= 120_000)
                    ]
                    matched_episodes = (substantive or filtered)[:cap]

                for ep in matched_episodes:
                    span = format_episode_time_span(
                        ep.started_at_ms, ep.ended_at_ms, timezone_offset_hours=self._tz_offset
                    )
                    clean_ov = sanitize_for_model(ep.overview, all_ext_ids)
                    ov_part = f" {clean_ov[:320]}" if clean_ov else ""
                    if ep.kind == "live":
                        clean_title = sanitize_for_model(ep.title or ep.external_episode_id, all_ext_ids)
                        tag = f"直播《{clean_title}》"
                    elif ep.kind == "game":
                        clean_title = (
                            sanitize_for_model(ep.title, all_ext_ids) if ep.title.strip() else branch_label(ep.branch_id)
                        )
                        tag = f"游戏游玩（{clean_title}）"
                    else:
                        clean_title = (
                            sanitize_for_model(ep.title, all_ext_ids) if ep.title.strip() else branch_label(ep.branch_id)
                        )
                        tag = f"场次（{clean_title}）"
                    line = f"[{span} · {tag}]{ov_part}"
                    lines.append(line)
                    hits.append(
                        RecallHit(
                            item_type="episode",
                            item_id=ep.id,
                            text=line,
                            score=1.2,
                            occurred_at_ms=ep.ended_at_ms or ep.started_at_ms,
                            strong_hit=True,
                        )
                    )

            # 自动预召回明确在问直播时间且已经拿到精确场次时，直接收口返回，避免把无关闲聊纪要灌给模型
            if high_confidence_only and want_live and matched_episodes:
                return lines, hits

            # 3. 日内时段纪要（按作息日 + 目标时段精确筛选，不混入非目标时段）
            matched_chronicles = 0
            if (
                window.includes_past
                and window.day_keys
                and not window.last_live_only
                and (src_filter is None or src_filter.prefer_episodes)
            ):
                ch_rows = self._chronicle.list_by_days(
                    conn,
                    day_keys=window.day_keys,
                    slot_keys=window.slot_keys,
                    exclude_carry=True,
                )
                for row in ch_rows[: max(cap, 4)]:
                    ch_item = self._format_chronicle(
                        row,
                        target_visibility=vis_level,
                        current_day=current_day,
                        all_ext_ids=all_ext_ids,
                        terms=[],
                        max_len=280,
                    )
                    if ch_item is None:
                        continue
                    lines.append(ch_item.text)
                    hits.append(
                        RecallHit(
                            item_type="chronicle",
                            item_id=row.id,
                            text=ch_item.text,
                            score=1.05,
                            occurred_at_ms=ch_item.occurred_at_ms,
                            strong_hit=True,
                        )
                    )
                    matched_chronicles += 1

            # 4. 指定了单平台筛选（如 QQ群/Minecraft/B站），或窗口内无场次也无纪要时，补充高信号原始事件
            need_events = (
                window.includes_past
                and not window.last_live_only
                and (src_filter is None or not src_filter.schedule_only)
                and (
                    (src_filter is not None and not src_filter.prefer_episodes)
                    or (not matched_episodes and matched_chronicles == 0)
                )
            )
            if need_events:
                ev_rows = self._events.list_range(
                    conn,
                    start_ms=window.start_ms,
                    end_ms=window.end_ms,
                    visibilities=vis_allowed,
                    limit=max(cap * 6, 40),
                )
                picked_events: List[ExperienceEventRow] = []
                for ev in ev_rows:
                    if src_filter is not None and not src_filter.matches_event(ev):
                        continue
                    excluded, _same_speech = should_exclude_recall_item(
                        conn,
                        self._identity,
                        ev,
                        item_type="event",
                        echo_branch=echo_branch,
                        high_confidence_only=high_confidence_only,
                    )
                    if excluded:
                        continue
                    picked_events.append(ev)
                # 优先保住里程碑/承诺更新，其余按发生时间取最新若干条
                picked_events.sort(
                    key=lambda e: (0 if e.kind in ("milestone", "promise_update") else 1, -e.occurred_at_ms)
                )
                for ev in sorted(picked_events[:cap], key=lambda e: e.occurred_at_ms):
                    ev_item = self._format_event(ev, all_ext_ids, [])
                    lines.append(ev_item.text)
                    hits.append(
                        RecallHit(
                            item_type="event",
                            item_id=ev.id,
                            text=ev_item.text,
                            score=0.9,
                            occurred_at_ms=ev.occurred_at_ms,
                            strong_hit=True,
                        )
                    )

            return lines, hits

        lines, hits = await self._db.run(_op)
        if not lines:
            return RecallResult(text="", hits=[], strong_hit=False)
        src_suffix = f" · 来源：{src_filter.label}" if src_filter is not None else ""
        header = f"【时间表 · {window.label}{src_suffix}】"
        return RecallResult(
            text=f"{header}\n" + "\n".join(lines),
            hits=hits,
            strong_hit=any(h.strong_hit for h in hits),
        )

    def _load_dense_item(
        self,
        conn: sqlite3.Connection,
        *,
        item_type: str,
        item_id: int,
        since_ms: int,
        until_ms: Optional[int],
        vis_allowed: Sequence[str],
        target_visibility: str,
        all_ext_ids: Sequence[str],
        terms: List[str],
        now_ms_val: int,
        echo_branch: str,
        high_confidence_only: bool,
        src_filter: Optional[SourceFilter] = None,
        context_scope: str = "",
        current_day: str = "",
        date_start: Optional[str] = None,
        date_end: Optional[str] = None,
    ) -> Optional[_CandidateItem]:
        del now_ms_val
        if src_filter is not None and src_filter.schedule_only:
            return None
        if item_type == "topic":
            topic = self._topics.get_by_id(conn, item_id)
            if topic is None or topic.status == "archived":
                return None
            if not is_sighting_allowed_for_context(
                topic,
                visibilities=vis_allowed,
                target_visibility=target_visibility,
                branch_id=echo_branch,
                context_scope=context_scope,
                strict_scope=True,
            ):
                return None
            # 只要得知时间或事件日期任一落在目标时间窗内即保留
            in_created = (since_ms <= 0 or topic.created_at_ms >= since_ms) and (
                until_ms is None or topic.created_at_ms < until_ms
            )
            in_event_date = bool(
                topic.event_date
                and date_start
                and date_end
                and topic.event_date <= date_end
                and (topic.event_end_date or topic.event_date) >= date_start
            )
            if (since_ms > 0 or until_ms is not None) and not (in_created or in_event_date):
                return None
            if src_filter is not None and not src_filter.matches_topic(topic):
                return None
            return self._format_topic(
                topic,
                current_day=current_day,
                all_ext_ids=all_ext_ids,
                terms=terms,
            )
        if src_filter is not None and src_filter.sightings_only:
            return None
        if item_type == "record":
            rec = self._episodes.get_record_by_id(conn, item_id)
            if (
                rec is None
                or rec.visibility not in vis_allowed
                or (since_ms > 0 and rec.occurred_at_ms < since_ms)
                or (until_ms is not None and rec.occurred_at_ms >= until_ms)
            ):
                return None
            if src_filter is not None and not src_filter.matches_record(rec):
                return None
            excluded, _same_speech = should_exclude_recall_item(
                conn,
                self._identity,
                rec,
                item_type="record",
                echo_branch=echo_branch,
                high_confidence_only=high_confidence_only,
            )
            if excluded:
                return None
            ep = self._episodes.get_episode(conn, rec.episode_id) if rec.episode_id is not None else None
            return self._format_record(rec, ep, all_ext_ids, terms)
        if item_type == "episode":
            ep = self._episodes.get_episode(conn, item_id)
            if (
                ep is None
                or ep.visibility not in vis_allowed
                or (since_ms > 0 and (ep.ended_at_ms or ep.started_at_ms) < since_ms)
                or (until_ms is not None and ep.started_at_ms >= until_ms)
            ):
                return None
            if src_filter is not None and not src_filter.matches_episode(ep):
                return None
            return self._format_episode(ep, all_ext_ids, terms)
        if item_type == "relation":
            rel = self._knowledge.get_relation_by_id(conn, item_id)
            if (
                rel is None
                or rel.status != "active"
                or rel.visibility not in vis_allowed
                or (since_ms > 0 and rel.occurred_at_ms < since_ms)
                or (until_ms is not None and rel.occurred_at_ms >= until_ms)
            ):
                return None
            if src_filter is not None and not src_filter.matches_relation(rel):
                return None
            ep = self._episodes.get_episode(conn, rel.episode_id) if rel.episode_id is not None else None
            return self._format_relation(rel, ep, all_ext_ids, terms)
        if item_type == "event":
            ev = self._events.get_by_id(conn, item_id)
            if (
                ev is None
                or ev.visibility not in vis_allowed
                or (since_ms > 0 and ev.occurred_at_ms < since_ms)
                or (until_ms is not None and ev.occurred_at_ms >= until_ms)
            ):
                return None
            if src_filter is not None and not src_filter.matches_event(ev):
                return None
            excluded, same_speech = should_exclude_recall_item(
                conn,
                self._identity,
                ev,
                item_type="event",
                echo_branch=echo_branch,
                high_confidence_only=high_confidence_only,
            )
            if excluded:
                return None
            return self._format_event(ev, all_ext_ids, terms, echo_penalty=same_speech)
        if item_type == "anchor":
            anc = self._anchors.get_by_id(conn, item_id)
            if anc is None or anc.visibility not in vis_allowed:
                return None
            if until_ms is not None and (anc.created_at_ms >= until_ms or anc.updated_at_ms < since_ms):
                return None
            if src_filter is not None and not src_filter.matches_anchor(anc):
                return None
            excluded, _same_speech = should_exclude_recall_item(
                conn,
                self._identity,
                anc,
                item_type="anchor",
                echo_branch=echo_branch,
                high_confidence_only=high_confidence_only,
            )
            if excluded:
                return None
            return self._format_anchor(anc, all_ext_ids, terms)
        if item_type == "arc":
            arc = self._arcs.get_by_id(conn, item_id)
            if (
                arc is None
                or arc.visibility not in vis_allowed
                or (since_ms > 0 and arc.last_event_at_ms < since_ms)
                or (until_ms is not None and arc.created_at_ms >= until_ms)
            ):
                return None
            if src_filter is not None and not src_filter.matches_arc(arc):
                return None
            return self._format_arc(arc, target_visibility=target_visibility, all_ext_ids=all_ext_ids, terms=terms)
        return None

    def _format_chronicle(
        self,
        row: DailyChronicleRow,
        *,
        target_visibility: str,
        current_day: str,
        all_ext_ids: Sequence[str],
        terms: List[str],
        sparse_rank: Optional[int] = None,
        max_len: int = 320,
    ) -> Optional[_CandidateItem]:
        level = normalize_visibility(target_visibility, default="public")
        raw_body = row.public_body if level == "public" else (row.group_body if level == "group" else row.body)
        clean_body = sanitize_for_model(raw_body, all_ext_ids).strip()
        if not clean_body:
            return None
        excerpt = _excerpt_around_terms(clean_body, terms, max_len=max_len) if terms else clean_body[:max_len]
        day_label = format_cn_date_with_rel(row.day_key, current_day=current_day)
        slot_label = SLOT_BASE_LABELS.get(row.slot_key, row.slot_key)
        mood_part = f"（状态：{row.mood_tag}）" if row.mood_tag else ""
        prefix = f"[{row.day_key} · {day_label}{slot_label}纪要{mood_part}]"
        return _CandidateItem(
            key=("chronicle", row.id),
            text=f"{prefix} {excerpt}",
            raw_text=excerpt,
            occurred_at_ms=row.sealed_at_ms or row.updated_at_ms,
            weight=1.18,
            sparse_rank=sparse_rank,
            term_hits=count_term_hits(f"{clean_body} {row.unfinished_thread}", terms),
        )

    def _format_record(
        self,
        rec: EpisodeRecordRow,
        ep: Optional[EpisodeRow],
        all_ext_ids: Sequence[str],
        terms: List[str],
        *,
        sparse_rank: Optional[int] = None,
    ) -> _CandidateItem:
        dtag = self._datetime_tag(rec.occurred_at_ms) or self._date_tag(rec.occurred_at_ms)
        if ep and ep.title:
            clean_ep_title = sanitize_for_model(ep.title, all_ext_ids)
            ep_label = f"直播《{clean_ep_title}》" if ep.kind == "live" else f"游戏《{clean_ep_title}》" if ep.kind == "game" else f"场次《{clean_ep_title}》"
        else:
            ep_label = branch_label(rec.branch_id)
        kind_word = _RECORD_TYPE_LABELS.get(rec.record_type, rec.record_type)
        prefix = f"[{dtag} · {ep_label} · {kind_word}]" if dtag else f"[{ep_label} · {kind_word}]"
        clean_title = sanitize_for_model(rec.title, all_ext_ids)
        clean_body = _excerpt_around_terms(sanitize_for_model(rec.content, all_ext_ids), terms, max_len=320)
        head = f"{clean_title}：{clean_body}" if (clean_title and clean_title not in clean_body) else (clean_body or clean_title)
        quote = f" 原话：「{sanitize_for_model(rec.verbatim, all_ext_ids)[:240]}」" if rec.verbatim and rec.verbatim != rec.content else ""
        raw = f"{rec.title} {rec.content} {rec.verbatim}"
        # 按原件类型区分信噪比权重，低价值位置移动与派单受理日志降权，让笔记/名册/场次档案浮到最前
        weight = _RECORD_TYPE_WEIGHTS.get(rec.record_type, 1.0)
        if rec.record_type == "game_event":
            ev_type = str(rec.metadata.get("event_type") or "").strip().lower()
            if not ev_type and ":" in rec.title:
                ev_type = rec.title.split(":", 1)[1].strip().lower()
            if ev_type in _NOISY_GAME_EVENT_TYPES:
                weight = 0.75
        return _CandidateItem(
            key=("record", rec.id),
            text=f"{prefix} {head}{quote}",
            raw_text=clean_body or clean_title,
            occurred_at_ms=rec.occurred_at_ms,
            weight=weight,
            sparse_rank=sparse_rank,
            term_hits=count_term_hits(raw, terms),
        )

    def _format_episode(
        self,
        ep: EpisodeRow,
        all_ext_ids: Sequence[str],
        terms: List[str],
        *,
        sparse_rank: Optional[int] = None,
    ) -> _CandidateItem:
        span = format_episode_time_span(ep.started_at_ms, ep.ended_at_ms, timezone_offset_hours=self._tz_offset)
        if ep.kind == "live":
            clean_title = sanitize_for_model(ep.title or ep.external_episode_id, all_ext_ids)
            tag = f"场次《{clean_title}》"
        elif ep.kind == "game":
            clean_title = sanitize_for_model(ep.title, all_ext_ids) if ep.title.strip() else branch_label(ep.branch_id)
            tag = f"游戏游玩（{clean_title}）"
        else:
            clean_title = sanitize_for_model(ep.title, all_ext_ids) if ep.title.strip() else branch_label(ep.branch_id)
            tag = f"场次（{clean_title}）"
        clean_ov = sanitize_for_model(ep.overview, all_ext_ids)
        prefix = f"[{span} · {tag}]" if span else f"[{tag}]"
        return _CandidateItem(
            key=("episode", ep.id),
            text=f"{prefix} {clean_ov}".strip(),
            raw_text=clean_ov or clean_title,
            occurred_at_ms=ep.ended_at_ms or ep.started_at_ms,
            weight=1.2,
            sparse_rank=sparse_rank,
            term_hits=count_term_hits(f"{ep.title} {ep.overview}", terms),
        )

    def _format_relation(
        self,
        rel: KnowledgeRelationRow,
        ep: Optional[EpisodeRow],
        all_ext_ids: Sequence[str],
        terms: List[str],
        *,
        sparse_rank: Optional[int] = None,
    ) -> _CandidateItem:
        dtag = self._date_tag(rel.occurred_at_ms)
        ep_part = f" · 《{sanitize_for_model(ep.title, all_ext_ids)}》" if (ep and ep.title) else ""
        clean_fact = sanitize_for_model(rel.fact_text, all_ext_ids)
        clean_sub = sanitize_for_model(rel.subject_name, all_ext_ids)
        body = clean_fact if (not clean_sub or clean_sub in clean_fact) else f"{clean_sub}：{clean_fact}"
        prefix = f"[关系·{dtag}{ep_part}]" if dtag else f"[关系{ep_part}]"
        raw = f"{rel.subject_name} {rel.object_name} {rel.object_text} {rel.fact_text} {rel.quote}"
        return _CandidateItem(
            key=("relation", rel.id),
            text=f"{prefix} {body}",
            raw_text=clean_fact,
            occurred_at_ms=rel.occurred_at_ms,
            weight=1.35,
            sparse_rank=sparse_rank,
            term_hits=count_term_hits(raw, terms),
        )

    def _format_anchor(
        self,
        anc: PersonaAnchorRow,
        all_ext_ids: Sequence[str],
        terms: List[str],
        *,
        sparse_rank: Optional[int] = None,
    ) -> _CandidateItem:
        status_map = {
            "closed": "已兑现",
            "void": "已作废",
            "superseded": "已演变",
            "stale": "久远待定",
        }
        status_word = status_map.get(anc.status, "进行中")
        dtag = self._date_tag(anc.updated_at_ms)
        clean_c = sanitize_for_model(anc.content, all_ext_ids)
        date_part = f"·{dtag}" if dtag else ""
        return _CandidateItem(
            key=("anchor", anc.id),
            text=f"[锚点#{anc.id}·{status_word}{date_part}] {clean_c}（出自{branch_label(anc.branch_id)}）",
            raw_text=clean_c,
            occurred_at_ms=anc.updated_at_ms,
            weight=1.1,
            sparse_rank=sparse_rank,
            term_hits=count_term_hits(f"{anc.content} {anc.verbatim} {anc.note}", terms),
        )

    def _format_arc(
        self,
        arc: LifeArcRow,
        *,
        target_visibility: str,
        all_ext_ids: Sequence[str],
        terms: List[str],
        sparse_rank: Optional[int] = None,
    ) -> _CandidateItem:
        raw_body = (arc.public_summary or arc.summary) if target_visibility == "public" else arc.summary
        clean_title = sanitize_for_model(arc.title, all_ext_ids)
        clean_body = sanitize_for_model(raw_body, all_ext_ids)
        return _CandidateItem(
            key=("arc", arc.id),
            text=f"[持续主线·{clean_title}] {clean_body}",
            raw_text=clean_body or clean_title,
            occurred_at_ms=arc.last_event_at_ms,
            weight=1.15,
            sparse_rank=sparse_rank,
            term_hits=count_term_hits(f"{arc.title} {raw_body}", terms),
        )

    def _format_schedule(
        self,
        item: ScheduleItemRow,
        exceptions: Sequence[ScheduleExceptionRow],
        *,
        current_day: str,
        now_ms_val: int,
        all_ext_ids: Sequence[str],
        terms: List[str],
        sparse_rank: Optional[int] = None,
    ) -> _CandidateItem:
        """将命中的未来规划格式化为带下次发生日期的召回项，便于回答远期排期提问。"""
        next_label = next_occurrence_label(item, exceptions, current_day=current_day)
        cat_label = SCHEDULE_CATEGORY_LABELS.get(item.category, item.category)
        cert_label = SCHEDULE_CERTAINTY_LABELS.get(item.certainty, item.certainty)
        clean_title = sanitize_for_model(item.title, all_ext_ids)
        clean_notes = sanitize_for_model(item.notes, all_ext_ids)
        note_part = f"：{clean_notes}" if clean_notes else ""
        return _CandidateItem(
            key=("schedule", item.id),
            text=f"[日程规划·{next_label}·{cert_label}·{cat_label}] {clean_title}{note_part}",
            raw_text=f"{clean_title} {clean_notes}".strip(),
            occurred_at_ms=now_ms_val,
            weight=1.32,
            sparse_rank=sparse_rank,
            term_hits=count_term_hits(f"{item.title} {item.notes}", terms),
        )

    def _format_topic(
        self,
        topic: TopicSeedRow,
        *,
        current_day: str,
        all_ext_ids: Sequence[str],
        terms: List[str],
        sparse_rank: Optional[int] = None,
    ) -> _CandidateItem:
        """将命中的见闻格式化为带视角、信源可信度、事件日期与防串视角边界的召回项。"""
        dtag = self._date_tag(topic.created_at_ms)
        badge = format_sighting_badge(topic, current_day=current_day)
        hint = format_sighting_perspective_hint(topic)
        clean_title = sanitize_for_model(topic.title, all_ext_ids)
        clean_sum = sanitize_for_model(topic.summary, all_ext_ids)
        clean_react = sanitize_for_model(topic.reaction, all_ext_ids)
        body = clean_sum if (not clean_title or clean_title in clean_sum) else f"{clean_title}：{clean_sum}"
        react_part = f"（想法：{clean_react}）" if clean_react else ""
        hint_part = f"【边界：{hint}】" if hint else ""
        url_part = _format_public_source_url(topic)
        prefix = f"[#{topic.id} · {dtag} 得知 · {badge}]" if dtag else f"[#{topic.id} · {badge}]"
        weight = 1.22 if topic.epistemic == "confirmed" else (1.08 if topic.epistemic == "tentative" else 0.85)
        raw = f"{topic.title} {topic.summary} {topic.reaction} {' '.join(topic.tags)} {topic.source_author}"
        return _CandidateItem(
            key=("topic", topic.id),
            text=f"{prefix} {body}{react_part}{hint_part}{url_part}",
            raw_text=clean_sum or clean_title,
            occurred_at_ms=topic.updated_at_ms,
            weight=weight,
            sparse_rank=sparse_rank,
            term_hits=count_term_hits(raw, terms),
        )

    def _format_event(
        self,
        ev: ExperienceEventRow,
        all_ext_ids: Sequence[str],
        terms: List[str],
        *,
        sparse_rank: Optional[int] = None,
        echo_penalty: bool = False,
    ) -> _CandidateItem:
        dtag = self._datetime_tag(ev.occurred_at_ms) or self._date_tag(ev.occurred_at_ms)
        where = describe_visibility_scope(ev.visibility, branch_id=ev.branch_id)
        clean_s = sanitize_for_model(ev.summary, all_ext_ids)
        quote = f" 原话：「{sanitize_for_model(ev.verbatim, all_ext_ids)}」" if ev.verbatim else ""
        weight = 1.0
        if ev.metadata.get("highlight") or ev.metadata.get("session_overview"):
            weight *= 1.25
        if ev.actor_role == "self":
            weight *= 1.15
        if echo_penalty:
            # 刚在本端群聊发出的回复大幅降权，防止“刚刚说不记得”把更早的真实直播经历挤出前列
            weight *= 0.30
        prefix = f"[{dtag} · {where}]" if dtag else f"[经历·{where}]"
        return _CandidateItem(
            key=("event", ev.id),
            text=f"{prefix} {clean_s}{quote}",
            raw_text=clean_s,
            occurred_at_ms=ev.occurred_at_ms,
            weight=weight,
            sparse_rank=sparse_rank,
            term_hits=count_term_hits(f"{ev.summary} {ev.verbatim} {ev.reaction}", terms),
        )
