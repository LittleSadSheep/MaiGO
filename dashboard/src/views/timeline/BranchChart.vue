<template>
  <div>
    <div class="chart">
      <!-- 横轴：全天模式从 04:00 起算，每 2 小时一个刻度；最近 1 小时模式每 15 分钟一刻度。
           当前时刻写在横轴的上半行，单独占一行，不和刻度、事件点叠在一起 -->
      <div class="axis">
        <span class="corner">{{ axisCornerLabel }}</span>
        <div class="cells">
          <svg class="cells-svg">
            <text
              v-for="tick in ticks"
              :key="`${tick.label}-${tick.pct}`"
              class="tick"
              :x="`${tick.pct}%`"
              y="31"
              :text-anchor="tick.anchor"
            >{{ tick.label }}</text>
            <line v-if="nowPct !== null" class="nowline is-live" :x1="`${nowPct}%`" y1="14" :x2="`${nowPct}%`" y2="40" />
            <text
              v-if="nowPct !== null"
              class="now-tip is-live"
              :x="`${nowTipPct}%`"
              y="11"
              :text-anchor="nowTipAnchor"
            >现在 {{ formatHHMM(nowMs ?? 0) }}</text>
          </svg>
        </div>
      </div>

      <div v-for="lane in lanes" :key="lane.branchId" class="lane">
        <div class="name">
          <span class="name-line">
            <!-- 手动行不画状态点；其余行在线/正在运行画实心点，离线画空心点 -->
            <i v-if="lane.hasPresence && !lane.operator" class="light" :class="{ off: !lane.online }"></i>
            <span>{{ lane.name }}</span>
          </span>
          <small v-if="lane.modeLabel">{{ lane.modeLabel }}</small>
        </div>
        <div class="track">
          <svg class="track-svg">
            <!-- 四个时段的底色逐段加深，分界处一条竖线，整点刻度一条浅线 -->
            <rect
              v-for="band in slotBands"
              :key="`band-${lane.branchId}-${band.key}`"
              class="band"
              :class="`band-${band.key}`"
              :x="`${band.leftPct}%`"
              y="0"
              :width="`${band.widthPct}%`"
              height="40"
            />
            <line
              v-for="pct in gridPcts"
              :key="`grid-${lane.branchId}-${pct}`"
              class="gridline"
              :x1="`${pct}%`"
              y1="0"
              :x2="`${pct}%`"
              y2="40"
            />
            <line
              v-for="pct in cutPcts"
              :key="`cut-${lane.branchId}-${pct}`"
              class="cut"
              :x1="`${pct}%`"
              y1="0"
              :x2="`${pct}%`"
              y2="40"
            />
            <!-- 按场次运行的时段：浅色块；正在运行的画到“现在”并红色描边 -->
            <rect
              v-for="block in lane.sessions"
              :key="`sess-${lane.branchId}-${block.checkoutId}`"
              class="sess"
              :class="{ run: block.running }"
              :x="`${block.leftPct}%`"
              y="9"
              :width="`${block.widthPct}%`"
              height="22"
              rx="5"
            >
              <title>{{ sessionTitle(block) }}</title>
            </rect>
            <text
              v-for="label in sessionLabels(lane)"
              :key="`sesslabel-${lane.branchId}-${label.checkoutId}`"
              class="sess-label"
              :x="`${label.labelPct}%`"
              y="24"
              :text-anchor="label.anchor"
            >{{ label.text }}</text>
            <!-- 事件标记：实心圆=她的动作（行上半），空心圆=别人的（行下半），实心方块=私聊，短横线=系统，细竖条=手动行 -->
            <template v-for="mark in laneMarks(lane)" :key="`${lane.branchId}-${mark.key}`">
              <circle v-if="mark.shape === 'dot-up'" class="mark self" :cx="`${mark.pct}%`" cy="13" r="4.5">
                <title>{{ mark.title }}</title>
              </circle>
              <circle v-else-if="mark.shape === 'dot-down'" class="mark peer" :cx="`${mark.pct}%`" cy="28" r="4.5">
                <title>{{ mark.title }}</title>
              </circle>
              <rect v-else-if="mark.shape === 'square'" class="mark priv" :x="`${mark.pct - 0.4}%`" y="24" width="9" height="9" rx="2">
                <title>{{ mark.title }}</title>
              </rect>
              <rect v-else-if="mark.shape === 'sysline'" class="mark sys" :x="`${mark.pct - 0.45}%`" y="19" width="10" height="2" rx="1">
                <title>{{ mark.title }}</title>
              </rect>
              <rect v-else class="mark bar" :x="`${mark.pct - 0.2}%`" y="11" width="4" height="18" rx="2">
                <title>{{ mark.title }}</title>
              </rect>
            </template>
            <!-- 每行的当前时刻红色竖线；“现在 HH:MM”写在横轴上 -->
            <line v-if="nowPct !== null" class="nowline" :x1="`${nowPct}%`" y1="0" :x2="`${nowPct}%`" y2="40" />
          </svg>
          <span v-if="lane.events.length === 0 && lane.sessions.length === 0" class="empty">{{ emptyText(lane) }}</span>
        </div>
      </div>

      <!-- 最下面一行：日内时间线，四个时段块，点击切换下面的纪要 -->
      <div class="lane">
        <div class="name">日内时间线</div>
        <div
          class="track mem"
          v-slide-indicator="{ variant: 'ring', selector: '.slotblock.picked' }"
        >
          <button
            v-for="slot in slots"
            :key="slot.slotKey"
            type="button"
            class="slotblock"
            :class="[slot.slotKey, slot.state, { picked: slot.slotKey === selectedSlotKey }]"
            :title="slotTitle(slot)"
            @click="emit('selectSlot', slot.slotKey)"
          >
            <b>{{ slot.shortName }}</b>
            <small>{{ slotStateText(slot) }}</small>
            <span v-if="slot.sourceCounts.length > 0" class="n">
              <span v-for="sc in slot.sourceCounts" :key="sc.branchId" class="npair">
                <SourceMark :branch-id="sc.branchId" :inverse="slot.state === 'sealed'" />{{ sc.count }}
              </span>
            </span>
          </button>
          <svg v-if="nowPct !== null" class="mem-now">
            <line class="nowline" :x1="`${nowPct}%`" y1="0" :x2="`${nowPct}%`" y2="64" />
          </svg>
        </div>
      </div>
    </div>

    <!-- 图例 -->
    <div class="legend">
      <span><i class="lg-self"></i>她的动作</span>
      <span><i class="lg-peer"></i>别人的</span>
      <span><i class="lg-priv"></i>私聊</span>
      <span><i class="lg-sess"></i>按场次运行的时段</span>
      <span><i class="lg-sys"></i>系统</span>
      <span><i class="lg-bar"></i>手动添加的记录</span>
      <span><i class="lg-now"></i>当前时刻</span>
    </div>
  </div>
