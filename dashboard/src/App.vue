<template>
  <!-- 全屏遥测安全登录闸门：服务端要求 Bearer 鉴权且未通过时只渲染闸门，不渲染看板主体。 -->
  <AuthGate v-if="authState === 'locked'" :reason="gateReason" @unlocked="onGateUnlocked" />

  <!-- 启动首帧快速探活期间仅保留顶部三色信号条，避免未拿到 200/401 结论前闪烁。 -->
  <div v-else-if="authState === 'checking'" class="app-checking" aria-busy="true">
    <div class="stripes" aria-hidden="true"><i></i><i></i><i></i></div>
  </div>

  <div v-else class="app-shell" :class="{ 'app-boot': booting }">
    <!-- 开场：本会话第一次打开时演一遍（点击或按任意键可立即打断跳过）；
         若刚从登录闸门解锁进入，则跳过重复开场，直接触发外壳级联入场。 -->
    <BootSplash v-if="!skipBootSplash" @done="onBootDone" />

    <!-- 页首三色条：还原遥测控制台标志性的厚实三色标带（橙 / 芥末黄 / 青），随页面自然滚出视口。 -->
    <div class="stripes" aria-hidden="true"><i></i><i></i><i></i></div>

    <!-- 单行遥测控制台顶栏：对齐 status.maibot.top 品牌、页签铭牌与右侧单按钮日夜切换的视觉节奏，并稳稳排成一行。 -->
    <header class="topbar" :class="{ 'is-scrolled': topbarScrolled }">
      <div class="brand" title="MaiGO · 跨端记忆与日常时间线服务">
        <b v-scramble="bootRound">MAIGO</b>
        <span>记忆控制台</span>
      </div>

      <!-- 页签铭牌：前面带等宽两位编号，底边 4px 刻线，当前页整块反白；
           底部橙色指示条由阻尼弹簧驱动，指针滑过按钮缝隙时锁定不抽回，离开导航区才弹回当前页。 -->
      <nav
        class="topbar-nav"
        aria-label="页面导航"
        v-slide-indicator="{
          variant: 'underline',
          selector: '.nav-link.on',
          hoverSelector: '.nav-link:hover',
          thickness: 4,
        }"
      >
        <button
          v-for="(page, index) in PAGES"
          :key="page.id"
          type="button"
          class="nav-link"
          :class="{ on: currentPage === page.id }"
          :aria-current="currentPage === page.id ? 'page' : undefined"
          @click="goTo(page.id)"
        >
          <i class="nav-no">{{ String(index + 1).padStart(2, "0") }}</i>{{ page.label }}
        </button>
      </nav>

      <div class="topbar-right">
        <!-- 链路灯 + 时钟：连着时绿灯常亮、收帧即闪；断线时变灰并提示重连。 -->
        <div
          class="link"
          :class="{ up: linkUp }"
          :title="`${linkUp ? '实时通知已连接' : '实时通知未连接，正在重连'} · ${clockFullText}`"
        >
          <i :key="eventPulse" class="link-dot"></i>
          <span class="link-clock mono">{{ clockText }}</span>
          <span v-if="!linkUp" class="link-warn">重连</span>
        </div>

        <!-- 日夜切换：单按钮线框设计（对齐遥测控制台 .mode 风格），点击从指针处触发全屏圆形揭幕。 -->
        <button
          class="mode-btn"
          type="button"
          :aria-label="themeResolved === 'dark' ? '切换为日间外观' : '切换为夜间外观'"
          :title="themeMode === 'system' ? '当前跟随系统，点击切换日间/夜间' : '点击切换日间/夜间（Alt+点击恢复跟随系统）'"
          @click="onThemeToggle($event)"
        >
          {{ themeResolved === "dark" ? "日间" : "夜间" }}
        </button>

        <!-- 点“待处理”：回到“日程”页，把待处理面板滚进视野并让它亮一下。 -->
        <button v-if="pendingTotal > 0" class="attention" type="button" @click="goPending">
          <i class="attention-dot"></i>
          <RollingNumber class="attention-num num" :value="pendingTotal" />
          <span>待处理</span>
        </button>
        <button class="btn btn-ink btn-top" type="button" @click="quickNoteVisible = true">快捷录入</button>
      </div>
    </header>

    <MessageBox />
    <QuickNoteDialog
      :visible="quickNoteVisible"
      :branch-options="quickNoteBranchOptions"
      @close="quickNoteVisible = false"
    />

    <!-- 无阻塞、完全可打断的弹簧页面舞台：
         不再使用 mode="out-in" 排队等待，新旧页面同时按物理弹簧丝滑进出；
         连续快速切换页签或半途点回上一页时，直接继承此刻的位置与速度平滑转向，零卡顿。 -->
    <main class="page-stage">
      <Transition
        :css="false"
        @enter="onPageEnter"
        @enter-cancelled="onPageCancelled"
        @leave="onPageLeave"
        @leave-cancelled="onPageCancelled"
      >
        <keep-alive>
          <component :is="pageComponent" />
        </keep-alive>
      </Transition>
    </main>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch, type Component } from "vue";
