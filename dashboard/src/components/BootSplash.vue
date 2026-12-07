<template>
  <!-- 开场：深色仪表底上，品牌名解码出现，几行链路自检日志逐行打出来，进度条走满后
       整块从中间上下裂开退场，露出下面已经渲染好的看板。每个浏览器会话只演一次；
       播放途中随时点击画面或按任意键可立即打断跳过。 -->
  <Transition name="boot">
    <div v-if="visible" class="boot" role="presentation" @pointerdown="skip">
      <div class="boot-inner">
        <div class="boot-stripes"><i></i><i></i><i></i></div>
        <div class="boot-brand">
          <b v-scramble>MAIGO</b>
          <span>跨端记忆 // 日常时间线</span>
        </div>
        <ul class="boot-log">
          <li v-for="(line, index) in shownLines" :key="index">
            <span class="boot-prompt">&gt;</span>
            <span class="boot-text">{{ line }}</span>
            <span class="boot-ok">OK</span>
          </li>
        </ul>
        <div class="boot-bar"><i></i></div>
        <div class="boot-skip mono">点击任意处或按键立即进入</div>
      </div>
      <div class="boot-half top"></div>
      <div class="boot-half bottom"></div>
    </div>
  </Transition>
</template>

<script setup lang="ts">
/** 开场动画。只是“演”，不等真实数据：看板本身在下面照常加载。
 *  播放条件：本会话第一次打开，且用户没有关掉动效；播放途中点击或按任意键立即打断退场。 */
import { onMounted, onUnmounted, ref } from "vue";

const SESSION_KEY = "maigo_boot_played";
/** 自检日志：逐行出现，每行间隔 LINE_INTERVAL_MS。 */
const LINES = ["接入记忆中心", "同步各端在线状态", "载入日内时间线", "校准当前时刻"];
const LINE_INTERVAL_MS = 160;
/** 最后一行打完后再停一会儿，让进度条走满，然后退场。 */
const HOLD_MS = 220;

const emit = defineEmits<{ done: [] }>();

function shouldPlay(): boolean {
  if (window.matchMedia("(prefers-reduced-motion: reduce)").matches) return false;
  try {
    return window.sessionStorage.getItem(SESSION_KEY) !== "1";
  } catch {
    // 会话存储不可用时宁可不演，免得每次刷新都要等一遍。
    return false;
  }
}

const visible = ref<boolean>(shouldPlay());
const shownLines = ref<string[]>([]);
const timers: number[] = [];
let finished = false;

function clearTimers(): void {
  for (const timer of timers) window.clearTimeout(timer);
  timers.length = 0;
}

/** 正常结束或被用户点击/按键打断：立即清定时器、拉起上下闸门并通知外壳。 */
function finish(): void {
  if (finished) return;
  finished = true;
  clearTimers();
  window.removeEventListener("keydown", onKeySkip);
  visible.value = false;
  emit("done");
}

function skip(): void {
  if (!visible.value || finished) return;
  shownLines.value = [...LINES];
  finish();
}

function onKeySkip(event: KeyboardEvent): void {
  // 忽略纯修饰键，按下任意有效键即刻跳过。
  if (event.key === "Shift" || event.key === "Control" || event.key === "Alt" || event.key === "Meta") return;
  skip();
}

onMounted(() => {
  if (!visible.value) {
    finished = true;
    emit("done");
    return;
  }
  try {
    window.sessionStorage.setItem(SESSION_KEY, "1");
  } catch {
    // 记不下来只会让下次刷新再演一遍，不影响使用。
  }
  window.addEventListener("keydown", onKeySkip);
  // 日志逐行出现 → 最后一行之后停一下 → 退场并通知外壳开始各自的入场动画。
  LINES.forEach((line, index) => {
    timers.push(
      window.setTimeout(() => {
        shownLines.value = [...shownLines.value, line];
      }, 240 + index * LINE_INTERVAL_MS),
    );
  });
  timers.push(window.setTimeout(finish, 240 + LINES.length * LINE_INTERVAL_MS + HOLD_MS));
});