</template>

<script setup lang="ts">
/** 各端时间图：横轴是作息日（或最近 1 小时），每个端一行，事件按发生时间画成点，
 * 最下面一行是日内时间线的四个时段块。轨道用 SVG 画：点位是动态百分比，
 * 用百分比坐标的 SVG 图元而不是动态内联样式，才能保持“不写 style 属性”的约定。 */
import { computed } from "vue";
import type { LaneInfo, LaneSessionBlock, SlotBlock } from "./types";
import { formatHHMM, formatMonthDayHHMM } from "./format";
import { eventKindLabel, slotLabel } from "../../constants/labels";
import SourceMark from "../../components/SourceMark.vue";

const props = defineProps<{
  lanes: LaneInfo[];
  slots: SlotBlock[];
  viewStartMs: number;
  viewEndMs: number;
  /** 全天模式（横轴为作息日 24 小时）；最近 1 小时模式为 false。 */
  isFullDay: boolean;
  /** 查看今天时才有的“现在”毫秒时间戳；看历史日期时为 null，不画当前时刻线。 */
  nowMs: number | null;
  selectedSlotKey: string;
  axisCornerLabel: string;
  /** 查看的是不是今天；空行的说明文字据此写“今天”还是“这一天”。 */
  isToday: boolean;
}>();

