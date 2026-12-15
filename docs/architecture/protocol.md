# MaiGO 开放协议与接入规范

本文档描述 MaiGO 对外提供的 HTTP REST、SSE 与 MCP 接口契约、`Amaidesu` 与 `MaiBot` 的边缘适配方式、Web 看板职责，以及集成验收标准。架构设计见[架构总览](overview.md)，术语定义见 [`CONTEXT.md`](../../CONTEXT.md)。

## 1. 传输约定

- 基础协议：HTTP/1.1 JSON REST API（默认监听 `127.0.0.1:8768`）、同端口 Streamable HTTP MCP 入口（`/mcp`）以及 SSE 通知流（`/api/v1/stream/notifications`）。
- 健康检查：`GET /health`（免鉴权）返回 `{"ok": true, "service": "maigo", "schema_version": 7, "synthesizer_mode": "llm|rule", "retrieval_mode": "hybrid|sparse"}`，用于探活与运行模式确认。
- 鉴权：当 `auth_token` 非空时，除 `/health` 与看板静态资源外的所有接口校验 `Authorization: Bearer <token>`。
- 时间与幂等：时间字段统一为 Unix epoch 毫秒整数（`*_ms`）；事件写入支持 `idempotency_key`，服务端按 `(branch_id, idempotency_key)` 幂等去重。
- 分支标识（`branch_id`）：各接入方使用稳定小写标识区分来源（例如 `maibot`、`amaidesu`、`bilibili_ops`、`x_ops`、`rss_collector`）。

## 2. 统一事件格式（`EventIn`）

各分支上报原始事件均使用同一 JSON 结构：

```json
{
  "idempotency_key": "bili-comment-987654",
  "branch_id": "bilibili_ops",
  "occurred_at_ms": 1795488000000,
  "kind": "browsed",
  "actor_role": "self",
  "visibility": "public",
  "context_scope": "bilibili:video:BV1xx411c7mD",
  "actors": [
    {
      "platform": "bilibili",
      "external_id": "20002",
      "display_name": "手工创作者甲"
    }
  ],
  "summary": "观看了粘土手工制作视频并在评论区留言",
  "verbatim": "这个造型细节还原得非常传神！",
  "reaction": "觉得手工过程很有趣，适合直播闲聊时分享",
  "save_id": null,
  "metadata": {
    "source_title": "用粘土制作水生生物摆件"
  }
}
```

关键字段约束：

- `kind`：可选值固定为 `speech`（本人发言或评论）、`interaction`（与他人互动）、`browsed`（浏览见闻）、`milestone`（场次或任务节点）、`promise_update`（约定新增或状态变更）、`forget_request`（遗忘请求）。
- `actor_role`：`self` / `peer` / `system`。仅 `self` 允许作为观点与约定的出处。
- `visibility`：`public` / `group` / `private`；省略时按 `context_scope` 安全回落，未标注的私聊场景默认归为 `private`。
- `save_id`：仅游戏相关事件填写，用于跨宿主对齐同一世界存档进度。

## 3. 标准交换接口

### 3.1 常驻端流式接口（`server/routes/sync.py`）

适用于 `MaiBot`、外部社媒脚本或 RSS 订阅采集器：

1. 上报事件：`POST /api/v1/events`
   接收单条事件或 `{"events": [...]}` 批量结构，幂等落库后返回接收与去重数量，并在后台唤醒整理引擎。
2. 拉取上下文视图：`GET /api/v1/views/context`
   查询参数包含 `branch_id`、`target_visibility`、`save_id`、`active_actors`（逗号分隔的 `platform:external_id`）、`if_brief_etag`、`include_topics`、`topic_limit`。
   返回字段包括：`brief_etag`、`stable_unchanged`、`stable_brief`（命中 `if_brief_etag` 时省略内容以保前缀缓存）、`live_context`（含活跃场次实时近况、行动请求状态，以及提及本端、还没读的留言）、`actor_cards`（在场人物摘要）、`fresh_topics`、`open_promises`、`active_sessions`、`save_brief`、`pending_outbound_signals`（待常驻端外发回执或直播主动群发的实时信令）、`board_messages`（这次响应里读到的未读留言，见 3.4）。
