<template>
  <div class="app-shell">
    <header class="topbar" :class="{ 'is-scrolled': topbarScrolled }">
      <!-- 当前页的下划线由 v-slide-indicator 画：鼠标在哪个页签上就滑到哪个（浅色），
           鼠标离开导航就滑回当前页（墨色）；点下去以后它就是当前页的线。 -->
      <nav
        class="topbar-nav"
        aria-label="页面导航"
        v-slide-indicator="{ variant: 'underline', selector: '.nav-link.on', hoverSelector: '.nav-link:hover' }"
      >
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
        <!-- 外观：浅色 / 深色 / 跟随系统。选中块由 v-slide-indicator 画，在三档之间滑。 -->
        <div class="seg seg-compact" role="group" aria-label="外观" v-slide-indicator>
          <button
            v-for="item in THEME_MODES"
            :key="item.mode"
            type="button"
            :class="{ on: themeMode === item.mode }"
            :aria-pressed="themeMode === item.mode"
            @click="setThemeMode(item.mode)"
          >
            {{ item.label }}
          </button>
        </div>
        <!-- 点“待处理”：回到“今天”页，把待处理面板滚进视野并让它亮一下。 -->
        <button v-if="pendingTotal > 0" class="attention" type="button" @click="goPending">
          <i class="attention-dot"></i>
          <!-- 件数变了就换一次数字：新数字从下面顶上来，旧数字往上走。 -->
          <Transition name="count" mode="out-in">
            <span :key="pendingTotal" class="attention-num">{{ pendingTotal }} 件待处理</span>
          </Transition>
        </button>
        <button class="btn btn-ink" type="button" @click="quickNoteVisible = true">快捷录入</button>
      </div>
    </header>

    <MessageBox />
    <QuickNoteDialog
      :visible="quickNoteVisible"
      :branch-options="quickNoteBranchOptions"
      @close="quickNoteVisible = false"
    />

    <!-- keep-alive 保持页面组件不被销毁：筛选条件、滚动位置、已加载数据在切页后不丢。
         外层 Transition 只管换页的那一下：旧页往一侧让出去，新页从另一侧进来，方向按导航顺序定。 -->
    <Transition :name="pageTransition" mode="out-in" @before-enter="scrollToTop">
      <keep-alive>
        <component :is="pageComponent" />
      </keep-alive>
    </Transition>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch, type Component } from "vue";
import { PAGES, branchName } from "./constants/labels";
import { registerBranchLabels } from "./constants/branchLabels";
import { listBranches } from "./api/endpoints";
import { useHashPage } from "./composables/useHashPage";
import { useServerEvents } from "./composables/useServerEvents";
import { usePendingItems } from "./composables/usePendingItems";
import { THEME_MODES, useTheme } from "./composables/useTheme";
import MessageBox from "./components/MessageBox.vue";
import QuickNoteDialog from "./components/QuickNoteDialog.vue";
import TimelineView from "./views/TimelineView.vue";
import AnchorsView from "./views/AnchorsView.vue";
import TopicsArcsView from "./views/TopicsArcsView.vue";
import PersonsView from "./views/PersonsView.vue";
import PreviewView from "./views/PreviewView.vue";
import MonitorView from "./views/MonitorView.vue";
import InteractionsView from "./views/InteractionsView.vue";

/** 页面 id 与组件的对应关系（唯一一处）。 */
const PAGE_COMPONENTS: Record<string, Component> = {
  timeline: TimelineView,
  anchors: AnchorsView,
  topics: TopicsArcsView,
  persons: PersonsView,
  preview: PreviewView,
  monitor: MonitorView,
  interactions: InteractionsView,
};

const validPageIds = new Set(PAGES.map((p) => p.id));
const { currentPage, goTo } = useHashPage((pageId) => validPageIds.has(pageId));
const pageComponent = computed(() => PAGE_COMPONENTS[currentPage.value]);

/** 换页方向：新页面在导航里更靠右就往右滑（page-next），更靠左就往左滑（page-prev）。
 *  跟顶栏下划线的滑动方向一致，页面和导航的因果关系才对得上。 */
const pageTransition = ref<"page-next" | "page-prev">("page-next");

watch(currentPage, (next, prev) => {
  const from = PAGES.findIndex((p) => p.id === prev);
  const to = PAGES.findIndex((p) => p.id === next);
  pageTransition.value = to >= from ? "page-next" : "page-prev";
});

/** 新页进来之前回到页首：旧页已经让出去，新页面从页首开始滑入，不停在上一页滚到的半腰上。
 *  挂在 before-enter 而不是 after-leave：out-in 模式下 Vue 会用内部的 afterLeave 顶掉对外事件。 */
