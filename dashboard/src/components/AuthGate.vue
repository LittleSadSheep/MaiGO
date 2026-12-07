<template>
  <!-- 全屏遥测安全登录闸门：令牌校验通过前不渲染看板主体，避免跨设备未鉴权时满屏 401 报错。 -->
  <div class="gate-root" :class="{ 'is-leaving': leaving }">
    <!-- 顶部全宽三色信号条（橙 / 芥末黄 / 青），持续扫过一道高光。 -->
    <div class="gate-stripes" aria-hidden="true"></div>

    <!-- 居中闸门舞台：底部叠加 3D 透视流动网格地板，右上角保留轻量日夜外观切换。 -->
    <div class="gate-stage">
      <button
        class="gate-mode"
        type="button"
        :aria-label="themeResolved === 'dark' ? '切换为日间外观' : '切换为夜间外观'"
        @click="onThemeToggle($event)"
      >
        {{ themeResolved === "dark" ? "日间" : "夜间" }}
      </button>

      <form
        ref="boxEl"
        class="gbox"
        :class="{ 'is-shake': shaking }"
        autocomplete="off"
        @submit.prevent="submit"
      >
        <!-- 卡顶三段色标 -->
        <div class="sig" aria-hidden="true"><i></i><i></i><i></i></div>

        <h1><span v-scramble>MAI</span><em>GO</em></h1>
        <div class="sub">跨端记忆 · 日常时间线控制台</div>

        <div class="lock" :class="phaseClass" role="status" aria-live="polite">
          <i></i>
          <span>{{ statusText }}</span>
        </div>

        <label class="gfield">
          <span class="gprompt" aria-hidden="true">&gt;</span>
          <input
            ref="inputEl"
            v-model="tokenInput"
            :type="showToken ? 'text' : 'password'"
            name="bearer_token"
            placeholder="访问令牌 / BEARER_TOKEN"
            autocomplete="current-password"
            spellcheck="false"
            autocapitalize="off"
            :disabled="busy || granted"
          />
          <button
            v-if="tokenInput.length > 0"
            class="gtoggle"
            type="button"
            :disabled="busy || granted"
            :aria-label="showToken ? '隐藏令牌' : '显示令牌'"
            @click="showToken = !showToken"
          >
            {{ showToken ? "隐" : "显" }}
          </button>
          <span class="gcursor" aria-hidden="true"></span>
        </label>

        <button class="go" type="submit" :disabled="busy || granted">
          {{ granted ? "已 解 锁" : busy ? "校 验 中 …" : "解 锁" }}
        </button>

        <div class="msg" role="alert">{{ messageText }}</div>

        <div v-if="logLines.length > 0" class="log" aria-live="polite">
          <div v-for="(line, idx) in logLines" :key="idx">
            <span>&gt; {{ line.text }}</span>
            <b v-if="line.ok"> OK</b>
          </div>
        </div>

        <div class="foot">
          <span>RESTRICTED AREA · 未授权访问将被拦截</span>
          <span>{{ clockText }}</span>
        </div>
      </form>
    </div>
  </div>
</template>

<script setup lang="ts">
/** 全屏鉴权登录闸门：
 *  触发条件：启动探测 /api/v1/dashboard/status 返回 401，或会话运行途中令牌失效收到 401。
 *  顺序：用户输入 Bearer 令牌 -> 携带令牌探活校验 -> 失败则抖动提示并保持留在闸门 ->
 *  通过则写入 localStorage、顺序播放遥测解锁日志、淡出闸门并通知 App.vue 挂载控制台主体。
 */
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from "vue";
import { setStoredToken, verifyAuthToken } from "../api/client";
import { useTheme } from "../composables/useTheme";

interface LogEntry {
  text: string;
  ok: boolean;
}

const props = defineProps<{
  /** 从外部传入的锁定原因（例如本地旧令牌已失效或被切换），为空时保持干净等待态。 */
  reason?: string;
}>();