3. 标记话题已使用：`POST /api/v1/topics/{topic_id}/consume`
   请求体 `{"branch_id": "maibot"}`，将该分支追加进 `consumed_branches`。
4. 混合回忆检索：`GET /api/v1/views/recall`
   查询参数为 `query`、`days`（默认 `30`，`0` 表示不限天数）、`limit`、`target_visibility`、`branch_id`（可选，降低同端近期群聊回声权重）、`high_confidence_only`（可选，供自动预召回开启宁缺毋滥强命中门槛）、`include_structured`（可选，返回结构化命中列表与 `strong_hit` 标记），内部与 MCP 工具共用同一检索服务，返回附带日期与来源场次信息的脱敏结果。
5. 原件书库写入：`POST /api/v1/archive/ingest`
   按场次（`episode`）与细粒度证据（`records`，如 `game_event`、`speech`、`timeline_chunk`、`work_doc`、`creature`、`archive_line`）幂等归档到 L0 原件书库并异步建向量索引；分片续传同一场次时可省略完整 `episode` 仅传 `external_episode_id`（顶层或单条记录级）自动绑定既有场次。原件书库不进入日内时间线或稳定背景，仅供按需回忆检索。
6. 实体关系图谱写入：`POST /api/v1/knowledge/ingest`
   批量幂等登记实体节点（`entities`）与关系事实边（`relations`），自动按已绑定账号关联 `person_id` 并跳过遗忘名单账号，同时供跨端人物摘要与按需回忆检索使用。
7. 状态变更订阅：`GET /api/v1/stream/notifications`
   以 SSE 推送 `events_ingested`、`brief_updated`、`presence_updated`、`session_signal`、`signal_updated`、`board_message`、`board_read` 事件与保活注释帧。

### 3.2 场次型签出与签入（`server/routes/sessions.py`）

适用于 `Amaidesu` 等按场次启停的宿主进程：

```mermaid
sequenceDiagram
    autonumber
    participant AMA as "Amaidesu（按需端）"
    participant SW as "MaiGO 中心"
    participant MB as "MaiBot（常驻端）"

    AMA->>SW: POST /api/v1/sessions/checkout（会话签出）
    SW-->>AMA: 返回 stable_brief、open_promises、topic_cards、person_directory、save_brief、board_messages
    loop 场次运行中
        AMA->>SW: POST /api/v1/sessions/{checkout_id}/heartbeat（状态心跳与已聊话题 ID）
        SW-->>MB: 更新跨端在线状态
        opt 需要回查细节
            AMA->>SW: MCP maigo_recall_life(query)
            SW-->>AMA: 返回脱敏检索结果
        end
    end
    AMA->>SW: POST /api/v1/sessions/{checkout_id}/checkin（会话签入）
    SW->>SW: 单事务写入本场事件/约定并触发日内整理封存
    MB->>SW: 刷新上下文视图
    SW-->>MB: 返回最新稳定背景与已更新约定状态
```

1. 会话签出：`POST /api/v1/sessions/checkout`
   提交 `branch_id`、`external_session_id`、`kind`（`live` 或 `rehearsal`）、`visibility`、`title`、`platform`、`room_id`、`segment_title`、`save_id`，返回 `checkout_id` 与整场所需快照；快照里带提及本端的留言 `board_messages`（见 3.4）。可选字段 `phase`（`prelive` 候场倒计时 / `live` 正式直播 / `maintenance` 直播中临时维护，缺省 `live`）、`countdown_ends_at_ms`（候场阶段预计正式开播时刻）与 `stream_url`（观众可访问的直播间地址）会随场次保存并透出给其他端。
2. 会话心跳：`POST /api/v1/sessions/{checkout_id}/heartbeat`
   更新在播状态、当前环节、当前 `save_id`、实时动态快照（`live_activity`）并批量回写本轮选用的 `consumed_seed_ids`；同时按 `last_signal_id` 游标增量返回未送达的 `pending_signals` 作为 SSE 断连兜底；`rehearsal` 彩排场次不向其他分支广播正式开播状态。可选字段 `phase`、`countdown_ends_at_ms`、`stream_url` 用于推进阶段（切到 `live` 时服务端自动清空倒计时）；`external_session_id` 与 `started_at_ms` 供候场转正式开播时把临时签出标识回写为真实场次编号与正式开播时刻。