const emit = defineEmits<{ selectSlot: [slotKey: string] }>();

/** 时段底色的四个分段（自作息日 04:00 起算的小时数），与 compute_day_and_slot 的划分一致。 */
const BAND_KEYS = ["morning", "afternoon", "evening", "late_night"] as const;
const BAND_BOUNDARY_HOURS = [0, 8, 14, 19, 24];
/** 时段分界竖线画在内部分界处。 */
const CUT_HOURS = [8, 14, 19];

interface Tick {
  label: string;
  pct: number;
  anchor: "start" | "middle" | "end";
}

interface Band {
  key: string;
  leftPct: number;
  widthPct: number;
}

type MarkShape = "dot-up" | "dot-down" | "square" | "sysline" | "bar";

interface MarkItem {
  key: string;
  shape: MarkShape;
  pct: number;
  title: string;
}

interface SessionLabel {
  checkoutId: string;
  labelPct: number;
  anchor: "start" | "end";
  text: string;
}

const spanMs = computed<number>(() => Math.max(1, props.viewEndMs - props.viewStartMs));

/** 时间 → 查看窗口内的横向百分比位置。 */
function pctOf(ms: number): number {
  return ((ms - props.viewStartMs) / spanMs.value) * 100;
}

/** 时段边界（自 04:00 起的小时数）→ 横向百分比，裁剪进 [0,100]（最近 1 小时模式下界外分段宽度为 0）。 */
function boundaryPct(hoursFromStart: number): number {
  return Math.min(100, Math.max(0, pctOf(props.viewStartMs + hoursFromStart * 3600_000)));
}

const ticks = computed<Tick[]>(() => {
  const list: Tick[] = [];
  if (props.isFullDay) {
    // 全天：04:00 起每 2 小时一个刻度，标 HH:00；首尾刻度靠边对齐。
    for (let i = 0; i <= 12; i += 1) {
      const hour = (4 + i * 2) % 24;
      const anchor: Tick["anchor"] = i === 0 ? "start" : i === 12 ? "end" : "middle";
      list.push({ label: `${String(hour).padStart(2, "0")}:00`, pct: (i * 100) / 12, anchor });
    }
  } else {
    // 最近 1 小时：窗口起止每四分之一处一个刻度，标 HH:MM。
    for (let i = 0; i <= 4; i += 1) {
      const anchor: Tick["anchor"] = i === 0 ? "start" : i === 4 ? "end" : "middle";
      list.push({ label: formatHHMM(props.viewStartMs + (i * spanMs.value) / 4), pct: i * 25, anchor });
    }
  }
  return list;
});

const slotBands = computed<Band[]>(() => {
  const bands: Band[] = [];
  for (let i = 0; i < BAND_KEYS.length; i += 1) {
    const left = boundaryPct(BAND_BOUNDARY_HOURS[i] ?? 0);
    const right = boundaryPct(BAND_BOUNDARY_HOURS[i + 1] ?? 24);
    if (right - left <= 0) continue;
    bands.push({ key: BAND_KEYS[i] ?? "morning", leftPct: left, widthPct: right - left });
  }
  return bands;
});

const cutPcts = computed<number[]>(() => {
  const list: number[] = [];
  for (const hour of CUT_HOURS) {
    const pct = boundaryPct(hour);
    if (!list.includes(pct)) list.push(pct);
  }
  return list;
});

/** 全天模式下每 2 小时一条浅刻度线；最近 1 小时模式刻度稀疏，不画。 */
const gridPcts = computed<number[]>(() => {
  if (!props.isFullDay) return [];
  const list: number[] = [];
  for (let i = 0; i <= 12; i += 1) list.push((i * 100) / 12);
  return list;
});

/** 当前时刻线的横向位置；只在查看今天的全天模式画。 */
const nowPct = computed<number | null>(() => {
  if (props.nowMs === null || !props.isFullDay) return null;
  return Math.min(100, Math.max(0, pctOf(props.nowMs)));
});