import { PAGES, branchName } from "./constants/labels";
import { registerBranchLabels } from "./constants/branchLabels";
import {
  AUTH_REQUIRED_EVENT,
  TOKEN_CHANGED_EVENT,
  getStoredToken,
  verifyAuthToken,
} from "./api/client";
import { listBranches } from "./api/endpoints";
import { useHashPage } from "./composables/useHashPage";
import { useServerEvents } from "./composables/useServerEvents";
import { usePendingItems } from "./composables/usePendingItems";
import { useTheme } from "./composables/useTheme";
import { REPLAY_EVENT } from "./directives/scramble";
import { SPRINGS, SpringGroup } from "./utils/spring";
import AuthGate from "./components/AuthGate.vue";
import BootSplash from "./components/BootSplash.vue";
import MessageBox from "./components/MessageBox.vue";
import QuickNoteDialog from "./components/QuickNoteDialog.vue";
import RollingNumber from "./components/RollingNumber.vue";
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

/** 开场结束后外壳入场动画（三色条、页签、页内各块）播放多久；之后摘掉 app-boot 类。 */
const BOOT_ANIMATION_MS = 1400;

const validPageIds = new Set(PAGES.map((p) => p.id));
const { currentPage, goTo } = useHashPage((pageId) => validPageIds.has(pageId));
const pageComponent = computed(() => PAGE_COMPONENTS[currentPage.value]);

/** 换页方向：1 表示新页面在导航里更靠右（从右侧滑入），-1 表示更靠左（从左侧滑入）。 */
const pageDirection = ref<1 | -1>(1);

watch(currentPage, (next, prev) => {
  const from = PAGES.findIndex((p) => p.id === prev);
  const to = PAGES.findIndex((p) => p.id === next);
  pageDirection.value = to >= from ? 1 : -1;
});

// ---- 可打断物理弹簧页面切换 ----

type PageKey = "x" | "scale" | "opacity";

interface PageMotion {
  spring: SpringGroup<PageKey>;
  done: (() => void) | null;
  /** 正在进出动画途中：用于区分“中途打断平滑接管”和“完整落定后的全新入场”。 */
  inFlight: boolean;
}

const pageMotions = new WeakMap<HTMLElement, PageMotion>();

function applyPageFrame(el: HTMLElement, values: Record<PageKey, number>): void {
  el.style.transform = `translate3d(${values.x.toFixed(2)}px, 0, 0) scale(${values.scale.toFixed(4)})`;
  el.style.opacity = String(Math.min(1, Math.max(0, values.opacity)));
}

/** 弹簧落定后彻底清理内联 transform 与定位，避免残留层叠上下文影响子组件里的 fixed 弹窗或吸顶布局。 */
function clearPageStyles(el: HTMLElement): void {
  el.style.transform = "";
  el.style.opacity = "";
  el.style.willChange = "";
  el.style.position = "";
  el.style.top = "";
  el.style.left = "";
  el.style.right = "";
  el.style.pointerEvents = "";
  el.style.zIndex = "";
}