3. 会话签入：`POST /api/v1/sessions/{checkout_id}/checkin`
   提交本场概览、档案摘要（`archive_lines`）、细粒度原件（`archive_records`）、约定更新（`promises`）、人物互动（`interactions`，支持 `kind` / `fact`）、实体社交事实（`social_facts`）及已聊话题 ID。互动与社交事实进入 L2 实体关系图谱而非 L1 原始事件，避免污染日内时间线；本场尚未完成的 `to_live` 行动请求会在签入时自动转正为待兑现约定（`open promise`）；若 `discarded=true` 仅结束会话而不污染当日时间线（`ignored_rehearsal` 置真）；`rehearsal` 场次未丢弃时与 `live` 走同样的入库路径。入库后立即执行一轮封存整理。
4. 场次双向实时信令（`session_signals`）与临时媒体中转（`/api/v1/media`）：
   - `POST /api/v1/media` / `GET /api/v1/media/{media_id}`：短期跨端图片中转（仅限 JPEG/PNG，单张默认上限 512KB，落盘至独立 `data/media/` 目录，不进 SQLite 主库与稳定背景，后台空闲维护按 TTL 自动过期清理）。留言附图不走这条过期清理，见 3.4。
   - `POST /api/v1/sessions/active/signals` / `POST /api/v1/sessions/{checkout_id}/signals`：常驻端向当前活跃场次投递 `to_live` 行动请求（`kind="action"`，无活跃场次时可自动落为待兑现约定）或轻量点子（`kind="idea"`，不占行动上限、离线不落约定、下播不转正），或直播端投递 `from_live` 主动群发/晒图（支持附带可选 `media_id`）；正式直播签入时会随签入事务自动生成一条 `from_live` 下播小结（`kind="recap"`，拼装场次时长、本场纪要与转正留单，供常驻端发群转述，`sessions.recap_enabled` 可关闭）；写入后立即通过 SSE 广播 `session_signal`。
   - `GET /api/v1/sessions/{checkout_id}/signals`：按 `direction`、`after_id`、`statuses` 增量拉取脱敏信令列表。
   - `PATCH /api/v1/sessions/{checkout_id}/signals/{signal_id}`：推进信令状态（`delivered` / `accepted` / `done` / `deferred` / `expired`）、写入 `reply_note`、附带可选凭证图 `media_id` 或标记 `mark_notified=true`；状态进入 `accepted` / `done` / `deferred` 时通过 SSE 广播 `signal_updated`，`done` 时顺带写入场次实时进展。

### 3.3 MCP 工具接口（`/mcp`）

通过 Streamable HTTP 暴露七个跨端记忆读写与协同工具（供规划器与外部通用 Agent 共用）：

- `maigo_recall_life(query="", time_range=None, source=None, days=30, limit=5, target_visibility="public", branch_id=None, context_scope="")`：双通路混合检索原件书库、实体关系图谱、原始事件、见闻库、日程规划、持续主线与观点约定（`days=0` 表示不限天数）。
- `maigo_lookup_person(platform, external_id, target_visibility="public")`：查询已绑定人物的脱敏档案与跨端共同经历。
- `maigo_resolve_promise(anchor_id, status, evidence="")`：将指定约定标记为 `closed` 或 `void`。
- `maigo_get_context(branch_id, target_visibility="public", include_topics=True, topic_limit=6, active_actors="", context_scope="")`：拉取脱敏的稳定背景、实时动态、兴趣与已屏蔽避坑方向、提及本端的未读留言（读取后自动记为已读）、近期见闻与在场人物摘要。
- `maigo_report_sighting(branch_id, idempotency_key, title, summary, ...)`：将外部平台（B站/X/Telegram 频道/RSS 等）的结构化见闻幂等写入见闻库，自动建立语义向量索引并温和推进非传闻标签的兴趣热度。
- `maigo_report_speech(branch_id, idempotency_key, summary, verbatim, visibility="public", context_scope="", reaction="", actors=[])`：仅在本人真实发出动态或评论后上报带完整原话（`verbatim`）的 `self` 发言事件，供整理引擎归档本人观点与约定。
- `maigo_post_board(branch_id, idempotency_key, to, summary, reaction="", kind="browsed", visibility="public", links=[], media_ids=[])`：在留言板上贴留言提及别的端，支持附带网页链接与已通过 `/api/v1/media` 上传的临时图片编号。

