<template>
  <section class="panel">
    <!-- 一次往来都没有：不用画布，直接说明 -->
    <p v-if="!sorted.length" class="muted">这段时间没有往来，没有可以回放的内容。</p>

    <template v-else>
      <div class="rp-bar">
        <button class="btn" type="button" @click="togglePlay">{{ playing ? "暂停" : "播放" }}</button>
        <input
          class="rp-scrub"
          type="range"
          aria-label="回放进度"
          :min="props.sinceMs"
          :max="scrubMaxMs"
          :step="1"
          :value="playheadMs"
          @pointerdown="onScrubStart"
          @input="onScrubInput"
          @change="onScrubEnd"
          @pointerup="onScrubEnd"
        />
        <b class="rp-time">{{ formatClock(playheadMs) }}</b>
        <select v-model.number="speed" class="rp-speed" aria-label="回放速度">
          <option :value="30">30 倍速</option>
          <option :value="60">60 倍速</option>
          <option :value="300">300 倍速</option>
        </select>
        <span class="hint">{{ countText }}</span>
      </div>

      <div class="rp-stage">
        <div>
          <svg class="rp-svg" viewBox="0 0 760 420" role="img" aria-label="各端与 MaiGO 之间往来的回放">
            <!-- 连线：每个端到中心一条，圆点飞行时连线加亮 -->
            <line
              v-for="node in ringNodes"
              :key="node.key"
              class="edge"
              :class="{ hot: hotEdges.has(node.key) }"
              :x1="node.x"
              :y1="node.y"
              :x2="stage.centerX"
              :y2="stage.centerY"
            />
            <!-- 整理一轮：中心散开的圆圈 -->
            <circle
              v-for="pulse in visiblePulses"
              :key="pulse.id"
              class="pulse"
              :cx="stage.centerX"
              :cy="stage.centerY"
              :r="pulse.r"
              :opacity="pulse.opacity"
            />
            <!-- 飞行圆点：位置全部用 SVG 属性给出，不写内联样式 -->
            <circle
              v-for="dot in visibleFlights"
              :key="dot.id"
              class="travel"
              :class="{ fail: dot.bad }"
              :cx="dot.cx"
              :cy="dot.cy"
              :r="5"
            />
            <!-- 节点：小方标加名字；中心是 MaiGO -->
            <g
              v-for="node in laidNodes"
              :key="node.key"
              class="node"
              :class="{ center: node.isCenter, hot: hotNodes.has(node.key) }"
            >
              <rect :x="node.x - node.w / 2" :y="node.y - 22" :width="node.w" height="44" rx="10" />
              <template v-if="node.isCenter">
                <text :x="node.x" :y="node.y + 5" text-anchor="middle">MaiGO</text>
              </template>
              <template v-else>
                <rect class="mark-box" :x="node.x - node.w / 2 + 12" :y="node.y - 9" width="18" height="18" rx="3" />
                <text class="mark-text" :x="node.x - node.w / 2 + 21" :y="node.y + 5" text-anchor="middle">{{ node.mark }}</text>
                <text :x="node.x - node.w / 2 + 38" :y="node.y + 5" text-anchor="start">{{ node.name }}</text>
              </template>
            </g>
          </svg>
          <div class="rp-legend">
            <span>小圆点从端飞向 MaiGO：端发来一次请求</span>
            <span>再从 MaiGO 飞回去：MaiGO 回给它</span>
            <span>红色：被拒或出错</span>
            <span>MaiGO 中心散开一圈：整理了一轮</span>
          </div>
        </div>

        <div class="rp-card">
          <template v-if="current">
            <div>
              <time class="muted">{{ formatClock(current.occurred_ms) }}</time>
              　{{ currentSourceName }}
            </div>
            <div class="lkind">{{ interactionKindLabel(current.kind) }}</div>
            <div class="lsum">{{ current.summary }}</div>
            <span v-if="isBad(current)" class="tag tag-red">{{ resultText(current) }}</span>
            <span v-else class="hint">{{ current.duration_ms }} ms</span>
          </template>
          <span v-else class="hint">拖动进度条，或点“播放”。</span>
        </div>
      </div>
    </template>
  </section>
</template>

<script setup lang="ts">
/** 动画回放：把一段时间里各端与 MaiGO 之间的往来演一遍。
 * 父组件负责取数据；本组件只负责按时间推进回放头、在扫过每条往来时排出一颗圆点或一圈波纹，
 * 并提供播放 / 暂停 / 拖进度 / 换速度。播放头存绝对毫秒时间戳，
 * 因此父组件重新取数据时进度天然按时间对齐，不会乱跳。
 */