function getOrCreatePageMotion(el: HTMLElement, initial: Record<PageKey, number>): PageMotion {
  const existing = pageMotions.get(el);
  if (existing) return existing;
  const spring = new SpringGroup<PageKey>(initial, {
    config: SPRINGS.PAGE,
    precisions: { x: 0.2, scale: 0.001, opacity: 0.004 },
    onUpdate: (values) => applyPageFrame(el, values),
  });
  const motion: PageMotion = { spring, done: null, inFlight: false };
  pageMotions.set(el, motion);
  return motion;
}

function onPageEnter(rawEl: Element, done: () => void): void {
  const el = rawEl as HTMLElement;
  const existing = pageMotions.get(el);
  const startX = pageDirection.value * 58;
  const motion = getOrCreatePageMotion(el, { x: startX, scale: 0.988, opacity: 0 });

  // 还原正常文档流：若此前正在退场中途被点回，立刻切回前景并带着当前惯性平滑弹回正中。
  el.style.position = "";
  el.style.top = "";
  el.style.left = "";
  el.style.right = "";
  el.style.pointerEvents = "";
  el.style.zIndex = "1";
  el.style.willChange = "transform, opacity";

  if (!existing || !existing.inFlight) {
    motion.spring.jump({ x: startX, scale: 0.988, opacity: 0 });
  }
  motion.inFlight = true;
  motion.done = done;

  // 新页进入时重播标题解码效果。
  el.querySelector(".page-head h1")?.dispatchEvent(new Event(REPLAY_EVENT));

  motion.spring.setTarget(
    { x: 0, scale: 1, opacity: 1 },
    {
      config: SPRINGS.PAGE,
      onRest: () => {
        if (motion.done === done) {
          motion.done = null;
          motion.inFlight = false;
          clearPageStyles(el);
          done();
        }
      },
    },
  );
}

function onPageLeave(rawEl: Element, done: () => void): void {
  const el = rawEl as HTMLElement;
  const existing = pageMotions.get(el);
  const motion = getOrCreatePageMotion(el, { x: 0, scale: 1, opacity: 1 });

  // 若旧页已经滚动过，先把旧页按当前滚距固定在视口原位，同时让窗口回顶供新页从页首进入。
  const scrollY = window.scrollY;
  el.style.position = "absolute";
  el.style.top = scrollY > 0 ? `${-scrollY}px` : "0";
  el.style.left = "0";
  el.style.right = "0";
  el.style.pointerEvents = "none";
  el.style.zIndex = "0";
  el.style.willChange = "transform, opacity";
  if (scrollY > 0) {
    window.scrollTo({ top: 0, left: 0, behavior: "auto" });
  }

  if (!existing || !existing.inFlight) {
    motion.spring.jump({ x: 0, scale: 1, opacity: 1 });
  }
  motion.inFlight = true;
  motion.done = done;

  const exitX = -pageDirection.value * 48;
  motion.spring.setTarget(
    { x: exitX, scale: 0.985, opacity: 0 },
    {
      // 退场刚度略高，更干脆地让出画面。
      config: { stiffness: 420, damping: 34, mass: 1 },
      onRest: () => {
        if (motion.done === done) {
          motion.done = null;
          motion.inFlight = false;
          clearPageStyles(el);
          done();
        }
      },
    },
  );
}

function onPageCancelled(rawEl: Element): void {
  const el = rawEl as HTMLElement;
  const motion = pageMotions.get(el);
  if (!motion) return;
  // 作废上一次的 done 回调，保留 inFlight 与弹簧当前实时位置/速度，交由下一拍 enter/leave 无缝接管。
  motion.done = null;
}

// ---- 开场 ----

/** 外壳入场动画进行中（三色条长出、页签依次落下、页内各块浮上来）。 */
const booting = ref<boolean>(false);
/** 开场结束时加一：品牌名据此再解一遍码。 */
const bootRound = ref<number>(0);
let bootTimer: number | null = null;

/** 开场演完（或被用户打断跳过 / 本会话已演过）→ 外壳各块开始入场，播完摘掉类，之后的换页不受影响。 */
function onBootDone(): void {
  booting.value = true;
  bootRound.value += 1;
  bootTimer = window.setTimeout(() => {
    booting.value = false;
    bootTimer = null;
  }, BOOT_ANIMATION_MS);
}

// ---- 鉴权闸门状态 ----