/** “现在 HH:MM”提示文字贴近右边缘时改为向左对齐，避免溢出图外。 */
const nowTipAnchor = computed<"start" | "end">(() => ((nowPct.value ?? 0) > 88 ? "end" : "start"));
const nowTipPct = computed<number>(() => ((nowPct.value ?? 0) > 88 ? (nowPct.value ?? 0) - 0.5 : (nowPct.value ?? 0) + 0.4));

/** 时段块里的状态短句；块很窄，已封存的条数写成“已封存，N 条”，整句放在悬停提示里。 */
function slotStateText(slot: SlotBlock): string {
  if (slot.state === "sealed") return `已封存，${slot.eventCount} 条`;
  if (slot.state === "open") return "进行中";
  return "还没有记录";
}

function slotTitle(slot: SlotBlock): string {
  if (slot.state === "sealed") return `${slotLabel(slot.slotKey)}已封存，这个时段有 ${slot.eventCount} 条记录`;
  if (slot.state === "open") return `${slotLabel(slot.slotKey)}进行中`;
  return `${slotLabel(slot.slotKey)}还没有记录`;
}

function sessionTitle(block: LaneSessionBlock): string {
  const range = `${formatHHMM(block.startMs)}–${formatHHMM(block.endMs)}`;
  return block.running ? `${block.title} ${range}（进行中）` : `${block.title} ${range}`;
}

/** 场次起止文字放在色块后面；贴近右边缘或会压到当前时刻线时改放到色块前面。 */
function sessionLabels(lane: LaneInfo): SessionLabel[] {
  const labels: SessionLabel[] = [];
  for (const block of lane.sessions) {
    const text = `${formatHHMM(block.startMs)}–${formatHHMM(block.endMs)}`;
    const rightEdge = block.leftPct + block.widthPct;
    const crossesNowLine =
      nowPct.value !== null && rightEdge < nowPct.value && rightEdge + 11 > nowPct.value;
    if (rightEdge + 12 > 100 || crossesNowLine) {
      labels.push({ checkoutId: block.checkoutId, labelPct: block.leftPct - 0.8, anchor: "end", text });
    } else {
      labels.push({ checkoutId: block.checkoutId, labelPct: rightEdge + 0.8, anchor: "start", text });
    }
  }
  return labels;
}

/** 一个端的事件 → 图上标记。位置在查看窗口外的（最近 1 小时模式）不画。 */
function laneMarks(lane: LaneInfo): MarkItem[] {
  const marks: MarkItem[] = [];
  for (const ev of lane.events) {
    const pct = pctOf(ev.occurred_at_ms);
    if (pct < 0 || pct > 100) continue;
    const privateNote = ev.visibility === "private" ? "（私聊）" : "";
    const title = `${formatHHMM(ev.occurred_at_ms)} ${eventKindLabel(ev.kind)}${privateNote} ${ev.summary}`;
    let shape: MarkShape;
    if (lane.operator) {
      shape = "bar";
    } else if (ev.visibility === "private") {
      shape = "square";
    } else if (ev.actor_role === "self") {
      shape = "dot-up";
    } else if (ev.actor_role === "peer") {
      shape = "dot-down";
    } else {
      shape = "sysline";
    }
    marks.push({ key: `ev-${ev.id}`, shape, pct, title });
  }
  return marks;
}

/** 空行的说明文字；按场次的端补一句最近一场的时间。 */
function emptyText(lane: LaneInfo): string {
  let text = props.isToday ? "今天没有记录。" : "这一天没有记录。";
  const last = lane.lastEndedSession;
  if (lane.session && last?.ended_at_ms != null) {
    text += `上一场是 ${formatMonthDayHHMM(last.started_at_ms)} 到 ${formatHHMM(last.ended_at_ms)}。`;
  }
  return text;
}
</script>

<style scoped>
.chart {
  background: var(--white);
  border: 1px solid var(--rule);
  border-radius: var(--radius-lg);
  overflow: hidden;
  position: relative;
}

