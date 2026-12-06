<template>
  <div class="page board-page">
    <div class="page-head">
      <div>
        <h1>留言板</h1>
        <p>各个端留给别的端的通知：谁贴了什么、@了谁、谁读了、谁还没读。留言只是通知，不是命令。</p>
      </div>
    </div>

    <!-- 筛选：贴留言的端、被提及的端、只看未读的 -->
    <div class="filter-row">
      <label class="filter">
        <span class="hint">贴留言的端</span>
        <select v-model="sourceBranch">
          <option value="">全部</option>
          <option v-for="branch in branchOptions" :key="branch.id" :value="branch.id">{{ branch.label }}</option>
        </select>
      </label>
      <label class="filter">
        <span class="hint">被@的端</span>
        <select v-model="targetBranch">
          <option value="">全部</option>
          <option v-for="branch in branchOptions" :key="branch.id" :value="branch.id">{{ branch.label }}</option>
        </select>
      </label>
      <label class="filter">
        <span class="hint">贴留言时间 从</span>
        <input v-model="sinceDay" type="date" />
      </label>
      <label class="filter">
        <span class="hint">到（不含当天）</span>
        <input v-model="untilDay" type="date" />
      </label>
      <button class="btn" type="button" :class="{ 'btn-ink': unreadOnly }" @click="unreadOnly = !unreadOnly">
        只看未读的
      </button>
      <button
        v-if="sourceBranch || targetBranch || unreadOnly || sinceDay || untilDay"
        class="btn btn-quiet"
        type="button"
        @click="clearFilters"
      >
        清空筛选
      </button>
    </div>

    <div v-if="loadError" class="load-error">
      <span>没能取到留言板的数据：{{ loadError }}</span>
      <button class="btn" type="button" @click="fullReload">重试</button>
    </div>

    <!-- 聊天流：旧的在上、新的在下，打开停在最底部；往上翻看更早的。
         图片加载完会把内容撑高，用捕获阶段的 load 事件听到，吸底时贴回底部 -->
    <div v-else class="chat-card">
      <div ref="chatEl" class="chat" @scroll.passive="onScroll" @load.capture="onMediaLoaded">
        <div class="older-line">
          <button v-if="hasMore" class="btn btn-quiet" type="button" :disabled="loadingMore" @click="loadOlder">
            {{ loadingMore ? "正在加载…" : "加载更早的留言" }}
          </button>
          <span v-if="olderError" class="older-error">没能加载更早的留言：{{ olderError }}</span>
        </div>
        <template v-for="row in rows" :key="row.key">
          <div v-if="row.kind === 'day'" class="day-sep"><span>{{ row.label }}</span></div>
          <BoardBubble v-else :message="row.message" :now-ms="nowMs" @enlarge="openLightbox" />
        </template>
        <p v-if="loaded && messages.length === 0" class="muted empty-line">
          留言板上还没有留言。各端想说给别的端听的事，会作为一条留言贴在这里，@给对方；对方在会话签出或拉取上下文时读到它。
        </p>
        <p v-if="!loaded" class="muted">正在读取留言板的数据…</p>
      </div>
      <!-- 人往上翻看旧留言时来了新留言：不打断阅读，给一个跳到最新的按钮 -->
      <div v-if="newBelow" class="new-below">
        <button class="btn btn-ink" type="button" @click="jumpToNew">有新留言，跳到最新 ↓</button>
      </div>
      <!-- 快速回顶 / 回到底：离两端远了才出现 -->
      <div v-if="showTop || showBottom" class="jump">
        <button v-if="showTop" class="jump-btn" type="button" title="回到顶部" @click="toTop">↑</button>
        <button v-if="showBottom" class="jump-btn" type="button" title="跳到最新" @click="toBottom">↓</button>
      </div>
    </div>

    <!-- 原图放大层：点遮罩任意处关闭；地址归缩略图组件所有，这里只借用渲染 -->
    <div v-if="lightboxUrl" class="lightbox" role="dialog" aria-label="留言附图原图" @click="closeLightbox">
      <img :src="lightboxUrl" alt="留言附图原图" />
    </div>
  </div>
</template>

<script setup lang="ts">
/** 留言板页：聊天气泡流。旧的在上、新的在下，打开停在最底部，有新留言自动往下滚；
 * 人正在往上翻时来了新留言不打断，给一个"跳到最新"的按钮。往上翻看更早的按页加载。
 * 附图滚到跟前才取回。页面靠实时通知流（board_message / board_read）更新，被 keep-alive 保活，
 * 不在前台时不取数，回到前台补一次。 */