const emit = defineEmits<{
  /** 令牌核验通过且退场动画播放完毕，通知外壳挂载看板主体。 */
  unlocked: [];
}>();

const UNLOCK_STEPS = ["访问令牌校验 ...", "同步各端在线状态 ...", "挂载实时通知流 ...", "点亮记忆控制台 ..."];

const { resolved: themeResolved, setMode: setThemeMode, toggleDayNight } = useTheme();
const boxEl = ref<HTMLFormElement | null>(null);
const inputEl = ref<HTMLInputElement | null>(null);

const tokenInput = ref<string>("");
const showToken = ref<boolean>(false);
const busy = ref<boolean>(false);
const granted = ref<boolean>(false);
const leaving = ref<boolean>(false);
const shaking = ref<boolean>(false);
const phase = ref<"idle" | "checking" | "denied" | "granted">("idle");
const errorMessage = ref<string>("");
const logLines = ref<LogEntry[]>([]);
const clockText = ref<string>("");

let clockTimer: number | null = null;
let shakeTimer: number | null = null;
let unmounted = false;

const phaseClass = computed(() => `phase-${phase.value}`);

const statusText = computed(() => {
  if (phase.value === "checking") return "HANDSHAKE · 正在校验访问令牌";
  if (phase.value === "denied") return "LOCKED · 等待有效访问令牌";
  if (phase.value === "granted") return "ACCESS GRANTED · 身份校验通过";
  return "SECURE CHANNEL · 等待令牌校验";
});

const messageText = computed(() => {
  if (errorMessage.value) return errorMessage.value;
  if (props.reason) return `// ${props.reason}`;
  return "";
});

function tickClock(): void {
  clockText.value = new Date().toLocaleTimeString("zh-CN", { hour12: false });
}

function onThemeToggle(event: MouseEvent): void {
  const origin = { x: event.clientX, y: event.clientY };
  if (event.altKey) {
    setThemeMode("system", origin);
    return;
  }
  toggleDayNight(origin);
}

function triggerShake(): void {
  shaking.value = false;
  if (shakeTimer !== null) {
    window.clearTimeout(shakeTimer);
    shakeTimer = null;
  }
  // 强制回流以重播抖动关键帧，连续输错时每次都有清晰触觉反馈。
  void boxEl.value?.offsetWidth;
  shaking.value = true;
  shakeTimer = window.setTimeout(() => {
    shaking.value = false;
    shakeTimer = null;
  }, 440);
}

function fail(detail: string): void {
  busy.value = false;
  phase.value = "denied";
  errorMessage.value = `✕ ${detail}`;
  logLines.value = [];
  triggerShake();
  void nextTick(() => {
    inputEl.value?.focus();
    inputEl.value?.select();
  });
}

function waitMs(ms: number): Promise<void> {
  return new Promise((resolve) => window.setTimeout(resolve, ms));
}

async function submit(): Promise<void> {
  if (busy.value || granted.value) return;
  const candidate = tokenInput.value.trim();
  if (!candidate) {
    fail("请输入访问令牌");
    return;
  }

  busy.value = true;
  phase.value = "checking";
  errorMessage.value = "";
  logLines.value = [{ text: "建立安全链路 ...", ok: false }];

  const result = await verifyAuthToken(candidate);
  if (unmounted) return;

  if (!result.ok) {
    const msg =
      result.status === 401
        ? `${result.detail} · ACCESS DENIED`
        : result.status === 429
          ? "尝试次数过多，请稍后再试"
          : result.detail;
    fail(msg);
    return;
  }

  // 验证通过后立刻落盘令牌，保证控制台挂载瞬间所有接口与 SSE 均可携带新令牌。
  setStoredToken(candidate);
  granted.value = true;
  phase.value = "granted";
  errorMessage.value = "";

  const reduced = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  const stepDelay = reduced ? 0 : 115;

  for (const text of UNLOCK_STEPS) {
    logLines.value = [...logLines.value, { text, ok: true }];
    if (stepDelay > 0) {
      await waitMs(stepDelay);
      if (unmounted) return;
    }
  }

  leaving.value = true;
  await waitMs(reduced ? 40 : 440);
  if (!unmounted) {
    emit("unlocked");
  }
}

