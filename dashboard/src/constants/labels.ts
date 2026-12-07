/** 名称与状态值的中文叫法（全仓库唯一一份）。
 * 界面文字遵循 CONTEXT.md 术语表；页面名称是暂定的，只允许在这里出现一次，别处一律引用。
 * 映射函数遇到未知值原样返回，不抛错。
 */

// ---- 页面定义 ----

export interface PageDefinition {
  id: string;
  label: string;
}

export const PAGES: PageDefinition[] = [
  { id: "timeline", label: "日程" },
  { id: "anchors", label: "言行" },
  { id: "topics", label: "话题与主线" },
  { id: "persons", label: "人物" },
  { id: "preview", label: "各端读到的" },
  { id: "board", label: "留言板" },
  { id: "monitor", label: "接入" },
  { id: "interactions", label: "往来" },
];

export const FIRST_PAGE_ID = PAGES[0].id;

/** 页面名：按页面 id 取中文叫法，未知 id 原样返回。 */
export function pageLabel(pageId: string): string {
  const found = PAGES.find((p) => p.id === pageId);
  return found ? found.label : pageId;
}

// ---- 观点与约定（persona_anchors.status；anchor_type） ----

const ANCHOR_STATUS_LABELS: Record<string, string> = {
  active: "生效中",
  superseded: "已取代",
  open: "待兑现",
  closed: "已兑现",
  stale: "已过期",
  void: "已作废",
};

export function anchorStatusLabel(status: string): string {
  return ANCHOR_STATUS_LABELS[status] ?? status;
}

const ANCHOR_TYPE_LABELS: Record<string, string> = {
  stance: "观点",
  promise: "约定",
};

export function anchorTypeLabel(anchorType: string): string {
  return ANCHOR_TYPE_LABELS[anchorType] ?? anchorType;
}

// ---- 持续主线（life_arcs.status） ----

const ARC_STATUS_LABELS: Record<string, string> = {
  active: "进行中",
  paused: "已暂停",
  completed: "已完结",
  archived: "已归档",
};

export function arcStatusLabel(status: string): string {
  return ARC_STATUS_LABELS[status] ?? status;
}

// ---- 待聊话题（topic_seeds.status） ----

const TOPIC_STATUS_LABELS: Record<string, string> = {
  active: "进行中",
  archived: "已归档",
  expired: "已过期",
};

export function topicStatusLabel(status: string): string {
  return TOPIC_STATUS_LABELS[status] ?? status;
}

// ---- 日内时间线时段槽位与纪要状态（daily_chronicles.slot_key / status） ----

const SLOT_LABELS: Record<string, string> = {
  yesterday_carry: "昨日摘要",
  morning: "今天上午",
  afternoon: "今天下午",
  evening: "今天晚上",
  late_night: "今天深夜",
};

export function slotLabel(slotKey: string): string {
  return SLOT_LABELS[slotKey] ?? slotKey;
}

const CHRONICLE_STATUS_LABELS: Record<string, string> = {
  sealed: "已封存",
  open: "进行中",
};

export function chronicleStatusLabel(status: string): string {
  return CHRONICLE_STATUS_LABELS[status] ?? status;
}

// ---- 场次（checkout_sessions.kind / 各端接入模式 mode / 在线状态 status） ----

const SESSION_KIND_LABELS: Record<string, string> = {
  live: "直播",
  rehearsal: "彩排",
};

export function sessionKindLabel(kind: string): string {
  return SESSION_KIND_LABELS[kind] ?? kind;
}

const BRANCH_MODE_LABELS: Record<string, string> = {
  streaming: "常驻",
  session: "按场次",
};

export function branchModeLabel(mode: string): string {
  return BRANCH_MODE_LABELS[mode] ?? mode;
}

/** 分支状态四个取值：常驻端心跳写 online/offline，场次端心跳写 live/idle
 * （见 core/sessions.py 的 touch_branch 调用）。 */
const BRANCH_STATUS_LABELS: Record<string, string> = {
  online: "在线",
  offline: "离线",
  live: "正在运行",
  idle: "空闲",
};

export function branchStatusLabel(status: string): string {
  return BRANCH_STATUS_LABELS[status] ?? status;
}

// ---- 场次实时信令（direction / kind / status） ----

/** 信令方向不以直播为中心：接收方是当前活跃场次，游戏宿主按存档运行时也一样。 */
const SIGNAL_DIRECTION_LABELS: Record<string, string> = {
  to_live: "发往运行中的场次",
  from_live: "来自运行中的场次",
};