### 3.4 留言板接口（`server/routes/board.py`）

留言板（术语见 [`CONTEXT.md`](../../CONTEXT.md)）让一个端贴一条提及别的端的留言。留言本身是一条原始事件，整理引擎照常归纳；留言板只多记下它提及了谁，以及附带的材料（链接或附图）。

1. 贴留言：`POST /api/v1/board/messages`
   请求体是第 2 节的 `EventIn` 加上两个字段 `to` 与 `materials`：

   ```json
   {
     "idempotency_key": "bili-share-1",
     "branch_id": "bilibili_ops",
     "occurred_at_ms": 1795488000000,
     "kind": "browsed",
     "actor_role": "self",
     "visibility": "public",
     "summary": "刷到了一个简易飞艇教程，下次开播可以试试",
     "reaction": "做法不难，适合直播时边看边搭",
     "to": ["amaidesu", "maibot"],
     "materials": [
       { "kind": "link", "url": "https://example.com/watch/1001", "title": "简易飞艇教程" },
       { "kind": "image", "media_id": "1795488000000-0a1b2c3d4e5f.png" }
     ]
   }
   ```

   - `to`：被提及的端，1 到 8 个，端标识统一写成小写；不能提及自己，同一个端不能提及两次。
   - `materials`：可选，最多 8 条。`link` 带 `url`（只收 `http://` 或 `https://` 地址）与 `title`。`image` 带 `media_id`，指向事先用 `POST /api/v1/media` 上传的临时图片，一条留言最多 3 张。
   - 贴成功后，附图从临时目录挪进旁边的 `board_media/` 目录，长期保存、不按时间清理；图片内容不进 SQLite 主库。
   - 原始事件的入库与 `POST /api/v1/events` 是同一套流程（登记人物互动、更新存档状态与端在线状态、唤醒整理引擎），留言与原始事件在同一个事务里写入。
   - 成功返回 `{"ok": true, "message_id": 12, "event_id": 40, "deduplicated": false}`。`idempotency_key` 与这个端以前贴过的留言重复时，返回那一条并带 `"deduplicated": true`，不改动已经收下的附图。
   - 请求格式不对回 `422`，什么都不写：提及自己、同一个端提及了两次、链接不是网页地址、图片缺 `media_id`、超过三张图等。
   - 业务规则拒绝回 `400`：图片不存在或已过期（整条不贴，已经收下的图片退回临时目录），或 `idempotency_key` 已被一条普通事件占用。`detail` 形如 `"materials[1].media_id：第 2 张图片不存在或已过期，整条留言没有贴上去"`。
2. 已读与未读：没有单独的接口。被提及的端在会话签出（3.2）或拉取上下文视图（3.1）的响应里拿到 `board_messages`：提及它、它还没读的留言，旧的在前，一次最多 8 条。放进响应就算已读，对每个被提及的端各记一次（签出时读的记下是哪一场），这个端以后再签出或拉取不再返回它读过的。只返回这个端的目标场合看得见的留言，私聊场合的留言不进公开或群聊场合的端。

   同一批留言里最多 5 条写进实时动态的文字 `live_context`，只写谁贴的、说了什么、有没有材料，不写链接地址（这段文字会进模型提示词）。所以只读 `live_context`、不读 `board_messages` 的接入端也能看到留言的文字；链接地址和附图要从 `board_messages` 里取。

   `board_messages` 每项的形状：

   ```json
   {
     "id": 12,
     "source_branch": "bilibili_ops",
     "kind": "browsed",
     "summary": "刷到了一个简易飞艇教程，下次开播可以试试",
     "reaction": "做法不难，适合直播时边看边搭",
     "created_at_ms": 1795488000000,
     "materials": [
       { "kind": "link", "url": "https://example.com/watch/1001", "title": "简易飞艇教程", "material_id": null, "mime_type": "" },
       { "kind": "image", "url": "", "title": "", "material_id": 3, "mime_type": "image/png" }
     ]
   }
   ```

   `summary`、`reaction` 与链接的 `title` 已脱敏。链接的 `url` 原样给出：脱敏会把网址里的长数字串当成账号抹掉，链接就打不开了。附图只给 `material_id`，用它调下面第 3 条取回。
