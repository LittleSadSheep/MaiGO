<template>
  <div class="panel">
    <h3 class="panel-title">正在运行的场次</h3>
    <div v-if="loadError" class="error-line">
      <span class="muted">{{ loadError }}</span>
      <button class="btn btn-quiet" type="button" @click="reload">重试</button>
    </div>
    <p v-else-if="!sessions.length" class="muted">现在没有正在运行的场次。</p>

    <!-- 场次开播、结束时不凭空出现或消失：新场次落进来，结束的淡出，其余平滑补位。 -->
    <TransitionGroup name="list" tag="div" class="sessions">
      <div v-for="session in sessions" :key="session.checkout_id" class="session-block">
        <div class="session-head">
          <b class="session-name">{{ branchName(session.branch_id) }}</b>
          <span v-if="session.save_id" class="muted">存档 {{ session.save_id }}</span>
          <!-- 红色标签只给正在进行的事：按存档运行和直播/彩排中都用它 -->
          <span class="tag tag-red">{{ runningLabel(session) }}</span>
          <span class="muted">{{ elapsedPrefix(session) }} {{ elapsedText(session) }}</span>
          <span v-if="pendingCount(session.checkout_id) > 0" class="muted">信令 {{ pendingCount(session.checkout_id) }} 条待处理</span>
        </div>

        <div v-if="signalError" class="error-line">
          <span class="muted">{{ signalError }}</span>
          <button class="btn btn-quiet" type="button" @click="reloadSignals">重试</button>
        </div>
        <p v-else-if="!signalsOf(session.checkout_id).length" class="muted">这一场还没有信令。</p>
        <ul v-else class="sig-list">
          <li v-for="sig in signalsOf(session.checkout_id)" :key="sig.id" class="sig-row">
            <time class="sig-time">{{ formatClock(sig.created_at_ms) }}</time>
            <span><SourceMark :branch-id="sig.source_branch" /></span>
            <!-- 箭头与去向两格始终渲染，保证各列对齐；去向为空时留空 -->
            <span class="arr">{{ sig.target_branch ? "→" : "" }}</span>
            <span><SourceMark v-if="sig.target_branch" :branch-id="sig.target_branch" /></span>
            <span><span class="tag">{{ signalStatusLabel(sig.status) }}</span></span>
            <span class="sig-body">
              <span class="sig-meta">
                {{ sig.requester ? `${sig.requester}拜托` : signalKindLabel(sig.kind) }}
                <template v-if="sig.requester">（{{ signalKindLabel(sig.kind) }}）</template>
              </span>
              <span class="speech sig-content">{{ sig.content }}</span>
            </span>
          </li>
        </ul>
      </div>
    </TransitionGroup>
  </div>
</template>

<script setup lang="ts">
/** 正在运行的场次：每个活跃场次一块，头部是端名、运行状态和已播时长，
 * 下面按时间列出这一场的双向信令。数据只在实时通知到达时重新拉取：
 * session_signal / signal_updated 刷新信令，presence_updated 刷新场次列表；
 * 每秒定时器只更新“已播时长”的本地显示，不发任何请求。
 */
import { onActivated, onDeactivated, onMounted, onUnmounted, ref } from "vue";
import { getTimeline, listSessionSignals } from "../../api/endpoints";
import type { CheckoutSession, SessionSignal } from "../../api/types";
import { branchName, sessionKindLabel, signalKindLabel, signalStatusLabel } from "../../constants/labels";
import { useServerEvents } from "../../composables/useServerEvents";
import SourceMark from "../../components/SourceMark.vue";

const { onServerEvent } = useServerEvents();

const sessions = ref<CheckoutSession[]>([]);
const signalsByCheckout = ref<Record<string, SessionSignal[]>>({});
const loadError = ref("");
const signalError = ref("");
/** 场次“已播时长”显示用的当前时刻；每秒翻动一次，仅影响显示。 */
const nowMs = ref<number>(Date.now());
let displayTimer: number | null = null;

async function reload(): Promise<void> {
  try {
    // 本组件只关心活跃场次；limit_events 压到 1，避免每次都白取几十条原始事件。
    const res = await getTimeline({ limit_events: 1 });
    sessions.value = res.active_sessions;
    loadError.value = "";
    await reloadSignals();
  } catch (error) {
    loadError.value = `取不到正在运行的场次：${error instanceof Error ? error.message : String(error)}`;
  }
}

async function reloadSignals(): Promise<void> {
  signalError.value = "";
  const next: Record<string, SessionSignal[]> = {};
  try {
    for (const session of sessions.value) {
      const res = await listSessionSignals(session.checkout_id);
      next[session.checkout_id] = res.signals;
    }
    signalsByCheckout.value = next;
  } catch (error) {
    signalError.value = `取不到这一场的信令：${error instanceof Error ? error.message : String(error)}`;
  }
}