export function signalDirectionLabel(direction: string): string {
  return SIGNAL_DIRECTION_LABELS[direction] ?? direction;
}

const SIGNAL_KIND_LABELS: Record<string, string> = {
  action: "行动托付",
  idea: "轻量点子",
  note: "备忘",
  post: "主动群发",
};

export function signalKindLabel(kind: string): string {
  return SIGNAL_KIND_LABELS[kind] ?? kind;
}

const SIGNAL_STATUS_LABELS: Record<string, string> = {
  pending: "待处理",
  delivered: "已送达",
  accepted: "已答应去办",
  done: "已完成",
  deferred: "暂缓",
  expired: "已延至下场",
};

export function signalStatusLabel(status: string): string {
  return SIGNAL_STATUS_LABELS[status] ?? status;
}

// ---- 可见范围（visibility） ----

const VISIBILITY_LABELS: Record<string, string> = {
  public: "公开",
  group: "群聊",
  private: "私聊",
};

export function visibilityLabel(visibility: string): string {
  return VISIBILITY_LABELS[visibility] ?? visibility;
}

// ---- 行为角色（actor_role） ----

const ACTOR_ROLE_LABELS: Record<string, string> = {
  self: "本人",
  peer: "别人",
  system: "系统",
};

export function actorRoleLabel(role: string): string {
  return ACTOR_ROLE_LABELS[role] ?? role;
}

// ---- 人物账号的绑定方式（平台账号记录里的 bind_source） ----

const BIND_SOURCE_LABELS: Record<string, string> = {
  manual: "手动登记",
  token: "自助口令",
  candidate_approved: "待审候选确认",
};

export function bindSourceLabel(source: string): string {
  return BIND_SOURCE_LABELS[source] ?? source;
}

// ---- 原件书库的记录种类（episode_records 的 record_type，取值见 schemas.EpisodeRecordIn） ----

const RECORD_TYPE_LABELS: Record<string, string> = {
  game_event: "游戏记录",
  speech: "原话",
  timeline_chunk: "分段实录",
  archive_line: "场次档案",
  work_doc: "存档笔记",
  creature: "生物名册",
  interaction_fact: "互动事实",
};

export function recordTypeLabel(recordType: string): string {
  return RECORD_TYPE_LABELS[recordType] ?? recordType;
}

// ---- 事件种类（experience_events.kind，取值见 schemas.EventIn） ----

const EVENT_KIND_LABELS: Record<string, string> = {
  speech: "发言",
  interaction: "互动",
  browsed: "浏览",
  milestone: "里程碑",
  promise_update: "约定变更",
  forget_request: "遗忘请求",
};

export function eventKindLabel(kind: string): string {
  return EVENT_KIND_LABELS[kind] ?? kind;
}

// ---- 接入端：中文名 ----

/** 端的中文名来自后端登记表（constants/branchLabels.ts，由 App.vue 用
 * /dashboard/branches 的 known_branches 登记）；后端给不出的 `operator` 在前端兜底为"手动"。 */
import { lookupBranchLabel as branchName } from "./branchLabels";
export { branchName };

// ---- 往来记录（interaction_log 的 kind 与 status） ----

const INTERACTION_KIND_LABELS: Record<string, string> = {
  pull: "拉取上下文",
  heartbeat: "心跳",
  events: "上报事件",
  archive: "归档原件",
  knowledge: "写入实体关系",
  topic: "标记话题聊过",
  checkout: "签出",
  checkin: "签入",
  signal: "收发信令",
  board: "贴留言",
  promise: "约定结案",
  recall: "回忆检索",
  mcp: "MCP 工具调用",
  media: "临时图片",
  synthesis: "整理一轮",
  operator: "运营操作",
  other: "其他请求",
};

export function interactionKindLabel(kind: string): string {
  return INTERACTION_KIND_LABELS[kind] ?? kind;
}

const INTERACTION_STATUS_LABELS: Record<string, string> = {
  ok: "成功",
  rejected: "被拒",
  failed: "失败",
};

export function interactionStatusLabel(status: string): string {
  return INTERACTION_STATUS_LABELS[status] ?? status;
}

/** 往来记录里“谁”的叫法。`operator` 是在看板上操作的人，往来页问的是“谁”，所以叫“运营”
 * （时间线页把同一个标识叫“手动”，那是从录入方式说的）。其余照端的中文名。 */
export function interactionBranchName(branchId: string): string {
  if (branchId.trim().toLowerCase() === "operator") return "运营";
  return branchName(branchId);
}