/** 启动时先探活一次：200 直接进入看板，401 进入全屏登录闸门，网络异常不强行拦在门外。 */
const authState = ref<"checking" | "locked" | "unlocked">("checking");
/** 锁回闸门时展示的原因（新设备首次访问留空，旧令牌失效或被更换时带提示）。 */
const gateReason = ref<string>("");
/** 刚通过登录闸门解锁进入时跳过 BootSplash，避免连续演两遍开场。 */
const skipBootSplash = ref<boolean>(false);

const {
  total: pendingTotal,
  start: startPending,
  stop: stopPending,
  refresh: refreshPending,
  requestPing,
} = usePendingItems({ autoStart: false });

/** 点顶栏的“待处理”：回到“日程”页，并让那一页的待处理面板滚进视野、亮一下。 */
function goPending(): void {
  goTo("timeline");
  requestPing();
}

const quickNoteVisible = ref(false);
/** 外观：支持单按钮日夜切换（Alt+点击恢复跟随系统），切换时从点击处全屏圆形揭幕。 */
const { mode: themeMode, resolved: themeResolved, setMode: setThemeMode, toggleDayNight } = useTheme();

function onThemeToggle(event: MouseEvent): void {
  const origin = { x: event.clientX, y: event.clientY };
  if (event.altKey) {
    setThemeMode("system", origin);
    return;
  }
  toggleDayNight(origin);
}

/** 快捷录入里“算在哪个端”的选项：固定的“手动”打头，后面是登记过的各端。 */
const quickNoteBranchOptions = ref<Array<{ id: string; label: string }>>([{ id: "operator", label: "手动" }]);

/** 页面向下滚过一点后顶栏收紧并加投影：内容从顶栏下面经过时看得出是两层。 */
const topbarScrolled = ref(false);

function handleWindowScroll(): void {
  topbarScrolled.value = window.scrollY > 4;
}

// ---- 链路灯与本地时钟 ----

const { onServerEvent, linkUp, eventPulse } = useServerEvents();
const clockText = ref<string>("");
const clockFullText = ref<string>("");
let clockTimer: number | null = null;