/* 横轴两行高：上半行给“现在 HH:MM”，下半行是刻度。 */
.axis {
  display: grid;
  grid-template-columns: 96px 1fr;
  height: 40px;
  border-bottom: 1px solid var(--rule);
}

.corner {
  font-size: var(--font-size-xs);
  color: var(--ink2);
  padding: 4px 12px;
  line-height: 20px;
  border-right: 1px solid var(--rule);
  white-space: nowrap;
}

.cells {
  position: relative;
}

.cells-svg {
  display: block;
  width: 100%;
  height: 40px;
}

.tick {
  font-size: 11.5px;
  fill: var(--ink2);
  font-family: var(--font-sans);
}

.lane {
  display: grid;
  grid-template-columns: 96px 1fr;
  border-top: 1px solid var(--rule);
}

.name {
  padding: 3px 12px;
  font-size: var(--font-size-sm);
  border-right: 1px solid var(--rule);
  background: var(--white);
  display: flex;
  flex-direction: column;
  justify-content: center;
  line-height: 1.25;
  white-space: nowrap;
  transition: background-color var(--dur-1) var(--ease-std);
}

/* 鼠标落在哪一行，哪一行的端名底色变浅，方便在一堆行里对位。 */
.lane:hover .name {
  background: var(--soft);
}

.name-line {
  display: flex;
  align-items: center;
}

.name small {
  font-size: 11.5px;
  color: var(--ink2);
  margin-top: 1px;
}

.light {
  display: inline-block;
  width: 8px;
  height: 8px;
  border-radius: 50%;
  background: var(--ink);
  margin-right: 6px;
  flex: none;
}

.light.off {
  background: transparent;
  box-shadow: inset 0 0 0 1.5px var(--ink2);
  opacity: 0.6;
}

.track {
  position: relative;
  height: 40px;
}

.track-svg {
  display: block;
  width: 100%;
  height: 40px;
}

.band-morning {
  fill: var(--band-1);
}

.band-afternoon {
  fill: var(--band-2);
}

.band-evening {
  fill: var(--band-3);
}

.band-late_night {
  fill: var(--band-4);
}

.gridline {
  stroke: var(--rule);
  stroke-width: 1;
}

.cut {
  stroke: var(--cut);
  stroke-width: 1;
}

.nowline {
  stroke: var(--red);
  stroke-width: 2;
}

/* 数据重取后标记与场次块的填色跟着变（换日、换查看窗口），走中档过渡不闪。 */
.mark,
.sess {
  transition:
    fill var(--dur-2) var(--ease-std),
    stroke var(--dur-2) var(--ease-std);
}

/* 新取到的标记从一个小点弹出来；场次块从开场时刻往右伸到结束。
   缩放以图形自己的包围盒为准，SVG 里没有内联 transform 的元素才这样写。 */
.mark {
  transform-box: fill-box;
  transform-origin: center;
  animation: mark-pop var(--dur-3) var(--ease-out);
}

.sess {
  transform-box: fill-box;
  transform-origin: left center;
  animation: sess-grow 420ms var(--ease-out);
}

.mark.self {
  fill: var(--ink);
}

.mark.peer {
  fill: var(--white);
  stroke: var(--ink);
  stroke-width: 1.5;
}

.mark.priv {
  fill: var(--ink);
}

.mark.sys {
  fill: var(--mark-sys);
}

.mark.bar {
  fill: var(--mark-sys);
}

.sess {
  fill: var(--soft);
  stroke: var(--sess-stroke);
  stroke-width: 1;
}

.sess.run {
  fill: var(--red-soft);
  stroke: var(--red);
}

.sess-label {
  font-size: 12px;
  fill: var(--ink2);
  font-family: var(--font-sans);
}

.now-tip {
  font-size: 11.5px;
  fill: var(--red);
  font-weight: 650;
  font-family: var(--font-sans);
}

.empty {
  position: absolute;
  left: 10px;
  top: 50%;
  transform: translateY(-50%);
  font-size: var(--font-size-xs);
  color: var(--ink2);
  white-space: nowrap;
}

