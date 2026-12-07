/** “待处理”事项：从现有接口的数据推算三类事项，供顶栏数字与“今天”页面板使用。
 *
 * 1. 还没人看过的待兑现约定——“看过”记在浏览器本地（localStorage 存条目 id）。
 *    不限定“今天新记下”：前端不知道作息日 04:00 的切日时刻，按日历日近似没有意义。
 * 2. 疑似同人待审候选（GET /dashboard/persons 里的 candidates，status="pending"）。
 * 3. 24 小时内过期、未归档的待聊话题（expires_at_ms 在 24 小时内且状态为进行中；
 *    话题默认存活期就是 3 天，用 3 天当窗口会让提醒永远在响）。
 *
 * 数据状态放在模块级单例上：App.vue 顶栏与“今天”页共享同一份数据、同一次取数和
 * 同一个事件订阅，避免每来一个通知就发多轮请求。
 */
import { computed, ref, type Ref } from "vue";
import { listAnchors, listPersons, listTopics } from "../api/endpoints";
import type { IdentityCandidate, PersonaAnchor, TopicSeed } from "../api/types";
import { useServerEvents, type ServerEventType } from "./useServerEvents";

/** “看过待兑现约定”的本地存储键，值是已展示过的条目 id 列表。 */
const SEEN_PROMISES_KEY = "maigo_seen_open_promises";

/** 待聊话题的临期窗口：24 小时（毫秒）。 */
const TOPIC_EXPIRY_WINDOW_MS = 24 * 60 * 60 * 1000;

export interface PendingPromises {
  kind: "promises";
  items: PersonaAnchor[];
}

export interface PendingCandidates {
  kind: "candidates";
  items: IdentityCandidate[];
}

export interface PendingTopics {
  kind: "topics";
  items: TopicSeed[];
}

export type PendingGroup = PendingPromises | PendingCandidates | PendingTopics;

export interface UsePendingItemsOptions {
  /** 是否在调用时自动拉取并订阅实时事件；外壳未通过鉴权探测前传 false，避免产生无效 401 请求。 */
  autoStart?: boolean;
}

export interface UsePendingItemsReturn {
  /** 三类事项的总条数，顶栏的小黄点数字用这个。 */
  total: Ref<number>;
  /** 分好组的三类事项列表。 */
  groups: Ref<PendingGroup[]>;
  /** 启动初次拉取与事件订阅（幂等）。 */
  start: () => void;
  /** 停止订阅并清空缓存（会话重新锁回登录闸门时调用）。 */
  stop: () => void;
  /** 手动刷新（初次加载会自动执行；一般不需要直接调用）。 */
  refresh: () => Promise<void>;
  /** 把一组待兑现约定标记为“已在页面上展示过”，不再计入待处理。 */
  markPromisesSeen: (anchorIds: number[]) => void;
  /** “把待处理面板指给用户看”的请求序号：顶栏的小黄点被点时加一，
   *  “今天”页的待处理面板收到后把自己滚进视野并亮一下。 */
  ping: Ref<number>;
  /** 发一次“把待处理面板指给用户看”的请求。 */
  requestPing: () => void;
}

/** 从 localStorage 读“已看过”的约定 id 集合；本地存储损坏时按空集合处理。 */
function readSeenPromiseIds(): Set<number> {
  try {
    const raw = window.localStorage.getItem(SEEN_PROMISES_KEY);
    if (!raw) return new Set();
    const parsed = JSON.parse(raw) as unknown;
    if (!Array.isArray(parsed)) return new Set();
    return new Set(parsed.filter((v): v is number => typeof v === "number"));
  } catch {
    return new Set();
  }
}

function writeSeenPromiseIds(ids: Set<number>): void {
  window.localStorage.setItem(SEEN_PROMISES_KEY, JSON.stringify([...ids]));
}

// ---- 模块级单例状态：多处调用共享同一份数据 ----