onUnmounted(() => {
  clearTimers();
  window.removeEventListener("keydown", onKeySkip);
});
</script>

<style scoped>
.boot {
  position: fixed;
  inset: 0;
  z-index: calc(var(--z-fx) + 1);
  display: flex;
  align-items: center;
  justify-content: center;
  color: var(--deck-ink);
  cursor: pointer;
}

/* 一旦开始退场，立刻放开指针事件，下面已经露出的看板可直接点击。 */
.boot.boot-leave-active {
  pointer-events: none;
}

/* 背板拆成上下两半：退场时各自往外滑走，像控制台的防尘盖打开。 */
.boot-half {
  position: absolute;
  left: 0;
  right: 0;
  height: 50.5%;
  background: var(--deck);
  z-index: 0;
}

.boot-half.top {
  top: 0;
  box-shadow: inset 0 -1px 0 var(--deck-line);
}

.boot-half.bottom {
  bottom: 0;
}

.boot-inner {
  position: relative;
  z-index: 1;
  width: min(460px, calc(100vw - 48px));
}

.boot-stripes {
  display: flex;
  flex-direction: column;
  gap: 0;
  margin-bottom: 18px;
}

.boot-stripes i {
  display: block;
  height: 4px;
  transform-origin: left center;
  animation: bar-grow 480ms var(--ease-out) both;
}

.boot-stripes i:nth-child(1) {
  background: var(--deck-hot);
}

.boot-stripes i:nth-child(2) {
  background: #e2b03c;
  animation-delay: 65ms;
}

.boot-stripes i:nth-child(3) {
  background: #54a8ab;
  animation-delay: 130ms;
}

.boot-brand {
  display: flex;
  align-items: baseline;
  gap: 14px;
}

.boot-brand b {
  font-family: var(--font-display);
  font-weight: 700;
  font-size: 64px;
  line-height: 1;
  letter-spacing: 0.04em;
  color: var(--deck-ink);
  text-shadow: 0 0 28px rgba(240, 170, 70, 0.35);
}

.boot-brand span {
  font-size: 14px;
  color: var(--deck-soft);
  letter-spacing: 0.14em;
}

.boot-log {
  list-style: none;
  margin: 22px 0 18px;
  padding: 0;
  min-height: 96px;
  font-family: var(--font-mono);
  font-size: 13px;
  line-height: 24px;
}

.boot-log li {
  display: flex;
  gap: 10px;
  animation: boot-line 240ms var(--ease-out) both;
}

.boot-prompt {
  color: var(--deck-hot);
}

.boot-text {
  flex: 1;
  color: var(--deck-ink);
}

.boot-ok {
  color: #58b868;
  text-shadow: 0 0 8px rgba(88, 184, 104, 0.7);
}

.boot-bar {
  height: 3px;
  background: var(--deck-line);
  overflow: hidden;
}

.boot-bar i {
  display: block;
  height: 100%;
  background: var(--deck-hot);
  box-shadow: 0 0 12px var(--deck-hot);
  transform-origin: left center;
  animation: bar-grow 1s var(--ease-std) both;
}

.boot-skip {
  margin-top: 12px;
  font-size: 11px;
  color: var(--deck-soft);
  opacity: 0.55;
  letter-spacing: 0.08em;
  text-align: right;
}

@keyframes boot-line {
  from {
    opacity: 0;
    transform: translateX(-10px);
  }

  to {
    opacity: 1;
    transform: none;
  }
}

/* 退场：内容先淡出放大一点，上下两半随后往外滑开。 */
.boot-leave-active {
  transition: opacity 1ms linear 640ms;
}

.boot-leave-active .boot-inner {
  transition:
    opacity 200ms var(--ease-in),
    transform 200ms var(--ease-in);
}

.boot-leave-active .boot-half {
  transition: transform 560ms var(--ease-out) 100ms;
}

.boot-leave-to .boot-inner {
  opacity: 0;
  transform: scale(1.05);
}

.boot-leave-to .boot-half.top {
  transform: translateY(-100%);
}

.boot-leave-to .boot-half.bottom {
  transform: translateY(100%);
}
</style>