/* 日内时间线：四个时段块，宽度按时长（上午 8h / 下午 6h / 晚上 5h / 深夜 5h） */
.track.mem {
  height: 64px;
  display: flex;
  background: none;
}

.slotblock {
  position: relative;
  border: 0;
  border-left: 1px solid var(--rule);
  background: none;
  padding: 7px 10px;
  text-align: left;
  font-family: inherit;
  color: var(--ink);
  cursor: pointer;
  min-width: 0;
  /* 选中、悬停、状态变化（进行中 → 已封存）都只换颜色，不让块跳一下。 */
  transition:
    background-color var(--dur-2) var(--ease-std),
    color var(--dur-2) var(--ease-std),
    box-shadow var(--dur-2) var(--ease-std),
    outline-color var(--dur-1) var(--ease-std),
    transform var(--dur-1) var(--ease-std);
}

.slotblock:active {
  transform: translateY(1px);
}

.slotblock:hover:not(.sealed):not(.open) {
  background: var(--soft);
}

.slotblock.sealed:hover {
  background: var(--seal-hover);
}

.slotblock.open:hover {
  background: var(--red-soft);
}

.slotblock:first-child {
  border-left: 0;
}

.slotblock.morning {
  flex: 8 1 0;
}

.slotblock.afternoon {
  flex: 6 1 0;
}

.slotblock.evening {
  flex: 5 1 0;
}

.slotblock.late_night {
  flex: 5 1 0;
}

.slotblock b {
  display: block;
  font-size: var(--font-size-sm);
  line-height: 1.35;
}

.slotblock small {
  display: block;
  font-size: var(--font-size-xs);
  line-height: 1.4;
  color: var(--ink2);
}

.slotblock .n {
  margin-top: 2px;
  font-size: 11px;
  line-height: 16px;
  display: flex;
  gap: 2px;
  flex-wrap: wrap;
}

.npair {
  display: inline-flex;
  align-items: center;
  gap: 2px;
}

.slotblock.sealed {
  background: var(--seal);
  color: var(--on-seal);
}

.slotblock.sealed small {
  color: var(--on-seal-muted);
}

.slotblock.open {
  background: var(--white);
  box-shadow: inset 0 3px 0 var(--red);
}

.slotblock.open small {
  color: var(--red);
  font-weight: 600;
}

.slotblock.later {
  color: var(--ink2);
  outline: 1px dashed var(--rule-strong);
  outline-offset: -5px;
}

.slotblock.picked {
  outline: 2px solid var(--ink);
  outline-offset: -2px;
}

/* 选中框由 v-slide-indicator 画：从上一个时段块滑到这一个；量到位置后块自己的描边让给指示器。 */
.track.mem.has-ind .slotblock.picked {
  outline: none;
}

.mem-now {
  position: absolute;
  inset: 0;
  width: 100%;
  height: 100%;
  pointer-events: none;
}

.legend {
  display: flex;
  flex-wrap: wrap;
  gap: 4px 18px;
  margin: 8px 2px 18px;
  font-size: var(--font-size-sm);
  color: var(--ink2);
  align-items: center;
}

.legend i {
  display: inline-block;
  vertical-align: middle;
  margin-right: 6px;
  width: 9px;
  height: 9px;
  border-radius: 50%;
  background: var(--ink);
}

.legend i.lg-peer {
  background: var(--white);
  box-shadow: inset 0 0 0 1.5px var(--ink);
}

.legend i.lg-priv {
  border-radius: 2px;
}

.legend i.lg-sess {
  width: 26px;
  height: 14px;
  border-radius: 4px;
  background: var(--soft);
  border: 1px solid var(--sess-stroke);
}

.legend i.lg-bar {
  width: 4px;
  height: 16px;
  border-radius: 2px;
  background: var(--mark-sys);
}

.legend i.lg-sys {
  width: 16px;
  height: 3px;
  border-radius: 1.5px;
  background: var(--mark-sys);
}

.legend i.lg-now {
  width: 2px;
  height: 16px;
  border-radius: 0;
  background: var(--red);
}
</style>