import { computed, nextTick, onActivated, onDeactivated, onMounted, onUnmounted, ref, watch } from "vue";
import { listBoard, listBranches } from "../api/endpoints";
import type { BoardMessage, BoardListQuery } from "../api/types";
import { useServerEvents } from "../composables/useServerEvents";
import BoardBubble from "./board/BoardBubble.vue";

/** 每页取多少条留言。 */
const PAGE_SIZE = 30;

// ---- 筛选状态 ----

/** 贴留言的端与被@的端；空串是不限。 */
const sourceBranch = ref<string>("");
const targetBranch = ref<string>("");
const unreadOnly = ref<boolean>(false);
/** 按贴留言时间筛选：两个日期输入（YYYY-MM-DD），"到"那天不含。空串是不限。 */
const sinceDay = ref<string>("");
const untilDay = ref<string>("");

/** 端下拉的选项：来自 /dashboard/branches 的登记端（known_branches 与在线端取并集）。 */
const branchOptions = ref<Array<{ id: string; label: string }>>([]);

// ---- 数据状态 ----

/** 接口新的在前；聊天流要旧的在前，展示时反排。 */
const messages = ref<BoardMessage[]>([]);
/** 服务端当前时间：等了多久和日期分隔用它，避免和本机时钟有偏差。 */
const nowMs = ref<number>(0);
const loadError = ref<string>("");
/** 第一页是否取回来过：空状态说明只在取过且确实没有数据时显示。 */
const loaded = ref<boolean>(false);
/** 加载更早的一页失败时的原因；只显示在按钮旁，不打断已经显示的列表。 */
const olderError = ref<string>("");
const loadingMore = ref<boolean>(false);

/** 更早的留言还有没有：接口不回 has_more，用"这一页取满了整页"来推断。 */
const hasMore = ref<boolean>(false);

/** 取数的序号：筛选快速切换时，晚回来的旧请求会被作废，不去覆盖新结果。 */
let reloadSeq = 0;

/** 组装查询参数；分页参数由调用处补。 */
function buildQuery(): BoardListQuery {
  return {
    source_branch: sourceBranch.value || undefined,
    target_branch: targetBranch.value || undefined,
    unread_only: unreadOnly.value || undefined,
    since_ms: dayToMs(sinceDay.value),
    until_ms: dayToMs(untilDay.value, true),
    limit: PAGE_SIZE,
  };
}

/** 日期输入转毫秒：从=当天零点，到=次天零点（接口含头不含尾）。空串或无效值返回 undefined。 */
function dayToMs(value: string, endOfDay = false): number | undefined {
  if (!value) return undefined;
  const day = new Date(`${value}T00:00:00`);
  if (Number.isNaN(day.getTime())) return undefined;
  return endOfDay ? day.getTime() + 86_400_000 : day.getTime();
}

// ---- 聊天流的行：日期分隔条 + 气泡 ----

type ChatRow = { kind: "day"; key: string; label: string } | { kind: "msg"; key: string; message: BoardMessage };

const rows = computed<ChatRow[]>(() => {
  const list: ChatRow[] = [];
  let lastDay = "";
  // messages 新的在前；从尾往头走就是旧的在前，日期变了插一条分隔条
  for (let index = messages.value.length - 1; index >= 0; index--) {
    const message = messages.value[index];
    const label = dayLabel(message.created_at_ms);
    if (label !== lastDay) {
      list.push({ kind: "day", key: `d-${message.id}`, label });
      lastDay = label;
    }
    list.push({ kind: "msg", key: `m-${message.id}`, message });
  }
  return list;
});

/** 日期分隔条的文字：当天叫"今天"，其余叫"M月D日"；按服务端当前时间算。 */
function dayLabel(ms: number): string {
  const now = new Date(nowMs.value || ms);
  const day = new Date(ms);
  if (now.toDateString() === day.toDateString()) return "今天";
  return `${day.getMonth() + 1}月${day.getDate()}日`;
}

// ---- 滚动：停底、跳底、翻旧 ----

const chatEl = ref<HTMLElement | null>(null);
/** 人正在往上翻时来了新留言：置上标记，滚回底部时再取。 */
const newBelow = ref<boolean>(false);
/** 吸底：程序滚到底之后置真；用户自己往上翻就解除。解除前，图片加载把内容撑高时要贴回底部。 */
const stickBottom = ref<boolean>(true);
/** 离顶部/底部远了吗：决定两个快速跳转按钮显不显示。 */
const showTop = ref<boolean>(false);
const showBottom = ref<boolean>(false);

function isNearBottom(): boolean {
  const el = chatEl.value;
  if (!el) return true;
  return el.scrollHeight - el.scrollTop - el.clientHeight < 80;
}

