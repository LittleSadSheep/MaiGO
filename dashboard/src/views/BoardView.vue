<template>
  <div class="page">
    <div class="page-head">
      <div>
        <h1>留言板</h1>
        <p>各个端点名留给别的端的通知：谁贴了什么、点名了谁、谁读了、谁还没读。留言只是通知，不是命令。</p>
      </div>
    </div>

    <!-- 筛选：贴留言的端、被点名的端、只看未读的 -->
    <div class="filter-row">
      <label class="filter">
        <span class="hint">贴留言的端</span>
        <select v-model="sourceBranch">
          <option value="">全部</option>
          <option v-for="branch in branchOptions" :key="branch.id" :value="branch.id">{{ branch.label }}</option>
        </select>
      </label>
      <label class="filter">
        <span class="hint">被点名的端</span>
        <select v-model="targetBranch">
          <option value="">全部</option>
          <option v-for="branch in branchOptions" :key="branch.id" :value="branch.id">{{ branch.label }}</option>
        </select>
      </label>
      <button class="btn" type="button" :class="{ 'btn-ink': unreadOnly }" @click="unreadOnly = !unreadOnly">
        只看未读的
      </button>
      <button
        v-if="sourceBranch || targetBranch || unreadOnly"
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

    <section v-else-if="messages.length" class="panel board-panel">
      <div class="board-head">
        <span class="hint">留言新的在前。被点名的端在会话签出（比如开播）或拉取上下文时读到点名给它的留言，读到就算已读。</span>
      </div>
      <BoardMessageCard
        v-for="message in messages"
        :key="message.id"
        :message="message"
        :now-ms="nowMs"
        @enlarge="openLightbox"
      />
      <div class="board-foot">
        <button v-if="hasMore" class="btn btn-quiet" type="button" :disabled="loadingMore" @click="loadOlder">
          {{ loadingMore ? "正在加载…" : "加载更早的留言" }}
        </button>
        <span v-if="olderError" class="older-error">没能加载更早的留言：{{ olderError }}</span>
      </div>
    </section>

    <p v-else-if="loaded" class="muted empty-line">
      留言板上还没有留言。各端想说给别的端听的事，会作为一条留言贴在这里，点名留给对方；对方在会话签出或拉取上下文时读到它。
    </p>
    <p v-else class="muted">正在读取留言板的数据…</p>

    <!-- 原图放大层：点遮罩任意处关闭；地址归缩略图组件所有，这里只借用渲染 -->
    <div v-if="lightboxUrl" class="lightbox" role="dialog" aria-label="留言附图原图" @click="closeLightbox">
      <img :src="lightboxUrl" alt="留言附图原图" />
    </div>
  </div>
</template>

<script setup lang="ts">
/** 留言板页：各端贴出的留言列表，新的在前。支持按贴留言的端、被点名的端筛选，
 * 以及"只看未读的"；附图只在展开详情时按条取回。
 * 更新靠实时通知流（board_message / board_read），页面被 keep-alive 保活，
 * 不在前台时不取数，回到前台补一次。 */
import { onActivated, onDeactivated, onMounted, onUnmounted, ref, watch } from "vue";
import { listBoard, listBranches } from "../api/endpoints";
import type { BoardMessage, BoardListQuery } from "../api/types";
import { useServerEvents } from "../composables/useServerEvents";
import BoardMessageCard from "./board/BoardMessageCard.vue";

/** 每页取多少条留言。 */
const PAGE_SIZE = 30;

// ---- 筛选状态 ----

/** 贴留言的端与被点名的端；空串是不限。 */
const sourceBranch = ref<string>("");
const targetBranch = ref<string>("");
const unreadOnly = ref<boolean>(false);

/** 端下拉的选项：来自 /dashboard/branches 的登记端（known_branches 与在线端取并集）。 */
const branchOptions = ref<Array<{ id: string; label: string }>>([]);

// ---- 数据状态 ----

const messages = ref<BoardMessage[]>([]);
/** 服务端当前时间：等了多久用它算，避免和本机时钟有偏差。 */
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
    limit: PAGE_SIZE,
  };
}

// ---- 取数 ----

/** 重新取第一页：筛选变化、实时通知和手动刷新都走这里。 */
async function reloadFirstPage(): Promise<void> {
  const seq = ++reloadSeq;
  loadError.value = "";
  try {
    const res = await listBoard(buildQuery());
    if (seq !== reloadSeq) return;
    messages.value = res.messages;
    nowMs.value = res.now_ms;
    hasMore.value = res.messages.length >= PAGE_SIZE;
    loaded.value = true;
  } catch (error) {
    if (seq !== reloadSeq) return;
    console.error("[留言板] 读取数据失败", error);
    loadError.value = error instanceof Error ? error.message : String(error);
  }
}

/** 手动刷新（重试按钮、回到前台补刷）：放弃加载过的旧页，回到只看第一页。 */
function fullReload(): Promise<void> {
  return reloadFirstPage();
}

/** 用 before_id 加载更早的一页并接到列表后面。 */
async function loadOlder(): Promise<void> {
  const oldest = messages.value[messages.value.length - 1];
  if (!oldest || loadingMore.value) return;
  const seq = reloadSeq;
  loadingMore.value = true;
  olderError.value = "";
  try {
    const res = await listBoard({ ...buildQuery(), before_id: oldest.id });
    // 取这一页的途中列表被重新取过，这一页已经不属于当前的筛选，丢弃
    if (seq !== reloadSeq) return;
    messages.value = [...messages.value, ...res.messages];
    hasMore.value = res.messages.length >= PAGE_SIZE;
  } catch (error) {
    if (seq !== reloadSeq) return;
    console.error("[留言板] 加载更早的留言失败", error);
    olderError.value = error instanceof Error ? error.message : String(error);
  } finally {
    loadingMore.value = false;
  }
}

// ---- 筛选变化：翻页作废，重新取第一页 ----

watch([sourceBranch, targetBranch, unreadOnly], () => {
  void reloadFirstPage();
});

/** 清空筛选：三个条件一起回到"不限"。 */
function clearFilters(): void {
  sourceBranch.value = "";
  targetBranch.value = "";
  unreadOnly.value = false;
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

/** 有人贴了新留言或某个端读了留言：按当前筛选重新取第一页。 */
function handleBoardEvent(): void {
  if (!pageActive.value) {
    pendingRefreshWhileAway.value = true;
    return;
  }
  void reloadFirstPage();
}

// 页面被 keep-alive 保活：订阅的启停与前台标记挂在激活/停用钩子上，离开本页就不再取数。
onMounted(() => {
  void reloadFirstPage();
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

.board-head {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  justify-content: space-between;
  gap: 4px 12px;
  padding-bottom: 4px;
}

.board-foot {
  padding: 10px 0 2px;
  border-top: 1px solid var(--rule);
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 12px;
}

.older-error {
  color: var(--red);
  font-size: var(--font-size-sm);
}

.empty-line {
  margin: 10px 0;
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
