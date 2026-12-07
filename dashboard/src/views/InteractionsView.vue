<template>
  <div class="page">
    <div class="page-head">
      <div>
        <h1 v-scramble>往来</h1>
        <p>各个端和 MaiGO 之间的每一次往来，连同你在看板上做的操作：谁、几点、做了什么、结果怎样。出了问题，在这里按时间查。</p>
      </div>
      <div class="page-head-right">
        <div class="seg" v-slide-indicator="{ variant: 'pill' }">
          <button type="button" :class="{ on: timeRange === 'fifteen' }" @click="timeRange = 'fifteen'">最近 15 分钟</button>
          <button type="button" :class="{ on: timeRange === 'hour' }" @click="timeRange = 'hour'">最近 1 小时</button>
          <button type="button" :class="{ on: timeRange === 'today' }" @click="timeRange = 'today'">今天</button>
        </div>
        <button class="btn" type="button" :class="{ 'btn-ink': problemsOnly }" @click="problemsOnly = !problemsOnly">
          只看被拒和失败
        </button>
        <div class="seg" v-slide-indicator="{ variant: 'pill' }">
          <button type="button" :class="{ on: viewMode === 'list' }" @click="viewMode = 'list'">列表</button>
          <button type="button" :class="{ on: viewMode === 'replay' }" @click="viewMode = 'replay'">动画</button>
        </div>
      </div>
    </div>

    <div v-if="loadError" class="load-error">
      <span>没能取到往来的数据：{{ loadError }}</span>
      <button class="btn" type="button" @click="fullReload">重试</button>
    </div>

    <template v-else-if="summary">
      <!-- 种类筛选：全部加这段时间里出现过的种类，各带次数，选中胶囊由弹簧驱动滑动 -->
      <div class="kind-row" v-slide-indicator="{ variant: 'pill', selector: '.kchip.on', radius: 4 }">
        <button class="tag kchip" type="button" :class="{ on: kindFilter === '' }" @click="kindFilter = ''">
          全部 {{ summary.total }}
        </button>
        <button
          v-for="chip in kindChips"
          :key="chip.kind"
          class="tag kchip"
          type="button"
          :class="{ on: kindFilter === chip.kind }"
          @click="kindFilter = chip.kind"
        >
          {{ chip.label }} {{ chip.count }}
        </button>
      </div>

      <!-- 列表与动画视图用无阻塞弹簧横向切换，连续切换随时可打断。 -->
      <SpringSwap axis="x" :direction="viewMode === 'replay' ? 1 : -1" :distance="32">
        <div v-if="viewMode === 'list'" key="mode-list" class="log-grid">
          <InteractionList
            :entries="entries"
            :total="listTotal"
            :has-more="hasMore"
            :loading-more="loadingMore"
            :older-error="olderError"
            :has-new-pending="hasNewPending"
            :expanded-keys="expandedKeys"
            @load-more="loadOlder"
            @refresh="fullReload"
            @toggle-expand="toggleExpand"
          />
          <BranchSummaryPanel
            :summary="summary"
            :range-label="rangeLabel"
            :selected-branch="selectedBranch"
            :maigo-selected="maigoSelected"
            @select="toggleBranch"
          />
        </div>

        <div v-else key="mode-replay">
          <section v-if="replayError" class="panel">
            <p class="replay-error">没能取到回放的数据：{{ replayError }}</p>
          </section>
          <section v-else-if="replayLoading" class="panel">
            <p class="muted">正在读取回放的数据…</p>
          </section>
          <ReplayPanel
            v-else
            :entries="replayEntries"
            :since-ms="replayRange.since_ms"
            :until-ms="replayRange.until_ms"
            :total="replayTotal"
            :active="viewMode === 'replay' && pageActive"
          />
        </div>
      </SpringSwap>
    </template>

    <!-- 读取中先摆一块和列表同形的灰块，数据回来时整块淡入。 -->
    <Transition v-else name="fade">
      <div key="loading" class="skeleton sk-list" aria-hidden="true"></div>
    </Transition>
  </div>
</template>