/** 本地时钟每秒走一次：顶栏显示清爽的 HH:MM，悬停提示保留完整 HH:MM:SS。 */
function tickClock(): void {
  const now = new Date();
  const pad = (n: number): string => String(n).padStart(2, "0");
  const hhmm = `${pad(now.getHours())}:${pad(now.getMinutes())}`;
  clockText.value = hhmm;
  clockFullText.value = `${hhmm}:${pad(now.getSeconds())}`;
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

let unsubscribePresence: (() => void) | null = null;
let appUnmounted = false;

/** 鉴权通过（或免鉴权）后进入看板：按需挂载待处理聚合、各端名登记与实时通知流。 */
function enterDashboard(fromGate: boolean): void {
  skipBootSplash.value = fromGate;
  gateReason.value = "";
  authState.value = "unlocked";
  startPending();
  void loadBranchLabels();
  if (!unsubscribePresence) {
    // 新接入的端只有在上线后才会出现在分支列表里，收到上线变化就重新登记。
    unsubscribePresence = onServerEvent("presence_updated", () => void loadBranchLabels());
  }
  if (fromGate) {
    try {
      window.sessionStorage.setItem("maigo_boot_played", "1");
    } catch {
      // 会话存储不可用时忽略
    }
    onBootDone();
  }
}

/** 收到 401 或手动清掉令牌后锁回全屏登录闸门，同步停掉实时通知与待处理订阅。 */
function lockDashboard(reason: string): void {
  quickNoteVisible.value = false;
  unsubscribePresence?.();
  unsubscribePresence = null;
  stopPending();
  gateReason.value = reason;
  authState.value = "locked";
}

function onGateUnlocked(): void {
  enterDashboard(true);
}

function handleAuthRequired(event: Event): void {
  if (authState.value !== "unlocked") return;
  const detail = (event as CustomEvent<string>).detail;
  lockDashboard(detail || "访问令牌已失效，请重新验证");
}

async function handleTokenChanged(): Promise<void> {
  // 闸门内部解锁流程会自己触发 unlocked，这里只处理在控制台内修改或清除令牌的场景。
  if (authState.value !== "unlocked") return;
  const result = await verifyAuthToken(getStoredToken());
  if (appUnmounted || authState.value !== "unlocked") return;
  if (!result.ok && result.status === 401) {
    lockDashboard("访问令牌已清除或失效，请重新验证");
    return;
  }
  if (result.ok) {
    void loadBranchLabels();
    void refreshPending();
  }
}

/** 启动首帧探测：用当前本地令牌请求轻量状态接口，决定直接进看板还是留在登录闸门。 */
async function probeInitialAuth(): Promise<void> {
  const saved = getStoredToken();
  const result = await verifyAuthToken(saved);
  if (appUnmounted) return;
  if (!result.ok && result.status === 401) {
    gateReason.value = saved ? "本地访问令牌已失效，请重新验证" : "";
    authState.value = "locked";
    return;
  }
  enterDashboard(false);
}

onMounted(() => {
  window.addEventListener(AUTH_REQUIRED_EVENT, handleAuthRequired);
  window.addEventListener(TOKEN_CHANGED_EVENT, handleTokenChanged);
  // 滚动监听只改一个布尔值，用被动监听不挡滚动本身。
  window.addEventListener("scroll", handleWindowScroll, { passive: true });
  handleWindowScroll();
  tickClock();
  clockTimer = window.setInterval(tickClock, 1000);
  void probeInitialAuth();
});
onUnmounted(() => {
  appUnmounted = true;
  unsubscribePresence?.();
  unsubscribePresence = null;
  stopPending();
  window.removeEventListener(AUTH_REQUIRED_EVENT, handleAuthRequired);
  window.removeEventListener(TOKEN_CHANGED_EVENT, handleTokenChanged);
  window.removeEventListener("scroll", handleWindowScroll);
  if (clockTimer !== null) window.clearInterval(clockTimer);
  if (bootTimer !== null) window.clearTimeout(bootTimer);
});
</script>

<style scoped>
.app-shell {
  min-height: 100vh;
}

/* ---- 页首三色条：还原遥测控制台标志性的 5px×3 三色标带（随页面滚走，不占吸顶顶栏高度） ---- */
.stripes {
  display: flex;
  flex-direction: column;
}

.stripes i {
  display: block;
  height: 5px;
  transform-origin: left center;
}

.stripes i:nth-child(1) {
  background: var(--red);
}

.stripes i:nth-child(2) {
  background: var(--mustard);
}

.stripes i:nth-child(3) {
  background: var(--teal);
}

.app-boot .stripes i {
  animation: bar-grow 600ms var(--ease-out) both;
}

.app-boot .stripes i:nth-child(2) {
  animation-delay: 80ms;
}

.app-boot .stripes i:nth-child(3) {
  animation-delay: 160ms;
}

/* ---- 遥测控制台单行顶栏：还原 status.maibot.top 品牌的厚重字标、44px 页签铭牌与线框日夜按钮 ----
   首屏无生硬底线，和底纸浑然一体；向下滚动后切入磨砂半透明吸顶并轻度收紧高度。 */
.topbar {
  position: sticky;
  top: 0;
  z-index: var(--z-sticky);
  display: flex;
  flex-wrap: nowrap;
  align-items: center;
  gap: 20px;
  padding: 16px max(24px, calc((100vw - 1360px) / 2 + 24px)) 10px;
  background: transparent;
  border-bottom: 1px solid transparent;
  transition:
    padding var(--dur-2) var(--ease-out),
    background-color var(--dur-2) var(--ease-std),
    backdrop-filter var(--dur-2) var(--ease-std),
    box-shadow var(--dur-2) var(--ease-std),
    border-color var(--dur-2) var(--ease-std);
}

.topbar.is-scrolled {
  padding-top: 8px;
  padding-bottom: 8px;
  background: var(--topbar-bg);
  backdrop-filter: saturate(1.3) blur(12px);
  border-bottom-color: var(--rule);
  box-shadow: var(--topbar-shadow);
}

.brand {
  flex: none;
  display: flex;
  align-items: baseline;
  gap: 10px;
}

.brand b {
  font-family: var(--font-display);
  font-weight: 700;
  font-size: 38px;
  line-height: 1;
  letter-spacing: 0.02em;
  transition: font-size var(--dur-2) var(--ease-out);
}

.brand span {
  font-size: 14px;
  font-weight: 500;
  color: var(--ink2);
  letter-spacing: 0.1em;
  white-space: nowrap;
  transition: opacity var(--dur-2) var(--ease-std);
}

.topbar.is-scrolled .brand b {
  font-size: 30px;
}

.topbar-nav {
  /* 指示器画在页签底下：容器做定位参考并自成一个层叠上下文。 */
  position: relative;
  isolation: isolate;
  display: flex;
  flex-wrap: nowrap;
  align-items: center;
  gap: 6px;
  min-width: 0;
}

/* 页签铭牌：对齐 status.maibot.top 的厚重卡片与 4px 底刻线；当前页整块反白。 */
.nav-link {
  position: relative;
  flex: none;
  display: inline-flex;
  align-items: center;
  gap: 7px;
  min-height: 42px;
  padding: 0 13px 0 10px;
  border: 0;
  border-bottom: 4px solid var(--rule);
  border-radius: var(--radius);
  background: var(--white);
  font-size: 14px;
  font-weight: 700;
  font-family: inherit;
  color: var(--ink);
  white-space: nowrap;
  cursor: pointer;
  transition:
    background-color var(--dur-1) var(--ease-std),
    color var(--dur-1) var(--ease-std),
    min-height var(--dur-2) var(--ease-out),
    transform var(--dur-2) var(--ease-spring);
}

/* 透明热区桥接：覆盖按钮之间的半个 gap，鼠标横扫过按钮缝隙时悬停态不断裂。 */
.nav-link::before {
  content: "";
  position: absolute;
  inset: 0 -4px;
}

.topbar.is-scrolled .nav-link {
  min-height: 36px;
}

.nav-no {
  font-style: normal;
  font-family: var(--font-mono);
  font-weight: 500;
  font-size: 11.5px;
  color: var(--ink2);
  transition: color var(--dur-1) var(--ease-std);
}

/* 悬停：牌子轻轻上浮；底边刻线由弹簧指示器整条追过来。 */
.nav-link:hover:not(.on) {
  transform: translateY(-2px);
  background: var(--paper);
}

.nav-link:active {
  transform: translateY(1px);
}

.nav-link.on {
  background: var(--ink);
  color: var(--on-ink);
  border-bottom-color: var(--red);
}

.nav-link.on .nav-no {
  color: var(--on-ink-muted);
}

/* 指示器量到位置以后，当前页签自己的橙线让给弹簧指示器。 */
.topbar-nav.has-ind .nav-link.on {
  border-bottom-color: var(--ink);
}

/* 页签牌是不透明的，指示器要压在牌子上面才看得见。 */
.topbar-nav :deep(.slide-ind--underline) {
  z-index: 1;
}

/* 开场时页签从上面依次落下来。 */
.app-boot .nav-link {
  animation: nav-drop 480ms var(--ease-spring) both;
}

.app-boot .nav-link:nth-child(2) {
  animation-delay: 35ms;
}

.app-boot .nav-link:nth-child(3) {
  animation-delay: 70ms;
}

.app-boot .nav-link:nth-child(4) {
  animation-delay: 105ms;
}

.app-boot .nav-link:nth-child(5) {
  animation-delay: 140ms;
}

.app-boot .nav-link:nth-child(6) {
  animation-delay: 175ms;
}

.app-boot .nav-link:nth-child(7) {
  animation-delay: 210ms;
}

.app-boot .nav-link:nth-child(n + 8) {
  animation-delay: 245ms;
}

@keyframes nav-drop {
  from {
    opacity: 0;
    transform: translateY(-10px);
  }

  to {
    opacity: 1;
    transform: none;
  }
}

.topbar-right {
  margin-left: auto;
  flex: none;
  display: flex;
  align-items: center;
  gap: 10px;
}

/* ---- 链路灯 + 时钟（对齐 .upd） ---- */
.link {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 13px;
  color: var(--ink2);
  white-space: nowrap;
}

.link-dot {
  width: 8px;
  height: 8px;
  border-radius: 50%;
  background: var(--mute);
  transition:
    background-color var(--dur-2) var(--ease-std),
    box-shadow var(--dur-2) var(--ease-std);
}

/* 连着时绿灯；每次换 key（收到一帧事件）重建元素，闪一下亮光。 */
.link.up .link-dot {
  background: var(--live-green);
  box-shadow: 0 0 8px rgba(88, 184, 104, 0.8);
  animation: link-flash 700ms var(--ease-out);
}

@keyframes link-flash {
  0% {
    transform: scale(1.9);
    box-shadow: 0 0 18px 4px rgba(88, 184, 104, 0.9);
  }

  100% {
    transform: scale(1);
    box-shadow: 0 0 8px rgba(88, 184, 104, 0.8);
  }
}

.link-clock {
  font-size: 13px;
  color: var(--ink2);
  letter-spacing: 0.02em;
}

.link-warn {
  font-size: 11.5px;
  color: var(--red);
  font-weight: 600;
}

/* ---- 日夜切换单按钮（对齐 status.maibot.top 的 .mode 线框按钮） ---- */
.mode-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  flex-shrink: 0;
  min-height: 40px;
  padding: 0 14px;
  background: transparent;
  color: var(--ink);
  border: 1px solid var(--ink);
  border-radius: var(--radius);
  font-family: inherit;
  font-size: 14px;
  font-weight: 500;
  white-space: nowrap;
  cursor: pointer;
  transition:
    background-color var(--dur-1) var(--ease-std),
    color var(--dur-1) var(--ease-std),
    min-height var(--dur-2) var(--ease-out),
    transform var(--dur-1) var(--ease-std);
}