function signalsOf(checkoutId: string): SessionSignal[] {
  return signalsByCheckout.value[checkoutId] ?? [];
}

function pendingCount(checkoutId: string): number {
  return signalsOf(checkoutId).filter((sig) => sig.status === "pending").length;
}

/** 场次标题旁的状态词：按存档运行的游戏宿主与直播/彩排场次措辞不同。 */
function runningLabel(session: CheckoutSession): string {
  if (session.save_id) return "运行中";
  return `${sessionKindLabel(session.kind)}中`;
}

function elapsedPrefix(session: CheckoutSession): string {
  return session.save_id ? "已运行" : "已播";
}

/** 已播时长 HH:MM:SS：从签出时刻算到本地显示时刻。 */
function elapsedText(session: CheckoutSession): string {
  const totalSeconds = Math.max(0, Math.floor((nowMs.value - session.started_at_ms) / 1000));
  const hours = Math.floor(totalSeconds / 3600);
  const minutes = Math.floor((totalSeconds % 3600) / 60);
  const seconds = totalSeconds % 60;
  const pad = (n: number): string => String(n).padStart(2, "0");
  return `${pad(hours)}:${pad(minutes)}:${pad(seconds)}`;
}

/** 信令行的时刻只显示时:分，完整时间戳在排障时看 formatMs 的其他位置即可。 */
function formatClock(ts: number): string {
  return new Date(ts).toLocaleTimeString("zh-CN", { hour12: false, hour: "2-digit", minute: "2-digit" });
}

// 页面被 keep-alive 保活：切到别的页面时 onUnmounted 不会执行，
// 因此计时器与订阅的启停都挂在激活/停用钩子上，离开本页就完全停下来。
const offHandlers: Array<() => void> = [];

/** 页面激活（首次挂载或从别的页面切回来）：取一次数、启动计时器、订阅实时通知。 */
function activate(): void {
  void reload();
  // 每秒翻动显示时刻，让“已播 00:41:07”走起来；这是纯显示，不是接口轮询。
  if (displayTimer === null) {
    displayTimer = window.setInterval(() => {
      nowMs.value = Date.now();
    }, 1000);
  }
  // 实时通知驱动刷新：信令变化只刷信令，上下线变化连场次列表一起刷。
  if (offHandlers.length === 0) {
    offHandlers.push(
      onServerEvent("session_signal", () => {
        void reloadSignals();
      }),
      onServerEvent("signal_updated", () => {
        void reloadSignals();
      }),
      onServerEvent("presence_updated", () => {
        void reload();
      }),
    );
  }
}

/** 页面停用（切到别的页面）：停掉计时器并取消订阅，后台不再取数。 */
function deactivate(): void {
  if (displayTimer !== null) {
    window.clearInterval(displayTimer);
    displayTimer = null;
  }
  for (const off of offHandlers) off();
  offHandlers.length = 0;
}

onMounted(activate);
onActivated(activate);
onDeactivated(deactivate);
onUnmounted(deactivate);
</script>

<style scoped>
.sessions {
  /* 离开列表的场次要脱离文档流（见 .list-leave-active），容器得是定位参考。 */
  position: relative;
}

.session-block {
  padding: 10px 0 4px;
}

.session-block + .session-block {
  border-top: 1px solid var(--rule);
}

.session-head {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 8px 10px;
  font-size: var(--font-size-base);
}

.session-name {
  font-weight: 650;
}

/* 信令行：时刻 / 来源方标 / 箭头 / 去向方标 / 状态标签 / 内容 */
.sig-list {
  list-style: none;
  margin: 4px 0 0;
  padding: 0;
}

.sig-row {
  display: grid;
  grid-template-columns: 44px 22px 16px 22px 72px minmax(0, 1fr);
  gap: 0 6px;
  padding: 8px 0;
  border-top: 1px solid var(--rule);
  font-size: var(--font-size-base);
  line-height: 1.6;
  align-items: baseline;
}

.sig-time {
  color: var(--ink2);
  font-size: var(--font-size-sm);
}

.arr {
  color: var(--ink2);
  text-align: center;
}

.sig-body {
  display: flex;
  flex-direction: column;
  min-width: 0;
}

.sig-meta {
  font-size: var(--font-size-sm);
  color: var(--ink2);
}

.sig-content {
  font-size: 16.5px;
  overflow-wrap: anywhere;
}

.error-line {
  display: flex;
  align-items: baseline;
  gap: 8px;
  padding: 6px 0;
}
</style>