function scrollToBottom(): void {
  const el = chatEl.value;
  if (el) el.scrollTop = el.scrollHeight;
}

function onScroll(): void {
  const el = chatEl.value;
  if (el) {
    showTop.value = el.scrollTop > 300 && el.scrollHeight > el.clientHeight + 600;
    showBottom.value = !isNearBottom();
  }
  if (isNearBottom()) {
    stickBottom.value = true;
    if (newBelow.value) void jumpToNew();
  } else {
    stickBottom.value = false;
  }
}

/** 直接跳到顶部 / 底部（不用平滑滚动：动画途中懒加载的图片会触发吸底，把滚动打断）。
 * 跳完立刻手动刷新一次按钮显隐：滚动事件要等下一帧才派发，点完当帧就该是最终样子。 */
function toTop(): void {
  const el = chatEl.value;
  if (!el) return;
  stickBottom.value = false;
  el.scrollTop = 0;
  onScroll();
}

function toBottom(): void {
  const el = chatEl.value;
  if (!el) return;
  stickBottom.value = true;
  newBelow.value = false;
  el.scrollTop = el.scrollHeight;
  onScroll();
}

/** 气泡里的图片加载完会把已经排好的内容撑高，人就被顶离底部了；
 * 只要还处于吸底状态就贴回去。捕获阶段才听得到 img 的 load（它不冒泡）。 */
function onMediaLoaded(): void {
  if (stickBottom.value) scrollToBottom();
}

/** 跳到最新：重新取第一页（只含最新的那些），滚到底。 */
async function jumpToNew(): Promise<void> {
  newBelow.value = false;
  await reloadFirstPage(true);
}

// ---- 取数 ----

/** 重新取第一页：筛选变化、实时通知和手动刷新都走这里。
 * toBottom 为真时取完滚到底（打开页面、换筛选、有新留言）；为假时保持现在的滚动位置。 */
async function reloadFirstPage(toBottom = false): Promise<void> {
  const seq = ++reloadSeq;
  loadError.value = "";
  try {
    const res = await listBoard(buildQuery());
    if (seq !== reloadSeq) return;
    messages.value = res.messages;
    nowMs.value = res.now_ms;
    hasMore.value = res.messages.length >= PAGE_SIZE;
    loaded.value = true;
    if (toBottom) {
      stickBottom.value = true;
      await nextTick();
      scrollToBottom();
    }
  } catch (error) {
    if (seq !== reloadSeq) return;
    console.error("[留言板] 读取数据失败", error);
    loadError.value = error instanceof Error ? error.message : String(error);
  }
}

/** 手动刷新（重试按钮）：放弃加载过的旧页，回到只看第一页。 */
function fullReload(): Promise<void> {
  return reloadFirstPage(true);
}

/** 用 before_id 加载更早的一页并接到顶部；接上之后把滚动位置补回去，人不会觉得页面跳了一下。 */
async function loadOlder(): Promise<void> {
  const oldest = messages.value[messages.value.length - 1];
  if (!oldest || loadingMore.value) return;
  const seq = reloadSeq;
  const el = chatEl.value;
  const heightBefore = el ? el.scrollHeight : 0;
  loadingMore.value = true;
  olderError.value = "";
  try {
    const res = await listBoard({ ...buildQuery(), before_id: oldest.id });
    // 取这一页的途中列表被重新取过，这一页已经不属于当前的筛选，丢弃
    if (seq !== reloadSeq) return;
    messages.value = [...messages.value, ...res.messages];
    hasMore.value = res.messages.length >= PAGE_SIZE;
    await nextTick();
    if (el) el.scrollTop += el.scrollHeight - heightBefore;
  } catch (error) {
    if (seq !== reloadSeq) return;
    console.error("[留言板] 加载更早的留言失败", error);
    olderError.value = error instanceof Error ? error.message : String(error);
  } finally {
    loadingMore.value = false;
  }
}

// ---- 筛选变化：翻页作废，重新取第一页并停到底部 ----

watch([sourceBranch, targetBranch, unreadOnly, sinceDay, untilDay], () => {
  void reloadFirstPage(true);
});

/** 清空筛选：端、日期、未读一起回到"不限"。 */
function clearFilters(): void {
  sourceBranch.value = "";
  targetBranch.value = "";
  unreadOnly.value = false;
  sinceDay.value = "";
  untilDay.value = "";
}

// ---- 端下拉选项 ----