watch(
  () => props.reason,
  () => {
    // 若运行中途从控制台重新锁回，清掉上次残留错误，展示本次锁定原因。
    errorMessage.value = "";
    phase.value = "idle";
  },
);

onMounted(() => {
  tickClock();
  clockTimer = window.setInterval(tickClock, 1000);
  void nextTick(() => inputEl.value?.focus());
});

onUnmounted(() => {
  unmounted = true;
  if (clockTimer !== null) window.clearInterval(clockTimer);
  if (shakeTimer !== null) window.clearTimeout(shakeTimer);
});
</script>

<style scoped>
.gate-root {
  position: relative;
  min-height: 100vh;
  display: flex;
  flex-direction: column;
}

.gate-root.is-leaving {
  animation: gate-fade-out 460ms var(--ease-out) forwards;
}

/* 顶部全宽三色信号条（6px × 3 = 18px），叠加高光缓慢扫过。 */
.gate-stripes {
  position: sticky;
  top: 0;
  z-index: var(--z-sticky);
  height: 18px;
  overflow: hidden;
  background: linear-gradient(var(--red) 0 6px, var(--mustard) 6px 12px, var(--teal) 12px 18px);
}

.gate-stripes::after {
  content: "";
  position: absolute;
  inset: 0;
  width: 30%;
  background: linear-gradient(90deg, transparent, rgba(255, 255, 255, 0.36), transparent);
  mix-blend-mode: overlay;
  animation: gate-sweep 6s linear infinite;
}

/* 全屏闸门舞台与 3D 透视流动网格地板。 */
.gate-stage {
  position: relative;
  flex: 1;
  min-height: calc(100vh - 18px);
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 24px;
  overflow: hidden;
}