<script setup lang="ts">
/** “往来”页：各端与 MaiGO 之间的往来按时间列表，加各端概况与动画回放。
 * 数据来自往来概览与列表两个接口；更新靠实时通知流（interaction_logged），
 * 页面被 keep-alive 保活，不在前台时不刷新也不发请求，回到前台补一次。 */
import { computed, onActivated, onDeactivated, onMounted, onUnmounted, ref, watch } from "vue";
import { getInteractionsSummary, listInteractions } from "../api/endpoints";
import type {
  InteractionEntry,
  InteractionsQuery,
  InteractionsSummaryRange,
  InteractionsSummaryResponse,
  InteractionsTimeRange,
} from "../api/types";
import { interactionKindLabel } from "../constants/labels";
import { useServerEvents } from "../composables/useServerEvents";
import InteractionList from "./interactions/InteractionList.vue";
import BranchSummaryPanel from "./interactions/BranchSummaryPanel.vue";
import ReplayPanel from "./interactions/ReplayPanel.vue";
import SpringSwap from "../components/SpringSwap.vue";

/** 每页取多少条往来，与接口默认值一致。 */
const PAGE_SIZE = 300;
/** 动画回放一次最多取多少条往来。 */
const REPLAY_LIMIT = 1000;

/** 时间范围的三个选项。“最近 N 分钟”的起止由服务端按它自己的当前时间算（last_ms），
 * 不用浏览器的时间去减；“今天”从当前作息日的起点到现在。 */
type TimeRange = "fifteen" | "hour" | "today";

const RANGE_LABELS: Record<TimeRange, string> = {
  fifteen: "最近 15 分钟",
  hour: "最近 1 小时",
  today: "今天",
};

// ---- 页面筛选状态 ----

const timeRange = ref<TimeRange>("hour");
const problemsOnly = ref<boolean>(false);
const viewMode = ref<"list" | "replay">("list");
/** 选中的往来种类；空串是“全部”。 */
const kindFilter = ref<string>("");
/** 列表限定到的端；null 是不限。 */
const selectedBranch = ref<string | null>(null);

// ---- 数据状态 ----

const summary = ref<InteractionsSummaryResponse | null>(null);
const entries = ref<InteractionEntry[]>([]);
const listTotal = ref<number>(0);
const hasMore = ref<boolean>(false);
const loadError = ref<string>("");
/** 加载更早的一页失败时的原因；只显示在按钮旁，不打断已经显示的列表。 */
const olderError = ref<string>("");

/** 加载过更早的一页、以及有没有展开着的行：两者任一成立就不自动刷新。 */
const loadedOlder = ref<boolean>(false);
const expandedKeys = ref<Set<number>>(new Set());
const loadingMore = ref<boolean>(false);
/** 收到新往来通知但没自动刷新时置真，列表头显示手动刷新按钮。 */
const hasNewPending = ref<boolean>(false);

/** 取数的序号。筛选快速切换时，晚回来的旧请求会被作废，不去覆盖新结果。 */
let reloadSeq = 0;
/** 最近一次取到第一页时实际生效的时间范围（概览接口原样带回的）。
 * 加载更早的一页和动画回放都用它，两页的窗口才对得上；还没取到时为 null。 */
const listRange = ref<Required<InteractionsTimeRange> | null>(null);

/** 当前时间范围对应的概览参数。 */
function buildSummaryRange(): InteractionsSummaryRange {
  if (timeRange.value === "fifteen") return { last_ms: 15 * 60_000 };
  if (timeRange.value === "hour") return { last_ms: 60 * 60_000 };
  // “今天”的起点是当前作息日的起点，终点由服务端取它的当前时间；
  // 作息日起止来自上一次概览响应，第一次取数时还没有，先不指定范围。
  const dayStart = summary.value?.today_window.start_ms;
  return dayStart !== undefined ? { since_ms: dayStart } : {};
}

/** 组装列表查询的筛选参数；时间范围用概览接口实际生效的那一段。 */
function buildListQuery(range: InteractionsTimeRange): InteractionsQuery {
  return {
    ...range,
    branch_id: selectedBranch.value || undefined,
    kind: kindFilter.value || undefined,
    status: problemsOnly.value ? "rejected,failed" : undefined,
    limit: PAGE_SIZE,
  };
}