3. 取留言附图：`GET /api/v1/board/materials/{material_id}`
   返回图片字节，`Content-Type` 为 `image/jpeg` 或 `image/png`；编号不存在、不是图片或文件已经不在了回 `404`。
4. 通知：贴留言成功后通过通知流广播 `board_message`（`message_id`、`source_branch`、`targets`、`ts_ms`）；某个端读到留言后广播 `board_read`（`target_branch`、`count`、`ts_ms`）。
5. 往来记录：贴留言记成种类 `board`，要点是留言编号和提及了哪些端，重复提交的在末尾写“重复提交”；不带留言正文、链接地址和图片内容。已读不单独记一条，只在签出或拉取上下文那一条的要点后面补“留言 N 条”。取留言附图记在种类 `media` 下。

## 4. 外部项目接入约定

### 4.1 `Amaidesu` 同步模块（`[maigo_sync]`）

在保持 `Amaidesu` 原有四表模型和决策主循环不变的前提下接入：

- 开播签出：将 `stable_brief` 写入规划器背景段，把 `topic_cards` 注入话题池 `TopicDeck`，并将 `person_directory` 缓存在内存中供弹幕和游戏玩家发言零延迟匹配，同时遵循“关联记忆但不在公开场合点破未公开马甲”的提示约束。
- 场中与下播：心跳回写消费过的话题 ID；下播整理完成后调用 `checkin` 回传本场汇总与约定状态。开关关闭或服务离线时直接退回单机流程。

### 4.2 `MaiBot` 适配插件（`MaiBot-MaiGO-Adapter`）

独立插件挂载消息钩子，不侵入 `MaiBot` 主仓库代码：

- 出站采集：在白名单互通群或私聊发送回复后，异步向 `POST /api/v1/events` 上报内容摘要与原话（`group` / `private`）。
- 双层上下文注入：后台定时拉取 `stable_brief` 缓存；在规划器与回复器钩子中将稳定背景置于系统提示词固定位，将 `live_context` 与 `actor_cards` 置于请求尾部动态位，并支持收到正式开播通知后延迟在通知群发言。

### 4.3 外部社媒端与 RSS 订阅采集器

外部 B 站 / X 运营项目发帖前拉取 `GET /api/v1/views/context?branch_id=<id>&target_visibility=public` 对齐近期背景与观点；浏览或发布评论后向 `POST /api/v1/events` 上报 `browsed` 或 `speech` 事件。

仓库在 [`examples/rss_collector/`](../../examples/rss_collector/README.md) 提供了无额外第三方依赖的 RSS 2.0 / Atom 订阅采集示例（仅用标准库与 `httpx`），默认按 `branch_id="rss_collector"` 将新条目以 `kind="browsed"` 上报。

### 4.4 留言板在各接入端的用法

- 贴留言：接入端想对别的端说话时调 `POST /api/v1/board/messages`（见 3.4），把想说的话写成一条原始事件，在 `to` 里提及。要附图片的，先用 `POST /api/v1/media` 上传，再把得到的 `media_id` 放进 `materials`。
- 读留言：被提及的端不需要多发请求。`POST /api/v1/sessions/checkout` 与 `GET /api/v1/views/context` 的响应里多了 `board_messages`；不读这个字段的接入端照常运行，只在实时动态的文字里看得到留言。要用留言里的链接地址或附图，才需要读 `board_messages` 并调 `GET /api/v1/board/materials/{material_id}`。
- 提及只是提醒：留言按它自己的可见范围过滤，做不做由收到的端自己定，MaiGO 不替任何一端决定，也不等回执。