.mode-btn:hover {
  background: var(--ink);
  color: var(--on-ink);
}

.mode-btn:active {
  transform: translateY(1px) scale(0.98);
}

.topbar.is-scrolled .mode-btn {
  min-height: 36px;
}

.btn-top {
  min-height: 40px;
  padding: 0 14px;
  font-size: 14px;
  transition:
    min-height var(--dur-2) var(--ease-out),
    background-color var(--dur-1) var(--ease-std),
    box-shadow var(--dur-2) var(--ease-std),
    transform var(--dur-1) var(--ease-std);
}

.topbar.is-scrolled .btn-top {
  min-height: 36px;
}

/* “待处理”做成与页签等高的琥珀铭牌按钮：数字是滚动的里程表，悬停时底色加深。 */
.attention {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  flex-shrink: 0;
  gap: 5px;
  min-height: 40px;
  border: 1px solid var(--amber-rule);
  background: var(--amber-soft);
  font-family: inherit;
  font-size: 13px;
  font-weight: 650;
  padding: 0 10px;
  border-radius: var(--radius);
  cursor: pointer;
  transition:
    background-color var(--dur-1) var(--ease-std),
    min-height var(--dur-2) var(--ease-out),
    transform var(--dur-2) var(--ease-spring);
}

.topbar.is-scrolled .attention {
  min-height: 36px;
}