import { computed, onUnmounted, ref, watch } from "vue";
import type { InteractionEntry } from "../../api/types";
import { interactionKindLabel, interactionSourceName, interactionStatusLabel } from "../../constants/labels";
import {
  CENTER_KEY,
  STAGE,
  clampMs,
  collectNodes,
  formatClock,
  indexAtTime,
  isBad,
  nodeKeyOf,
  ringPosition,
  sortEntries,
} from "./replayTimeline";
import type { ReplayNode } from "./replayTimeline";

const props = defineProps<{
  /** 这段时间里的往来，顺序不限，组件里自己按时间排。 */
  entries: InteractionEntry[];
  /** 回放范围的起点（毫秒时间戳）。 */
  sinceMs: number;
  /** 回放范围的终点（毫秒时间戳）。 */
  untilMs: number;
  /** 这段时间里的往来总数，可能比传进来的多。 */
  total: number;
  /** 这个视图是不是正显示着；变成 false 时暂停播放、停止重绘。 */
  active: boolean;
}>();

const stage = STAGE;
const stageCenterX = STAGE.centerX;
const stageCenterY = STAGE.centerY;

/** 去程之后隔多久排回应的那颗圆点（毫秒），圆点飞行全程耗时也用它。 */
const DOT_TRAVEL_MS = 520;
/** 回放头扫过之后多久内对应的那一方保持加亮（毫秒，按回放窗口时间计）。 */
const NODE_HOT_MS = 6000;

/** 正在飞行的圆点；位置每帧重算后整组替换，模板直接绑定 SVG 属性。visible 标记是否已出发。 */
interface FlightDot {
  kind: "flight";
  id: number;
  x0: number;
  y0: number;
  x1: number;
  y1: number;
  bornAt: number;
  bad: boolean;
  edgeKey: string;
  cx: number;
  cy: number;
  visible: boolean;
}

/** 整理一轮时从中心散开的圆圈。 */
interface PulseDot {
  kind: "pulse";
  id: number;
  bornAt: number;
  r: number;
  opacity: number;
  visible: boolean;
}

type AnimDot = FlightDot | PulseDot;

// ---- 回放状态 ----

/** 回放头：窗口内的绝对毫秒时间戳。用它而不是相对秒数，是为了数据重取时进度按时间对齐。 */
const playheadMs = ref(props.sinceMs);
const playing = ref(false);
const speed = ref(60);
const dots = ref<AnimDot[]>([]);

/** 已排出圆点的往来下标（排到 sorted 的第几个了）；拖动或换数据时重算。 */
let spawnIndex = -1;
let dotSeq = 0;
let frameId: number | null = null;
let lastFrameTs: number | null = null;
/** 拖动前是否在播：松手后从这里继续。 */
let resumeAfterScrub = false;

// ---- 派生数据 ----

const sorted = computed<InteractionEntry[]>(() => sortEntries(props.entries));
const scrubMaxMs = computed<number>(() => Math.max(props.sinceMs, props.untilMs));

/** 回放头当前所在的往来（最后一个不晚于播放头的），没有则卡片给操作提示。 */
const currentIndex = computed<number>(() => indexAtTime(sorted.value, playheadMs.value));
const current = computed<InteractionEntry | null>(() =>
  currentIndex.value >= 0 ? sorted.value[currentIndex.value] : null,
);
const currentSourceName = computed<string>(() => (current.value ? interactionSourceName(current.value) : ""));

/** 画布节点：中心 + 环上各端，环上节点按首次出现顺序分到椭圆坐标。 */
const laidNodes = computed<Array<ReplayNode & { x: number; y: number; w: number }>>(() => {
  const all = collectNodes(sorted.value);
  const ring = all.filter((n) => !n.isCenter);
  const posByKey = new Map<string, { x: number; y: number }>();
  ring.forEach((n, i) => posByKey.set(n.key, ringPosition(i, ring.length)));
  return all.map((n) => {
    if (n.isCenter) return { ...n, x: stageCenterX, y: stageCenterY, w: 116 };
    const pos = posByKey.get(n.key) ?? { x: stageCenterX, y: stageCenterY };
    // 宽度按名字长度放宽，避免长端名溢出方框
    const w = Math.max(132, n.name.length * 13 + 56);
    // 横向夹在画布之内：环最左、最右的节点离画布边只有几十，名字长一点的方框会被裁掉一条
    const x = Math.min(Math.max(pos.x, w / 2 + 12), stage.width - w / 2 - 12);
    return { ...n, x, y: pos.y, w };
  });
});
const ringNodes = computed(() => laidNodes.value.filter((n) => !n.isCenter));

/** 节点中心坐标表：排圆点时按节点标识查起终点。 */
const nodePos = computed<Map<string, { x: number; y: number }>>(() => {
  const map = new Map<string, { x: number; y: number }>();
  for (const n of laidNodes.value) map.set(n.key, { x: n.x, y: n.y });
  return map;
});