// ---- 取数 ----

/** 重新取概览和列表的第一页：筛选变化、实时通知和手动刷新都走这里。 */
async function reloadAll(): Promise<void> {
  const seq = ++reloadSeq;
  loadError.value = "";
  olderError.value = "";
  try {
    // 概览先回来：它按服务端的当前时间定下这段范围，列表跟着用同一段，
    // 刚产生的往来才不会因为页面上记着旧的时间而落在窗口外。
    const summaryRes = await getInteractionsSummary(buildSummaryRange());
    if (seq !== reloadSeq) return;
    summary.value = summaryRes;
    const range: Required<InteractionsTimeRange> = { since_ms: summaryRes.since_ms, until_ms: summaryRes.until_ms };
    const listRes = await listInteractions(buildListQuery(range));
    if (seq !== reloadSeq) return;
    entries.value = listRes.items;
    listTotal.value = listRes.total;
    hasMore.value = listRes.has_more;
    listRange.value = range;
  } catch (error) {
    if (seq !== reloadSeq) return;
    console.error("[往来] 读取数据失败", error);
    loadError.value = error instanceof Error ? error.message : String(error);
  }
}

/** 手动刷新（重试按钮、“有新往来”按钮）：放弃加载过的旧页，回到只看第一页。 */
function fullReload(): Promise<void> {
  loadedOlder.value = false;
  expandedKeys.value = new Set();
  hasNewPending.value = false;
  return reloadAll();
}

/** 加载更早的一页并接到列表后面。新页第一条如果能和已有的最后一行并成一组，
 * 折叠计算会自动并进去。 */
async function loadOlder(): Promise<void> {
  const oldest = entries.value[entries.value.length - 1];
  const range = listRange.value;
  if (!oldest || !range || loadingMore.value) return;
  const seq = reloadSeq;
  loadingMore.value = true;
  olderError.value = "";
  try {
    const res = await listInteractions({ ...buildListQuery(range), before_id: oldest.id });
    // 取这一页的途中列表被重新取过，这一页已经不属于当前的筛选，丢弃
    if (seq !== reloadSeq) return;
    entries.value = [...entries.value, ...res.items];
    hasMore.value = res.has_more;
    loadedOlder.value = true;
  } catch (error) {
    if (seq !== reloadSeq) return;
    console.error("[往来] 加载更早的往来失败", error);
    olderError.value = error instanceof Error ? error.message : String(error);
  } finally {
    loadingMore.value = false;
  }
}

// ---- 筛选变化：翻页与展开状态作废，重新取第一页；正在看动画时回放的数据也重取 ----

watch([timeRange, problemsOnly, kindFilter, selectedBranch], async () => {
  loadedOlder.value = false;
  expandedKeys.value = new Set();
  hasNewPending.value = false;
  await reloadAll();
  if (viewMode.value === "replay") void loadReplay();
});

function toggleExpand(key: number): void {
  const next = new Set(expandedKeys.value);
  if (next.has(key)) next.delete(key);
  else next.add(key);
  expandedKeys.value = next;
}

/** 点概况卡片：普通端把列表限定到这个端，再点一次取消；“MaiGO 自己”等于只看“整理一轮”这种往来，
 * 因为整理引擎的动作在记录里不带端标识，按种类筛才筛得出来。 */
function toggleBranch(branchId: string): void {
  if (branchId === "") {
    kindFilter.value = kindFilter.value === "synthesis" ? "" : "synthesis";
    return;
  }
  selectedBranch.value = selectedBranch.value === branchId ? null : branchId;
}

// ---- 种类筛选与各端概况的数据 ----

const kindChips = computed<Array<{ kind: string; label: string; count: number }>>(() => {
  const data = summary.value;
  if (!data) return [];
  return Object.entries(data.by_kind)
    .map(([kind, count]) => ({ kind, count, label: interactionKindLabel(kind) }))
    .sort((a, b) => b.count - a.count);
});

const rangeLabel = computed<string>(() => RANGE_LABELS[timeRange.value]);