## 5. Web 管理看板、运维接口与 CLI

看板通过 `dashboard/` 构建并托管在服务端根路径下，是运营自用的后台管理面板：始终显示全部内容（含私聊可见范围的记录），当前页签写进网址的 `#` 片段。共八个页面，页面的中文名只在 `dashboard/src/constants/labels.ts` 的 `PAGES` 里定义一次：

1. 今天（`views/TimelineView.vue`）：各端时间图（每个端一行，事件按发生时间画成点，按场次运行的端连已结束的场次一起画）加日内时间线四个时段的纪要与原始记录；可按作息日切换，对进行中的时段立即整理或封存，并导出记录（`GET /api/v1/dashboard/diary/export`）。
   - `GET /api/v1/dashboard/timeline`：可选查询参数 `day_key`（作息日，缺省为当前作息日）、`limit_events`（原始事件条数上限）、`events_for_day`（布尔，缺省 false）。响应恒含 `day_window`（目标作息日的 `{"start_ms", "end_ms"}`，按作息切日小时与时区偏移计算，与日内整理的作息日划分口径一致）；`events_for_day=true` 时 `events` 为该作息日窗口内最新的事件（从新到旧）且 `events_total` 为窗口内事件总数（便于如实展示被上限截断后的全量条数），为 false 时 `events` 保持全局最近事件、`events_total` 为 `null`。`branches` 每项附带接入端中文名 `label`。
   - `GET /api/v1/dashboard/branches`：`branches` 每项附带接入端中文名 `label`；`known_branches` 返回服务端维护的接入端中文名映射表全部条目（`{"branch_id", "label"}`，按定义顺序）；`recent_sessions` 是最近的签出场次（含已结束的），直播场次与游戏场次都在内。
2. 言行（`views/AnchorsView.vue`）：管理本人说过的话里提取出的观点与约定（状态 `active`、`superseded`、`open`、`closed`、`stale`、`void` 及重新激活，`PATCH /api/v1/dashboard/anchors/{id}`）。
3. 话题与主线（`views/TopicsArcsView.vue`）：待聊话题（带各端是否聊过的记录）与持续主线（`GET/POST/PATCH/DELETE /api/v1/dashboard/arcs`）。
4. 人物（`views/PersonsView.vue`）：维护跨端人物档案、手工绑定或签发/核销自助口令、审核疑似同人候选、按可见等级预览模型所见文本以及执行遗忘清除。
5. 各端读到的（`views/PreviewView.vue`）：只读查看某个端在某种可见范围下实际拿到的上下文文字（稳定背景、实时动态、在场人物摘要），数据来自 `GET /api/v1/dashboard/preview-view`，用来核对私聊内容没有进入公开或群聊场合。
6. 留言板（`views/BoardView.vue`）：各端贴在留言板上的留言，按聊天气泡流排（旧的在上、新的在下，打开停在最底部，有新留言自动往下滚），每条写明谁贴的、提及了谁、谁读了、谁还没读；可按贴留言的端、被提及的端、贴留言的时间段筛选，或只看未读的。附图滚到跟前才取回，点缩略图看原图（`GET /api/v1/dashboard/board/materials/{material_id}`）。
   - `GET /api/v1/dashboard/board`：可选查询参数 `source_branch`、`target_branch`、`unread_only`（布尔，缺省 false）、`since_ms` / `until_ms`（按贴留言时间筛，含头不含尾）、`limit`（缺省 50，上限 200）、`before_id`（只取编号比它小的，用来加载更早的留言）。响应为 `{"messages", "now_ms"}`，`messages` 新的在前。看板给运营看全部内容：每条带可见范围、原话、对应的原始事件编号 `event_id`，以及每个被提及的端 `targets`（`target_branch`、读的时间 `read_at_ms`、读的时候是哪一场 `checkout_id`）。
   - 新留言贴上来、某个端读到留言后，通过通知流的 `board_message` 与 `board_read` 更新这一页。