/** 最近 NODE_HOT_MS 窗口时间内有往来的那一方保持加亮。 */
const hotNodes = computed<Set<string>>(() => {
  const set = new Set<string>();
  const list = sorted.value;
  for (let i = currentIndex.value; i >= 0 && list[i].occurred_ms > playheadMs.value - NODE_HOT_MS; i--) {
    set.add(nodeKeyOf(list[i]));
  }
  return set;
});

const countText = computed<string>(() =>
  props.total > sorted.value.length
    ? `只回放最近的 ${sorted.value.length} 次`
    : `回放 ${sorted.value.length} 次往来`,
);

/** 结果标签文字：有状态码带上（"被拒 422"），没有只写状态（"失败"）。 */
function resultText(entry: InteractionEntry): string {
  const label = interactionStatusLabel(entry.status);
  return entry.status_code !== null ? `${label} ${entry.status_code}` : label;
}

// ---- 圆点排出与逐帧更新 ----

/** 回放头扫过一条往来时排出对应的动画：整理一轮是中心散圈，其余是一次请求，
 * 圆点从那一方飞向中心；到了以后再有一颗飞回去，因为每个请求都有回应。被拒或失败的两颗都是红色。 */
function spawn(entry: InteractionEntry, now: number): void {
  if (entry.kind === "synthesis") {
    dotSeq += 1;
    dots.value.push({ kind: "pulse", id: dotSeq, bornAt: now, r: 58, opacity: 1, visible: true });
    return;
  }
  const key = nodeKeyOf(entry);
  const pos = nodePos.value.get(key);
  if (!pos) return;
  const bad = isBad(entry);
  dotSeq += 1;
  dots.value.push({
    kind: "flight",
    id: dotSeq,
    x0: pos.x,
    y0: pos.y,
    x1: stageCenterX,
    y1: stageCenterY,
    bornAt: now,
    bad,
    edgeKey: key,
    cx: pos.x,
    cy: pos.y,
    visible: true,
  });
  // 回应那颗晚一点出发
  dotSeq += 1;
  dots.value.push({
    kind: "flight",
    id: dotSeq,
    x0: stageCenterX,
    y0: stageCenterY,
    x1: pos.x,
    y1: pos.y,
    bornAt: now + 300,
    bad,
    edgeKey: key,
    cx: stageCenterX,
    cy: stageCenterY,
    visible: false,
  });
}

/** 推进一帧：按出生时间算每颗圆点的当前位置、波纹半径与可见标记，淘汰飞完的，整组替换以触发重绘。 */
function updateDots(now: number): void {
  const alive: AnimDot[] = [];
  for (const dot of dots.value) {
    const p = (now - dot.bornAt) / DOT_TRAVEL_MS;
    if (p >= 1) continue;
    if (p < 0) {
      // 回程还没出发：保持不可见
      alive.push({ ...dot, visible: false });
      continue;
    }
    if (dot.kind === "pulse") {
      alive.push({ ...dot, r: 58 + p * 46, opacity: 1 - p, visible: true });
    } else {
      alive.push({
        ...dot,
        cx: dot.x0 + (dot.x1 - dot.x0) * p,
        cy: dot.y0 + (dot.y1 - dot.y0) * p,
        visible: true,
      });
    }
  }
  dots.value = alive;
}

const visibleFlights = computed<FlightDot[]>(() =>
  dots.value.filter((d): d is FlightDot => d.kind === "flight" && d.visible),
);
const visiblePulses = computed<PulseDot[]>(() =>
  dots.value.filter((d): d is PulseDot => d.kind === "pulse" && d.visible),
);

/** 飞行中的圆点占用的连线加亮。 */
const hotEdges = computed<Set<string>>(() => {
  const set = new Set<string>();
  for (const dot of dots.value) {
    if (dot.kind === "flight" && dot.visible) set.add(dot.edgeKey);
  }
  return set;
});

// ---- 帧循环 ----

function frame(now: number): void {
  frameId = null;
  const dtSec = lastFrameTs === null ? 0 : (now - lastFrameTs) / 1000;
  lastFrameTs = now;
  if (playing.value) {
    const prevMs = playheadMs.value;
    let next = prevMs + dtSec * 1000 * speed.value;
    if (next >= scrubMaxMs.value) {
      next = scrubMaxMs.value;
      playing.value = false;
    }
    playheadMs.value = next;
    // 把这次推进扫过的往来依次排出圆点
    const list = sorted.value;
    let i = spawnIndex + 1;
    for (; i < list.length && list[i].occurred_ms <= next; i++) spawn(list[i], now);
    spawnIndex = i - 1;
  }
  updateDots(now);
  // 播放中或还有圆点没飞完就继续排帧；都停了就不再占用动画帧
  if (playing.value || dots.value.length > 0) {
    frameId = requestAnimationFrame(frame);
  } else {
    lastFrameTs = null;
  }
}