/** “MaiGO 自己”的卡片是否处在选中状态：没有限定别的端、并且种类筛的是“整理一轮”。 */
const maigoSelected = computed<boolean>(
  () => selectedBranch.value === null && kindFilter.value === "synthesis",
);

// ---- 动画视图：切过来或换了时间范围时取一次，不受种类与结果筛选影响 ----

const replayEntries = ref<InteractionEntry[]>([]);
const replayRange = ref<Required<InteractionsTimeRange>>({ since_ms: 0, until_ms: 0 });
const replayTotal = ref<number>(0);
const replayLoading = ref<boolean>(false);
const replayError = ref<string>("");

watch(viewMode, (mode) => {
  if (mode === "replay") void loadReplay();
});

async function loadReplay(): Promise<void> {
  // 第一页还没取回来时不知道该回放哪一段时间，等取回来再切一次即可
  const range = listRange.value;
  if (!range) return;
  replayLoading.value = true;
  replayError.value = "";
  try {
    const res = await listInteractions({ ...range, limit: REPLAY_LIMIT });
    replayEntries.value = res.items;
    replayRange.value = range;
    replayTotal.value = res.total;
  } catch (error) {
    console.error("[往来] 读取回放数据失败", error);
    replayError.value = error instanceof Error ? error.message : String(error);
  } finally {
    replayLoading.value = false;
  }
}

// ---- 实时更新 ----

const { onServerEvent } = useServerEvents();
let unsubscribe: (() => void) | null = null;
/** 页面是否在前台：keep-alive 缓存切走时为假，通知只记账不取数。 */
const pageActive = ref<boolean>(true);
/** 不在前台时来了新往来：回到前台要补一次刷新。 */
const pendingRefreshWhileAway = ref<boolean>(false);

function handleInteractionLogged(): void {
  if (!pageActive.value) {
    pendingRefreshWhileAway.value = true;
    return;
  }
  // 加载过更早的一页或展开着行时不动列表，免得新的一页把正在看的位置顶掉
  if (loadedOlder.value || expandedKeys.value.size > 0) {
    hasNewPending.value = true;
    return;
  }
  void reloadAll();
}

onMounted(() => {
  void reloadAll();
  unsubscribe = onServerEvent("interaction_logged", handleInteractionLogged);
});

onActivated(() => {
  pageActive.value = true;
  // 缓存期间来的通知在这里补上
  if (pendingRefreshWhileAway.value) {
    pendingRefreshWhileAway.value = false;
    void fullReload();
  }
});

onDeactivated(() => {
  pageActive.value = false;
});

onUnmounted(() => {
  unsubscribe?.();
});
</script>

<style scoped>
/* 回放取数失败：只在这一页出现的一行红字（读取失败的整行样式用全局 .load-error）。 */
.replay-error {
  margin: 0;
  color: var(--red);
  font-size: var(--font-size-sm);
}

/* 种类筛选一行：一排可点的标签，选中胶囊由弹簧驱动滑动 */
.kind-row {
  position: relative;
  isolation: isolate;
  display: flex;
  flex-wrap: wrap;
  gap: 8px 10px;
  margin-bottom: 12px;
}

.kchip {
  position: relative;
  z-index: 1;
  cursor: pointer;
  font-variant-numeric: tabular-nums;
  transition:
    background-color var(--dur-1) var(--ease-std),
    border-color var(--dur-1) var(--ease-std),
    color 200ms var(--ease-std),
    transform var(--dur-1) var(--ease-std);
}

.kchip:hover {
  border-color: var(--rule-strong);
  color: var(--ink);
}

.kchip:active {
  transform: translateY(1px);
}

.kchip.on {
  border-color: transparent;
  background: var(--ink);
  color: var(--on-ink);
  font-weight: 600;
}

.kind-row.has-ind .kchip.on {
  background: transparent;
}

.sk-list {
  height: 420px;
}

/* 主体两栏：左边往来列表，右边 300px 的各端概况；窄屏上下排 */
.log-grid {
  display: grid;
  grid-template-columns: minmax(0, 1fr) 300px;
  gap: 22px;
  align-items: start;
}

@media (max-width: 900px) {
  .log-grid {
    grid-template-columns: minmax(0, 1fr);
  }
}
</style>