function scrollToTop(): void {
  window.scrollTo({ top: 0, left: 0, behavior: "auto" });
}

const { total: pendingTotal, requestPing } = usePendingItems();

/** 点顶栏的“待处理”：回到“今天”页，并让那一页的待处理面板滚进视野、亮一下。 */
function goPending(): void {
  goTo("timeline");
  requestPing();
}

const quickNoteVisible = ref(false);
/** 外观：用户选的那一档（浅色 / 深色 / 跟随系统），记在浏览器本地。 */
const { mode: themeMode, setMode: setThemeMode } = useTheme();
/** 快捷录入里“算在哪个端”的选项：固定的“手动”打头，后面是登记过的各端。 */
const quickNoteBranchOptions = ref<Array<{ id: string; label: string }>>([{ id: "operator", label: "手动" }]);

/** 页面向下滚过一点后给顶栏加投影：内容从顶栏下面经过时看得出是两层。 */
const topbarScrolled = ref(false);

function handleWindowScroll(): void {
  topbarScrolled.value = window.scrollY > 4;
}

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
  // 滚动监听只改一个布尔值，用被动监听不挡滚动本身。
  window.addEventListener("scroll", handleWindowScroll, { passive: true });
  handleWindowScroll();
});
onUnmounted(() => {
  unsubscribePresence?.();
  window.removeEventListener("scroll", handleWindowScroll);
});
</script>

<style scoped>
/* 顶栏：品牌 + 一行文字导航 + 右侧待处理与快捷录入。
   吸在页面最上面，滚过内容时带一点投影；底色略透并模糊下面的内容，和正文分层。 */
.app-shell {
  min-height: 100vh;
}

.topbar {
  position: sticky;
  top: 0;
  z-index: var(--z-sticky);
  display: flex;
  align-items: center;
  gap: 28px;
  min-height: 52px;
  padding: 6px 24px;
  background: var(--topbar-bg);
  backdrop-filter: saturate(1.4) blur(10px);
  border-bottom: 1px solid var(--rule);
  transition:
    box-shadow var(--dur-2) var(--ease-std),
    border-color var(--dur-2) var(--ease-std);
}

.topbar.is-scrolled {
  border-bottom-color: transparent;
  box-shadow: var(--topbar-shadow);
}

.topbar-nav {
  /* 下划线指示器画在页签底下：容器做定位参考并自成一个层叠上下文。 */
  position: relative;
  isolation: isolate;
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
  /* 页签之间是 flex 的 gap，不是链接自己的宽度：用一块透明的伪元素把左右各撑出半个 gap，
     鼠标从“今天”扫到“言行”时中间不会落进空档，下划线才不来回跳。 */
  position: relative;
  transition:
    color var(--dur-1) var(--ease-std),
    border-color var(--dur-1) var(--ease-std);
}

.nav-link::before {
  content: "";
  position: absolute;
  inset: 0 -10px;
}

/* 悬停只换字色；下划线由指示器整条滑过来，不在每一格下面各亮一条。 */
.nav-link:hover {
  color: var(--ink);
}

.nav-link.on {
  color: var(--ink);
  font-weight: 650;
  border-bottom-color: var(--ink);
}

/* 指示器量到位置以后，当前页签自己的下划线让给指示器。 */
.topbar-nav.has-ind .nav-link.on {
  border-bottom-color: transparent;
}

.topbar-right {
  margin-left: auto;
  display: flex;
  align-items: center;
  gap: 14px;
}

/* 顶栏里的外观开关：比页面里的分段开关矮一号，不跟“快捷录入”抢。
   它自己不做颜色过渡：换外观时整页一起换色，这块跟着过渡会把黑底白字拖成灰的，看着像闪。 */
.seg-compact button {
  padding: 2px 8px;
  font-size: var(--font-size-xs);
  white-space: nowrap;
  transition: none;
}

/* 数字要能上下位移，得是块级盒子；行内盒子的 transform 不生效。 */
.attention-num {
  display: inline-block;
}

/* “待处理”做成按钮：悬停时底色换成浅黄，提示它可以点。 */
.attention {
  border: 0;
  background: none;
  font-family: inherit;
  font-size: var(--font-size-sm);
  font-weight: 650;
  padding: 4px 8px;
  border-radius: var(--radius);
  cursor: pointer;
  transition: background-color var(--dur-1) var(--ease-std);
}

.attention:hover {
  background: var(--amber-soft);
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