function startLoop(): void {
  if (frameId === null) {
    lastFrameTs = null;
    frameId = requestAnimationFrame(frame);
  }
}

function stopLoop(): void {
  if (frameId !== null) {
    cancelAnimationFrame(frameId);
    frameId = null;
  }
  lastFrameTs = null;
}

// ---- 工具栏交互 ----

function togglePlay(): void {
  if (playing.value) {
    playing.value = false;
    return;
  }
  // 已经到头：从头再来
  if (playheadMs.value >= scrubMaxMs.value) playheadMs.value = props.sinceMs;
  startPlayback();
}

function startPlayback(): void {
  spawnIndex = indexAtTime(sorted.value, playheadMs.value);
  playing.value = true;
  startLoop();
}

function onScrubStart(): void {
  // 拖动时暂停，记住是否在播，松手后从新位置继续
  if (playing.value) resumeAfterScrub = true;
  playing.value = false;
}

function onScrubInput(event: Event): void {
  const value = Number((event.target as HTMLInputElement).value);
  playheadMs.value = clampMs(value, props.sinceMs, props.untilMs);
  dots.value = [];
  spawnIndex = indexAtTime(sorted.value, playheadMs.value);
}

function onScrubEnd(): void {
  if (resumeAfterScrub) {
    resumeAfterScrub = false;
    startPlayback();
  }
}

// ---- 外部状态联动 ----

// 数据重取：绝对播放头不动，只钳制回窗口并重设排出指针，正在播放就接着播
watch(
  () => [props.entries, props.sinceMs, props.untilMs] as const,
  () => {
    playheadMs.value = clampMs(playheadMs.value, props.sinceMs, props.untilMs);
    spawnIndex = indexAtTime(sorted.value, playheadMs.value);
  },
);

// 视图不可见：暂停并不再排帧；重新可见时不自动续播，等用户点播放
watch(
  () => props.active,
  (isActive) => {
    if (!isActive) {
      playing.value = false;
      resumeAfterScrub = false;
      stopLoop();
    }
  },
);

onUnmounted(stopLoop);
</script>

<style scoped>
.rp-bar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px 12px;
  padding-bottom: 8px;
  border-bottom: 1px solid var(--rule);
  font-size: var(--font-size-sm);
  color: var(--ink2);
}
.rp-bar input[type="range"] {
  flex: 1 1 240px;
  padding: 0;
  border: 0;
  background: none;
  accent-color: var(--ink);
}
.rp-time {
  font-weight: 650;
}
.rp-stage {
  display: grid;
  grid-template-columns: minmax(0, 1fr) 270px;
  gap: 16px;
  margin-top: 10px;
  align-items: start;
}
.rp-svg {
  width: 100%;
  height: auto;
  display: block;
}
.rp-svg .edge {
  stroke: var(--rule);
  stroke-width: 1.5;
  transition: stroke var(--dur-1) var(--ease-std);
}
.rp-svg .edge.hot {
  stroke: var(--ink);
}
.rp-svg .node rect {
  fill: var(--white);
  stroke: var(--rule);
  stroke-width: 1.5;
  transition:
    fill var(--dur-1) var(--ease-std),
    stroke var(--dur-1) var(--ease-std);
}
.rp-svg .node.hot rect {
  stroke: var(--ink);
  stroke-width: 2.5;
}
.rp-svg .node text {
  font-size: 13px;
  fill: var(--ink);
  font-family: var(--font-sans);
}
.rp-svg .node.center rect {
  fill: var(--ink);
  stroke: var(--ink);
}
.rp-svg .node.center text {
  fill: var(--on-ink);
  font-weight: 650;
}
.rp-svg .node .mark-box {
  fill: var(--soft);
  stroke: none;
}
.rp-svg .node .mark-text {
  font-size: 11px;
  font-weight: 650;
}
.rp-svg .pulse {
  fill: none;
  stroke: var(--ink);
  stroke-width: 2;
}
.rp-svg .travel {
  fill: var(--ink);
}
.rp-svg .travel.fail {
  fill: var(--red);
}
.rp-card {
  padding: 12px 14px;
  border: 1px solid var(--rule);
  border-radius: var(--radius-lg);
  background: var(--soft);
  min-height: 132px;
  font-size: var(--font-size-sm);
  display: grid;
  gap: 6px;
  align-content: start;
}
.rp-card .lsum {
  color: var(--ink);
}
.lkind {
  font-weight: 600;
}
.rp-legend {
  margin-top: 8px;
  font-size: var(--font-size-xs);
  color: var(--ink2);
  display: flex;
  flex-wrap: wrap;
  gap: 4px 16px;
}
@media (max-width: 900px) {
  .rp-stage {
    grid-template-columns: minmax(0, 1fr);
  }
}
</style>
