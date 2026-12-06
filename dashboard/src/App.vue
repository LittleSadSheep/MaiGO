<template>
  <div class="app-shell">
    <header class="topbar">
      <nav class="topbar-nav" aria-label="页面导航">
        <span class="brand">MaiGO</span>
        <button
          v-for="page in PAGES"
          :key="page.id"
          type="button"
          class="nav-link"
          :class="{ on: currentPage === page.id }"
          :aria-current="currentPage === page.id ? 'page' : undefined"
          @click="goTo(page.id)"
        >
          {{ page.label }}
        </button>
      </nav>
      <div class="topbar-right">
        <span v-if="pendingTotal > 0" class="attention" role="status">
          <i class="attention-dot"></i>{{ pendingTotal }} 件待处理
        </span>
        <button class="btn btn-ink" type="button" @click="quickNoteVisible = true">快捷录入</button>
      </div>
    </header>

    <MessageBox />
    <QuickNoteDialog
      :visible="quickNoteVisible"
      :branch-options="quickNoteBranchOptions"
      @close="quickNoteVisible = false"
    />

    <!-- keep-alive 保持页面组件不被销毁：筛选条件、滚动位置、已加载数据在切页后不丢。 -->
    <keep-alive>
      <component :is="pageComponent" />
    </keep-alive>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, type Component } from "vue";
import { PAGES, branchName } from "./constants/labels";
import { registerBranchLabels } from "./constants/branchLabels";
import { listBranches } from "./api/endpoints";
import { useHashPage } from "./composables/useHashPage";
import { useServerEvents } from "./composables/useServerEvents";
import { usePendingItems } from "./composables/usePendingItems";
import MessageBox from "./components/MessageBox.vue";
import QuickNoteDialog from "./components/QuickNoteDialog.vue";
import TimelineView from "./views/TimelineView.vue";
import AnchorsView from "./views/AnchorsView.vue";
import TopicsArcsView from "./views/TopicsArcsView.vue";
import PersonsView from "./views/PersonsView.vue";
import PreviewView from "./views/PreviewView.vue";
import MonitorView from "./views/MonitorView.vue";
import InteractionsView from "./views/InteractionsView.vue";
import BoardView from "./views/BoardView.vue";

/** 页面 id 与组件的对应关系（唯一一处）。 */
const PAGE_COMPONENTS: Record<string, Component> = {
  timeline: TimelineView,
  anchors: AnchorsView,
  topics: TopicsArcsView,
  persons: PersonsView,
  preview: PreviewView,
  monitor: MonitorView,
  board: BoardView,
  interactions: InteractionsView,
};

const validPageIds = new Set(PAGES.map((p) => p.id));
const { currentPage, goTo } = useHashPage((pageId) => validPageIds.has(pageId));
const pageComponent = computed(() => PAGE_COMPONENTS[currentPage.value]);

const { total: pendingTotal } = usePendingItems();
const quickNoteVisible = ref(false);
/** 快捷录入里“算在哪个端”的选项：固定的“手动”打头，后面是登记过的各端。 */
const quickNoteBranchOptions = ref<Array<{ id: string; label: string }>>([{ id: "operator", label: "手动" }]);

/** 从分支列表登记各端中文名（known_branches + branches[].label，取并集），
 * 顺带更新快捷录入的端选项。 */
async function loadBranchLabels(): Promise<void> {
  try {
    const res = await listBranches();
    const byId = new Map<string, { branch_id: string; label: string }>();
    for (const known of res.known_branches) byId.set(known.branch_id, known);
    // 正在在线但不在 known_branches 里的端（新接入）也一并登记。
    for (const branch of res.branches) {
      if (!byId.has(branch.branch_id)) byId.set(branch.branch_id, { branch_id: branch.branch_id, label: branch.label });
    }
    registerBranchLabels([...byId.values()]);
    quickNoteBranchOptions.value = [
      { id: "operator", label: branchName("operator") },
      ...[...byId.values()]
        .filter((entry) => entry.branch_id !== "operator")
        .map((entry) => ({ id: entry.branch_id, label: branchName(entry.branch_id) })),
    ];
  } catch (error) {
    // 登记失败不拖垮启动；界面会先用兜底名，后续 presence_updated 会再试。
    console.error("[App] 登记各端中文名失败", error);
  }
}

const { onServerEvent } = useServerEvents();
let unsubscribePresence: (() => void) | null = null;

onMounted(() => {
  void loadBranchLabels();
  // 新接入的端只有在上线后才会出现在分支列表里，收到上线变化就重新登记。
  unsubscribePresence = onServerEvent("presence_updated", () => void loadBranchLabels());
});
onUnmounted(() => {
  unsubscribePresence?.();
});
</script>

<style scoped>
/* 顶栏：品牌 + 一行文字导航 + 右侧待处理与快捷录入。 */
.app-shell {
  min-height: 100vh;
}

.topbar {
  display: flex;
  align-items: center;
  gap: 28px;
  min-height: 52px;
  padding: 6px 24px;
  background: var(--white);
  border-bottom: 1px solid var(--rule);
}

.topbar-nav {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 20px;
}

.brand {
  font-weight: 700;
  font-size: 16px;
}

.nav-link {
  border: 0;
  background: none;
  padding: 14px 0;
  font-size: var(--font-size-base);
  font-family: inherit;
  color: var(--ink2);
  border-bottom: 2px solid transparent;
  margin-bottom: -1px;
  cursor: pointer;
}

.nav-link.on {
  color: var(--ink);
  font-weight: 650;
  border-bottom-color: var(--ink);
}

.topbar-right {
  margin-left: auto;
  display: flex;
  align-items: center;
  gap: 14px;
}

/* 窄屏：页面导航自己换行以后，右侧的待处理与快捷录入另起一行靠右，不去挤导航 */
@media (max-width: 720px) {
  .topbar {
    flex-wrap: wrap;
    gap: 0 16px;
  }

  .topbar-right {
    flex-basis: 100%;
    justify-content: flex-end;
  }
}
</style>