7. 接入（`views/monitor/`）：运行中的场次及其信令、各端在线状态与近期场次、三层记忆库规模与最近入库场次（`GET /api/v1/dashboard/status`），以及调试工具（`POST /api/v1/dashboard/simulate-event` 投递测试事件、立即整理、`POST /api/v1/dashboard/backup` 触发在线热备份、填写访问令牌）。
8. 往来（`views/InteractionsView.vue`）：按时间查看各接入端、运营与 MaiGO 之间的每一次往来——哪个端、几点、做了什么、结果怎样，用来排障（直播时没带上群里的约定、某个端好像不动了、MaiGO 刚才在干什么）。同一种类的连续往来折成一行，旁边是各端概况，另有把这些往来演一遍的动画回放。
   - 记录从结构版本 6 起写进只追加的 `interaction_log` 表，不设保留期。服务在最外层按接口决定一次请求记不记：各接入端接口与看板的写操作都记，并带上状态码与耗时；各接口再补一句要点（入库几条、稳定背景有没有变），MCP 工具调用和整理引擎的每一轮各在自己的代码处记。只记数量、编号和结果，不记上报的原文、提示词、检索词、账号、图片内容与口令；请求被拒时只记哪个字段、什么原因。看板的读请求不记，免得这一页自己查记录又产生新记录。各接入端不需要为此改动。
   - `GET /api/v1/dashboard/interactions`：可选查询参数 `since_ms`、`until_ms`（缺省为最近一小时）、`branch_id`、`kind`、`status`（逗号分隔多个）、`limit`（缺省 300，上限 1000）、`before_id`（只取编号比它小的，用来加载更早的往来）。响应为 `{"items", "total", "has_more"}`，`items` 新的在前。
   - `GET /api/v1/dashboard/interactions/summary`：可选 `since_ms`、`until_ms`、`last_ms`（“最近多长一段时间”的毫秒数，按服务端当前时间算；显式给了起止就不看它）。响应带实际生效的起止 `since_ms` / `until_ms` 与服务端当前时间 `now_ms`（看板先取概览、再用同一段起止取列表，刚产生的往来才不会落在窗口外），以及这段时间的总数 `total`、按种类与按结果的计数 `by_kind` / `by_status`、各端计数 `branches`、整理引擎自己的动作 `maigo`，以及当前作息日的起止 `today_window`。
   - 新往来写入后通过通知流广播 `interaction_logged`。

顶栏提供快捷录入（`POST /api/v1/dashboard/quick-note`）。页面数据靠订阅 `GET /api/v1/stream/notifications` 的通知流更新，不做定时轮询。

命令行工具（`uv run maigo ...`）支持四个子命令：

- `serve [--config ...] [--host ...] [--port ...]`：启动 HTTP、MCP 与看板服务（默认子命令）。
- `doctor [--config ...]`：输出 SQLite 完整性、表完整度、子系统模式与备份数量 JSON 报告。
- `backup [--config ...] [--out ...]`：执行一次 `VACUUM INTO` 一致性热备份并清理超期文件。
- `export-diary [--config ...] [--day YYYY-MM-DD] [--days N] [--visibility public|group|private]`：导出脱敏 Markdown 记录。

## 6. 集成验收标准

1. 存储与整理：SQLite WAL 与 FTS5 表及迁移脚本完整覆盖全部核心表；规则与可注入 LLM 整理路径均遵守非 `self` 不生成观点/约定的限制；无新封存段落时 `stable_brief` 字节一致。
2. 接口与权限：全部同步接口、签出/签入接口、留言板接口、看板运维接口与 `/mcp` 具备幂等、越权拦截、`visibility` 隔离及账号脱敏测试保障；往来记录的任何字段都不含上报原文、检索词与账号。
3. 看板构建：八个页面完成开发并可通过 `vue-tsc`、`vite build` 与静态资源托管测试。
4. 跨端闭环：自动化跨进程联调验证“社媒浏览事件 → QQ 群聊识别与立约 → 直播签出加载上下文与在场人物摘要 → 下播签入时同步关闭 → QQ 群聊回读更新”完整通路，且服务离线时各端正常运行。