/** 往来记录里“谁”的叫法。branch_id 为空的有两种：整理引擎自己的动作归 MaiGO；
 * 其余是没带端标识的请求（比如没带端标识就被拒的）。 */
export function interactionSourceName(entry: { branch_id: string; kind: string }): string {
  if (entry.branch_id) return interactionBranchName(entry.branch_id);
  return entry.kind === "synthesis" ? "MaiGO 自己" : "未标明是哪个端";
}

// ---- 日程安排（schedule_items / schedule_exceptions） ----

const SCHEDULE_CATEGORY_LABELS: Record<string, string> = {
  live: "直播",
  event: "活动",
  task: "任务",
  rest: "休息",
};

export function scheduleCategoryLabel(category: string): string {
  return SCHEDULE_CATEGORY_LABELS[category] ?? category;
}

const SCHEDULE_CERTAINTY_LABELS: Record<string, string> = {
  confirmed: "已敲定",
  tentative: "暂定",
};

export function scheduleCertaintyLabel(certainty: string): string {
  return SCHEDULE_CERTAINTY_LABELS[certainty] ?? certainty;
}

const SCHEDULE_STATUS_LABELS: Record<string, string> = {
  planned: "计划中",
  done: "已完成",
  cancelled: "已取消",
};

export function scheduleStatusLabel(status: string): string {
  return SCHEDULE_STATUS_LABELS[status] ?? status;
}

const SCHEDULE_RECURRENCE_LABELS: Record<string, string> = {
  none: "一次性",
  daily: "每天",
  weekly: "每周",
  monthly: "每月",
};

export function scheduleRecurrenceLabel(recurrence: string): string {
  return SCHEDULE_RECURRENCE_LABELS[recurrence] ?? recurrence;
}

const ISO_WEEKDAY_SHORT: Record<number, string> = {
  1: "周一",
  2: "周二",
  3: "周三",
  4: "周四",
  5: "周五",
  6: "周六",
  7: "周日",
};

export function scheduleRecurrenceSummary(item: {
  recurrence: string;
  weekdays?: number[];
  month_day?: number | null;
  until_date?: string | null;
}): string {
  let base = scheduleRecurrenceLabel(item.recurrence);
  if (item.recurrence === "weekly" && item.weekdays && item.weekdays.length > 0) {
    base = `每${item.weekdays.map((d) => ISO_WEEKDAY_SHORT[d] ?? String(d)).join("、")}`;
  } else if (item.recurrence === "monthly" && item.month_day) {
    base = `每月 ${item.month_day} 日`;
  }
  if (item.recurrence !== "none" && item.until_date) {
    return `${base}（至 ${item.until_date}）`;
  }
  return base;
}

// ---- 见闻多维语义与兴趣偏好 ----

const SIGHTING_SCOPE_LABELS: Record<string, string> = {
  world: "外界资讯",
  peer: "群友近况",
  self: "本人见闻",
};

export function sightingScopeLabel(scopeType: string): string {
  return SIGHTING_SCOPE_LABELS[scopeType] ?? scopeType;
}

const SIGHTING_EPISTEMIC_LABELS: Record<string, string> = {
  confirmed: "已证实",
  tentative: "待定",
  rumor: "传闻·未证实",
};

export function sightingEpistemicLabel(epistemic: string): string {
  return SIGHTING_EPISTEMIC_LABELS[epistemic] ?? epistemic;
}

const INTEREST_STATUS_LABELS: Record<string, string> = {
  pinned: "运营置顶",
  promoted: "稳定偏好",
  active: "活跃关注",
  emerging: "萌芽中",
  muted: "已屏蔽",
};

export function interestStatusLabel(status: string): string {
  return INTEREST_STATUS_LABELS[status] ?? status;
}

const INTEREST_CATEGORY_LABELS: Record<string, string> = {
  music: "音乐/演出",
  game: "游戏/模组",
  anime: "番剧/二次元",
  tech: "技术/AI",
  vtuber: "虚拟主播",
  life: "生活日常",
  general: "综合",
};

export function interestCategoryLabel(category: string): string {
  return INTEREST_CATEGORY_LABELS[category] ?? category;
}

const PLATFORM_LABELS: Record<string, string> = {
  bilibili: "B站",
  x: "X",
  rss: "订阅源",
  qq: "QQ群",
  live: "直播间",
  minecraft: "Minecraft",
  daily: "日常浏览",
  manual: "手动录入",
};

export function platformLabel(platform: string): string {
  return PLATFORM_LABELS[platform] ?? platform;
}