.gate-stage::before {
  content: "";
  position: absolute;
  inset: -50%;
  background-image:
    linear-gradient(var(--rule) 1px, transparent 1px),
    linear-gradient(90deg, var(--rule) 1px, transparent 1px);
  background-size: 48px 48px;
  transform: perspective(600px) rotateX(58deg);
  transform-origin: center 30%;
  opacity: 0.48;
  animation: gate-floor 14s linear infinite;
  mask-image: radial-gradient(ellipse at center, #000 20%, transparent 70%);
  -webkit-mask-image: radial-gradient(ellipse at center, #000 20%, transparent 70%);
  pointer-events: none;
}

/* 角落轻量的外观切换：悬停高亮用橙色描边与字色，避免日夜渐变过渡中途前景背景色交叉发灰。 */
.gate-mode {
  position: absolute;
  top: 18px;
  right: 22px;
  z-index: 2;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  height: 32px;
  padding: 0 12px;
  border: 1px solid var(--rule-strong);
  border-radius: var(--radius);
  background: color-mix(in srgb, var(--white) 86%, transparent);
  color: var(--ink);
  font: 600 12px var(--font-sans);
  cursor: pointer;
  backdrop-filter: blur(6px);
  transition:
    background-color var(--dur-1) var(--ease-std),
    color var(--dur-1) var(--ease-std),
    border-color var(--dur-1) var(--ease-std),
    transform var(--dur-1) var(--ease-out);
}

@media (hover: hover) {
  .gate-mode:hover {
    background: var(--white);
    border-color: var(--red);
    color: var(--red);
  }
}

.gate-mode:active {
  transform: translateY(1px) scale(0.98);
}

/* 核心仪表舱卡片：两种外观下都保持深色仪表舱，配极细水平 CRT 扫描线。 */
.gbox {
  position: relative;
  z-index: 1;
  width: min(560px, 100%);
  background: var(--deck);
  border-radius: 10px;
  padding: 38px 36px 30px;
  color: var(--deck-ink);
  overflow: hidden;
  box-shadow:
    inset 0 3px 0 rgba(0, 0, 0, 0.45),
    inset 0 0 0 1px var(--deck-line),
    0 30px 80px rgba(0, 0, 0, 0.45);
  animation: gate-enter 420ms var(--ease-out) both;
}

.gbox::before {
  content: "";
  position: absolute;
  inset: 0;
  pointer-events: none;
  background: repeating-linear-gradient(0deg, rgba(255, 255, 255, 0.03) 0 1px, transparent 1px 3px);
}

.gbox.is-shake {
  animation: gate-shake 420ms both;
}

.sig {
  display: flex;
  gap: 4px;
  margin-bottom: 26px;
}

.sig i {
  display: block;
  flex: 1;
  height: 6px;
}

.sig i:nth-child(1) {
  background: var(--deck-hot);
}

.sig i:nth-child(2) {
  background: var(--mustard);
}

.sig i:nth-child(3) {
  background: var(--teal);
}

.gbox h1 {
  margin: 0;
  font: 700 54px/1 var(--font-display);
  font-stretch: condensed;
  letter-spacing: 0.03em;
  color: var(--deck-ink);
}

.gbox h1 em {
  font-style: normal;
  color: var(--deck-hot);
  text-shadow: 0 0 24px rgba(236, 106, 50, 0.48);
}

.sub {
  margin-top: 8px;
  color: var(--deck-soft);
  font-size: 13px;
  letter-spacing: 0.18em;
}

.lock {
  display: flex;
  align-items: center;
  gap: 10px;
  margin: 28px 0 14px;
  color: var(--deck-soft);
  font: 12.5px var(--font-mono);
}

.lock i {
  flex: none;
  width: 8px;
  height: 8px;
  border-radius: 50%;
  background: var(--deck-hot);
  box-shadow: 0 0 10px rgba(236, 106, 50, 0.9);
  animation: gate-pulse 1.2s ease-in-out infinite;
  transition:
    background-color var(--dur-2) var(--ease-std),
    box-shadow var(--dur-2) var(--ease-std);
}

.lock.phase-checking i {
  background: var(--mustard);
  box-shadow: 0 0 10px rgba(226, 176, 60, 0.9);
}

.lock.phase-granted {
  color: #8fd39a;
}

.lock.phase-granted i {
  background: var(--live-green);
  box-shadow: 0 0 10px rgba(88, 184, 104, 0.95);
  animation: none;
}

/* 底部下划线式终端输入行 */
.gfield {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 6px 0;
  border-bottom: 2px solid var(--deck-line);
  transition: border-color var(--dur-2) var(--ease-std);
}

.gfield:focus-within {
  border-color: var(--deck-hot);
}

.gprompt {
  flex: none;
  width: 20px;
  font: 600 22px/1 var(--font-mono);
  color: var(--deck-hot);
}

.gfield input {
  flex: 1;
  min-width: 0;
  padding: 6px 0;
  border: 0;
  border-radius: 0;
  background: transparent;
  box-shadow: none;
  color: var(--deck-ink);
  font: 500 20px/1.3 var(--font-mono);
  letter-spacing: 0.16em;
  outline: none;
}

.gfield input::placeholder {
  color: rgba(185, 166, 138, 0.45);
  letter-spacing: 0.1em;
}

.gfield input:focus {
  border: 0;
  box-shadow: none;
}

.gtoggle {
  flex: none;
  padding: 2px 6px;
  border: 1px solid var(--deck-line);
  border-radius: 3px;
  background: transparent;
  color: var(--deck-soft);
  font: 500 11.5px/1.3 var(--font-mono);
  cursor: pointer;
  transition:
    color var(--dur-1) var(--ease-std),
    border-color var(--dur-1) var(--ease-std);
}

.gtoggle:hover:not(:disabled) {
  color: var(--deck-ink);
  border-color: var(--deck-soft);
}

.gcursor {
  flex: none;
  display: inline-block;
  width: 9px;
  height: 1.15em;
  background: var(--deck-hot);
  animation: gate-blink 1s steps(1) infinite;
}

/* 通栏橙色解锁按钮 + 表面周期光泽扫过 */
.go {
  position: relative;
  overflow: hidden;
  width: 100%;
  min-height: 50px;
  margin-top: 24px;
  border: 0;
  border-radius: 4px;
  background: var(--deck-hot);
  color: #fff;
  font: 700 16px var(--font-sans);
  letter-spacing: 0.3em;
  text-indent: 0.3em;
  cursor: pointer;
  transition:
    filter var(--dur-1) var(--ease-std),
    transform var(--dur-1) var(--ease-out);
}

.go::after {
  content: "";
  position: absolute;
  top: 0;
  bottom: 0;
  left: 0;
  width: 40%;
  background: linear-gradient(90deg, transparent, rgba(255, 255, 255, 0.34), transparent);
  animation: gate-sweep 2.4s linear infinite;
  pointer-events: none;
}

.go:hover:not(:disabled) {
  filter: brightness(1.07);
}

.go:active:not(:disabled) {
  transform: translateY(1px) scale(0.992);
}

.go:disabled {
  filter: grayscale(0.55) brightness(0.75);
  cursor: wait;
}

.go:disabled::after {
  animation: none;
  opacity: 0;
}

.msg {
  min-height: 20px;
  margin-top: 14px;
  font: 12.5px/1.5 var(--font-mono);
  color: var(--deck-hot);
}

.log {
  margin-top: 6px;
  font: 12.5px/1.8 var(--font-mono);
  color: var(--deck-soft);
}

.log div {
  animation: gate-log-in 240ms var(--ease-out) both;
}

.log b {
  color: #8fd39a;
  font-weight: 600;
}

.foot {
  margin-top: 18px;
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 12px;
  color: rgba(185, 166, 138, 0.62);
  font: 11.5px var(--font-mono);
}

@keyframes gate-sweep {
  from {
    transform: translateX(-120%);
  }
  to {
    transform: translateX(380%);
  }
}

@keyframes gate-floor {
  to {
    background-position: 0 480px, 0 0;
  }
}

@keyframes gate-pulse {
  50% {
    opacity: 0.35;
  }
}

@keyframes gate-blink {
  50% {
    opacity: 0;
  }
}

@keyframes gate-enter {
  from {
    opacity: 0;
    transform: translateY(16px) scale(0.98);
  }
}

@keyframes gate-shake {
  20%,
  60% {
    transform: translateX(-10px);
  }
  40%,
  80% {
    transform: translateX(10px);
  }
}

@keyframes gate-log-in {
  from {
    opacity: 0;
    transform: translateX(22px);
  }
}

@keyframes gate-fade-out {
  to {
    opacity: 0;
    transform: scale(0.97);
    filter: blur(4px);
  }
}

@media (max-width: 560px) {
  .gate-stage {
    padding: 16px;
  }

  .gate-mode {
    top: 12px;
    right: 14px;
  }

  .gbox {
    padding: 28px 22px 24px;
  }

  .gbox h1 {
    font-size: 44px;
  }

  .gfield input {
    /* 移动端保持 >= 16px，避免 iOS 聚焦输入框时强制缩放视口。 */
    font-size: 16px;
    letter-spacing: 0.08em;
  }

  .foot {
    flex-wrap: wrap;
    font-size: 11px;
  }
}

@media (prefers-reduced-motion: reduce) {
  .gate-stripes::after,
  .gate-stage::before,
  .lock i,
  .gcursor,
  .go::after,
  .gbox,
  .gbox.is-shake,
  .log div,
  .gate-root.is-leaving {
    animation: none;
  }
}
</style>