/** 取登记过的各端做下拉选项；失败不拖垮页面，下拉里会退回端标识原样显示。 */
async function loadBranchOptions(): Promise<void> {
  try {
    const res = await listBranches();
    const byId = new Map<string, string>();
    for (const known of res.known_branches) byId.set(known.branch_id, known.label);
    for (const branch of res.branches) {
      if (!byId.has(branch.branch_id)) byId.set(branch.branch_id, branch.label);
    }
    branchOptions.value = [...byId].map(([id, label]) => ({ id, label }));
  } catch (error) {
    console.error("[留言板] 取端列表失败", error);
  }
}

// ---- 原图放大 ----

const lightboxUrl = ref<string>("");

function openLightbox(url: string): void {
  lightboxUrl.value = url;
}

function closeLightbox(): void {
  lightboxUrl.value = "";
}

// ---- 实时更新 ----

const { onServerEvent } = useServerEvents();
const unsubscribes: Array<() => void> = [];
/** 页面是否在前台：keep-alive 缓存切走时为假，通知只记账不取数。 */
const pageActive = ref<boolean>(true);
/** 不在前台时来了新留言：回到前台要补一次刷新。 */
const pendingRefreshWhileAway = ref<boolean>(false);

/** 有人贴了新留言或某个端读了留言：停在底部就刷新并跟着到底；正在往上翻就只给提示，不打断阅读。 */
function handleBoardEvent(): void {
  if (!pageActive.value) {
    pendingRefreshWhileAway.value = true;
    return;
  }
  if (isNearBottom()) void reloadFirstPage(true);
  else newBelow.value = true;
}

// 页面被 keep-alive 保活：订阅的启停与前台标记挂在激活/停用钩子上，离开本页就不再取数。
onMounted(() => {
  void reloadFirstPage(true);
  void loadBranchOptions();
  unsubscribes.push(onServerEvent("board_message", handleBoardEvent));
  unsubscribes.push(onServerEvent("board_read", handleBoardEvent));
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
  for (const off of unsubscribes) off();
});
</script>

<style scoped>
/* 聊天页要一个页内滚动的固定高度容器：顶栏 52px，剩下全部给留言流 */
.board-page {
  display: flex;
  flex-direction: column;
  height: calc(100vh - 52px);
  padding-bottom: 16px;
}

.chat-card {
  position: relative;
  flex: 1;
  min-height: 0;
  background: var(--white);
  border: 1px solid var(--rule);
  border-radius: var(--radius);
}

.chat {
  height: 100%;
  overflow-y: auto;
  padding: 6px 16px 14px;
}

.older-line {
  display: flex;
  align-items: baseline;
  justify-content: center;
  gap: 12px;
  padding: 8px 0 4px;
}

.older-error {
  color: var(--red);
  font-size: var(--font-size-sm);
}

.day-sep {
  margin: 18px 0 0;
  text-align: center;
}

.day-sep span {
  display: inline-block;
  padding: 2px 12px;
  border-radius: 999px;
  background: var(--soft);
  color: var(--ink2);
  font-size: var(--font-size-xs);
}

.empty-line {
  margin: 24px 0;
  text-align: center;
}

/* 跳到最新的按钮浮在聊天区底部中间；遮罩层不吃点击事件，只让按钮可点 */
.new-below {
  position: absolute;
  left: 0;
  right: 0;
  bottom: 14px;
  display: flex;
  justify-content: center;
  pointer-events: none;
}

.new-below .btn {
  pointer-events: auto;
}

/* 快速回顶/回底的圆钮：浮在聊天区右下角 */
.jump {
  position: absolute;
  right: 14px;
  bottom: 14px;
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.jump-btn {
  width: 36px;
  height: 36px;
  border: 1px solid var(--rule);
  border-radius: 50%;
  background: var(--white);
  color: var(--ink);
  font-size: 16px;
  line-height: 1;
  cursor: pointer;
  box-shadow: 0 1px 4px rgba(22, 24, 29, 0.14);
}

.jump-btn:hover {
  background: var(--soft);
}

.load-error {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 10px;
  padding: 10px 16px;
  margin-bottom: 14px;
  border: 1px solid #f3c4bf;
  border-radius: var(--radius);
  background: var(--red-soft);
  color: var(--red);
  font-size: var(--font-size-sm);
}

.filter-row {
  display: flex;
  flex-wrap: wrap;
  align-items: flex-end;
  gap: 10px 16px;
  margin-bottom: 14px;
}

.filter {
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.filter select {
  min-width: 150px;
}

/* 原图放大层：整屏遮罩，图片缩放到视口内，点任意处关闭 */
.lightbox {
  position: fixed;
  inset: 0;
  z-index: 70;
  background: rgba(22, 24, 29, 0.72);
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 24px;
  cursor: zoom-out;
}

.lightbox img {
  max-width: 100%;
  max-height: 100%;
  border-radius: var(--radius-lg);
  background: var(--white);
}
</style>