const singletonGroups = ref<PendingGroup[]>([]);
const singletonTotal = computed(() => singletonGroups.value.reduce((sum, g) => sum + g.items.length, 0));
/** “把待处理面板指给用户看”的请求序号；只增不减，谁点的都算。 */
const singletonPing = ref(0);

let refreshInFlight: Promise<void> | null = null;
let initialized = false;
let unsubscribeEvents: (() => void) | null = null;

async function refreshSingleton(): Promise<void> {
  // 进行中就复用同一次取数，避免并发重复请求。
  if (refreshInFlight) return refreshInFlight;
  refreshInFlight = (async () => {
    // 三类数据来自三个接口，各自失败时该类按空处理，不拖垮其余两类。
    const seenIds = readSeenPromiseIds();
    const newGroups: PendingGroup[] = [];

    const [anchorsRes, personsRes, topicsRes] = await Promise.allSettled([
      listAnchors({ anchor_type: "promise" }),
      listPersons(),
      listTopics("active"),
    ]);

    if (anchorsRes.status === "fulfilled") {
      const items = anchorsRes.value.items.filter((a) => a.status === "open" && !seenIds.has(a.id));
      newGroups.push({ kind: "promises", items });
    } else {
      console.error("[usePendingItems] 拉取观点与约定失败", anchorsRes.reason);
    }

    if (personsRes.status === "fulfilled") {
      const items = personsRes.value.candidates.filter((c) => c.status === "pending");
      newGroups.push({ kind: "candidates", items });
    } else {
      console.error("[usePendingItems] 拉取人物候选失败", personsRes.reason);
    }

    if (topicsRes.status === "fulfilled") {
      const nowMs = Date.now();
      const items = topicsRes.value.items.filter(
        (t) =>
          t.status === "active" && t.expires_at_ms > nowMs && t.expires_at_ms - nowMs <= TOPIC_EXPIRY_WINDOW_MS,
      );
      newGroups.push({ kind: "topics", items });
    } else {
      console.error("[usePendingItems] 拉取待聊话题失败", topicsRes.reason);
    }

    singletonGroups.value = newGroups;
  })();
  try {
    await refreshInFlight;
  } finally {
    refreshInFlight = null;
  }
}

function ensureStarted(): void {
  if (initialized) return;
  initialized = true;
  void refreshSingleton();
  const { onServerEvent } = useServerEvents();
  // 整理或约定变更（brief_updated）与新事件入库（events_ingested）都可能产生
  // 新的候选、话题和约定，两种事件都要刷新。
  const eventTypes: ServerEventType[] = ["brief_updated", "events_ingested"];
  const unsubscribers = eventTypes.map((eventType) => onServerEvent(eventType, () => void refreshSingleton()));
  unsubscribeEvents = () => {
    for (const off of unsubscribers) off();
  };
}

function stopSingleton(): void {
  unsubscribeEvents?.();
  unsubscribeEvents = null;
  initialized = false;
  singletonGroups.value = [];
}

export function usePendingItems(options: UsePendingItemsOptions = {}): UsePendingItemsReturn {
  if (options.autoStart !== false) {
    ensureStarted();
  }

  function markPromisesSeen(anchorIds: number[]): void {
    if (anchorIds.length === 0) return;
    const seen = readSeenPromiseIds();
    for (const id of anchorIds) seen.add(id);
    writeSeenPromiseIds(seen);
    void refreshSingleton();
  }

  return {
    total: singletonTotal,
    groups: singletonGroups,
    start: ensureStarted,
    stop: stopSingleton,
    refresh: refreshSingleton,
    markPromisesSeen,
    ping: singletonPing,
    requestPing: () => {
      singletonPing.value += 1;
    },
  };
}

/** 供测试或极端场景整体复位单例（常规页面代码不要调用）。 */
export function resetPendingItemsForTest(): void {
  stopSingleton();
  singletonPing.value = 0;
}