.attention:hover {
  transform: translateY(-1px);
  background: var(--amber-rule);
}

.attention-num {
  font-size: 18px;
  line-height: 1;
}

/* ---- 页面舞台：提供相对定位参考，供退场页面绝对定位叠层滑走而不阻塞新页 ---- */
.page-stage {
  position: relative;
  min-height: calc(100vh - 76px);
}

/* 稍窄桌面屏：先收起品牌副标题，仍完整保留 8 个页签铭牌与右侧单行排布。 */
@media (max-width: 1280px) {
  .brand span {
    display: none;
  }

  .topbar {
    gap: 14px;
  }
}

/* 中等宽度屏幕：隐藏导航数字前缀以尽量保持单行不折行。 */
@media (max-width: 1120px) {
  .nav-no {
    display: none;
  }

  .nav-link {
    padding: 0 11px;
  }
}

/* 更窄屏幕：允许导航横向轻滚或整体折行，保证小屏可用且不挤坏按钮。 */
@media (max-width: 960px) {
  .topbar {
    flex-wrap: wrap;
    gap: 8px 12px;
    padding: 10px 16px;
  }

  .topbar-nav {
    order: 3;
    flex-basis: 100%;
    overflow-x: auto;
    padding-bottom: 2px;
  }

  .link-clock {
    display: none;
  }
}
</style>
