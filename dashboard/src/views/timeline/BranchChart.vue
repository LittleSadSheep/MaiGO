<template>
  <div class="chart-wrap">
    <!-- 编辑模式提示条：从图的顶边展开，告诉人“现在可以直接在图上划时间段了”。 -->
    <Transition name="collapse">
      <div v-if="editing" class="collapse-wrap">
        <div>
          <div class="edit-banner">
            <i class="glow-dot ping"></i>
            <b>编辑规划</b>
            <span>在时间轴上按住拖出一个时间段，松开后填写安排；拖动青色块可改时间，拖两端可调长短。</span>
            <span class="edit-keys mono">SHIFT 精确到 5 分钟 · ESC 退出</span>
          </div>
        </div>
      </div>
    </Transition>

    <div
      ref="chartEl"
      class="chart"
      :class="{ editing, dragging: canvas.drag.value !== null }"
      @pointermove="canvas.onPointerMove"
      @pointerup="canvas.onPointerUp"
      @pointercancel="canvas.cancelDrag"
      @pointerleave="canvas.onPointerLeave"
    >
      <!-- 横轴：全天模式从 04:00 起算，每 2 小时一个刻度；最近 1 小时模式每 15 分钟一刻度。
           上半行留给“现在 HH:MM”和准星读数（画在交互层里），下半行是刻度。 -->
      <div class="axis">
        <span class="corner mono">{{ axisCornerLabel }}</span>
        <div class="cells">
          <svg class="cells-svg">
            <text
              v-for="tick in ticks"
              :key="`${tick.label}-${tick.pct}`"
              class="tick"
              :x="`${tick.pct}%`"
              y="33"
              :text-anchor="tick.anchor"
              :dx="tick.anchor === 'end' ? -4 : tick.anchor === 'start' ? 4 : 0"
            >{{ tick.label }}</text>
          </svg>
        </div>
      </div>

      <!-- 第一行：规划。青色块由下面的交互层统一画（要能跨行拖动），这一行只铺底色。 -->
      <div class="lane plan-lane">
        <div class="name">
          <span class="name-line"><i class="plan-mark"></i><span>规划</span></span>
          <small>{{ planCountText }}</small>
        </div>
        <div class="track plan-track">
          <svg class="track-svg plan-svg">
            <rect class="plan-bg" x="0" y="0" width="100%" height="100%" />
            <line
              v-for="pct in gridPcts"
              :key="`pgrid-${pct}`"
              class="gridline"
              :x1="`${pct}%`"
              y1="0"
              :x2="`${pct}%`"
              y2="100%"
            />
            <rect v-if="nowPct !== null" class="past" x="0" y="0" :width="`${nowPct}%`" height="100%" :fill="`url(#${hatchId})`" />
          </svg>
          <span v-if="plans.length === 0 && !editing && !draft" class="empty">这一天还没有排定的规划。</span>
        </div>
      </div>

      <!-- 各端的行：换日时原地更新不销毁重播，连续快速翻日期不闪烁。 -->
      <div class="lanes">
        <div v-for="lane in lanes" :key="lane.branchId" class="lane">
          <div class="name">
            <span class="name-line">
              <!-- 手动行不画状态点；其余行在线/正在运行画发光实心点，离线画空心点 -->
              <i v-if="lane.hasPresence && !lane.operator" class="light" :class="{ off: !lane.online }"></i>
              <span>{{ lane.name }}</span>
            </span>
            <small v-if="lane.modeLabel">{{ lane.modeLabel }}</small>
          </div>
          <div class="track">
            <svg class="track-svg">
              <!-- 四个时段的底色逐段加深，分界处一条竖线，整点刻度一条浅线；已经过去的那段铺一层斜纹 -->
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
              <rect v-if="nowPct !== null" class="past" x="0" y="0" :width="`${nowPct}%`" height="40" :fill="`url(#${hatchId})`" />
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
              <!-- 按场次运行的时段：浅色块；正在运行的画到“现在”，橙色描边加流动斜纹 -->
              <rect
                v-for="block in lane.sessions"
                :key="`sess-${lane.branchId}-${block.checkoutId}`"
                class="sess"
                :class="{ run: block.running }"
                :x="`${block.leftPct}%`"
                y="9"
                :width="`${block.widthPct}%`"
                height="22"
                rx="3"
                :fill="block.running ? `url(#${runId})` : undefined"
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
            </svg>
            <span v-if="lane.events.length === 0 && lane.sessions.length === 0" class="empty">{{ emptyText(lane) }}</span>
          </div>
        </div>
      </div>

      <!-- 最下面一行：日内时间线，四个时段块，点击切换下面的纪要 -->
      <div class="lane slot-lane">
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
                {{ branchName(sc.branchId) }} {{ sc.count }}
              </span>
            </span>
          </button>
          <svg v-if="nowPct !== null" class="mem-now">
            <line class="nowline" :x1="`${nowPct}%`" y1="0" :x2="`${nowPct}%`" y2="64" />
          </svg>
        </div>
      </div>

      <!-- 交互层：盖在横轴、规划行与各端行的轨道上（不盖日内时间线那一行）。
           画在这里的东西要跨行：当前时刻线、准星、规划块、正在划的新时段。
           普通模式下整层不吃指针（只有规划块能点），编辑模式下整层都能拖。 -->
      <svg
        ref="layerEl"
        class="layer"
        :class="{ live: editing }"
        @pointerdown="canvas.onLayerPointerDown"
      >
        <defs>
          <!-- 已经过去的那段时间：细斜纹 -->
          <pattern :id="hatchId" width="6" height="6" patternUnits="userSpaceOnUse" patternTransform="rotate(45)">
            <line class="hatch-line" x1="0" y1="0" x2="0" y2="6" />
          </pattern>
          <!-- 正在运行的场次：橙色斜纹一直往右流动 -->
          <pattern :id="runId" width="10" height="10" patternUnits="userSpaceOnUse" patternTransform="rotate(-45)">
            <rect class="run-a" x="0" y="0" width="10" height="10" />
            <rect class="run-b" x="0" y="0" width="5" height="10" />
            <animateTransform
              attributeName="patternTransform"
              type="translate"
              from="0 0"
              to="10 0"
              dur="0.9s"
              repeatCount="indefinite"
              additive="sum"
            />
          </pattern>
        </defs>

        <!-- 规划块：嵌套 svg 自带裁剪，标题过长时在块边上截断。 -->
        <g
          v-for="view in planViews"
          :key="view.plan.key"
          class="plan-g"
          :class="{
            moving: view.moving,
            tentative: view.plan.occurrence.certainty === 'tentative',
            done: view.plan.occurrence.status === 'done',
            draggable: editing && view.plan.kind === 'exact',
            'kind-slot': view.plan.kind === 'slot',
            'kind-all': view.plan.kind === 'all_day',
            'open-end': view.plan.openEnded,
          }"
        >
          <svg
            class="plan"
            :x="`${view.leftPct}%`"
            :y="view.y"
            :width="`${view.widthPct}%`"
            :height="view.h"
            @pointerdown="canvas.onPlanPointerDown($event, view.plan, 'body')"
          >
            <title>{{ planTitle(view.plan) }}</title>
            <rect class="plan-body" x="0" y="0" width="100%" height="100%" rx="3" />
            <rect class="plan-accent" x="0" y="0" width="3" height="100%" />
            <text v-if="view.plan.kind !== 'all_day'" class="plan-title" x="9" y="15">{{ view.plan.occurrence.title }}</text>
            <text v-if="view.plan.kind !== 'all_day'" class="plan-time" x="9" y="29">{{ view.timeText }}</text>
            <text v-else class="plan-title" x="9" y="10">全天 · {{ view.plan.occurrence.title }}</text>
            <template v-if="editing && view.plan.kind === 'exact'">
              <rect
                class="plan-handle"
                x="0"
                y="0"
                width="8"
                height="100%"
                @pointerdown="canvas.onPlanPointerDown($event, view.plan, 'start')"
              />
              <rect
                class="plan-handle"
                x="100%"
                y="0"
                width="8"
                height="100%"
                transform="translate(-8 0)"
                @pointerdown="canvas.onPlanPointerDown($event, view.plan, 'end')"
              />
            </template>
          </svg>
        </g>

        <!-- 正在划的新时段（拖动中）或刚划好、等着填表的那一段（draft）：
             整列一道青色光柱贯穿各行，规划行里是实心块，横轴上标起止时刻。 -->
        <g v-if="ghost" class="ghost" :class="{ pending: !canvas.drawRange.value }">
          <rect class="ghost-col" :x="`${ghost.leftPct}%`" :y="AXIS_H" :width="`${ghost.widthPct}%`" height="100%" />
          <line class="ghost-edge" :x1="`${ghost.leftPct}%`" y1="18" :x2="`${ghost.leftPct}%`" y2="100%" />
          <line class="ghost-edge" :x1="`${ghost.rightPct}%`" y1="18" :x2="`${ghost.rightPct}%`" y2="100%" />
          <rect class="ghost-block" :x="`${ghost.leftPct}%`" :y="PLAN_Y + 5" :width="`${ghost.widthPct}%`" height="36" rx="3" />
          <text class="ghost-dur" :x="`${ghost.midPct}%`" :y="PLAN_Y + 28" text-anchor="middle">{{ ghost.duration }}</text>
          <text class="ghost-time" :x="`${ghost.leftPct}%`" y="13" :text-anchor="ghost.leftAnchor" :dx="ghost.leftAnchor === 'end' ? -5 : 5">{{ ghost.startText }}</text>
          <text class="ghost-time" :x="`${ghost.rightPct}%`" y="13" :text-anchor="ghost.rightAnchor" :dx="ghost.rightAnchor === 'end' ? -5 : 5">{{ ghost.endText }}</text>
        </g>

        <!-- 当前时刻：一条贯穿各行的橙线，轴上一个会呼吸的光点和“现在 HH:MM”。 -->
        <g v-if="nowPct !== null" class="now">
          <line class="nowline glow" :x1="`${nowPct}%`" y1="16" :x2="`${nowPct}%`" y2="100%" />
          <line class="nowline" :x1="`${nowPct}%`" y1="16" :x2="`${nowPct}%`" y2="100%" />
          <circle class="now-ring" :cx="`${nowPct}%`" cy="16" r="4" />
          <circle class="now-head" :cx="`${nowPct}%`" cy="16" r="3.5" />
          <text class="now-tip" :x="`${nowTipPct}%`" y="12" :text-anchor="nowTipAnchor">现在 {{ formatHHMM(nowMs ?? 0) }}</text>
        </g>

        <!-- 准星：指针所在的那一刻，虚线贯穿各行，轴上一块小牌子写时间。 -->
        <g v-if="crosshair" class="xhair">
          <line class="xhair-line" :x1="`${crosshair.pct}%`" :y1="AXIS_H" :x2="`${crosshair.pct}%`" y2="100%" />
          <rect class="xhair-chip" :x="`${crosshair.pct}%`" y="20" width="44" height="17" rx="2" :transform="`translate(${crosshair.chipShift} 0)`" />
          <text class="xhair-text" :x="`${crosshair.pct}%`" y="32" text-anchor="middle" :dx="crosshair.chipShift + 22">{{ crosshair.text }}</text>
        </g>
      </svg>
    </div>

    <!-- 图例 -->
    <div class="legend">
      <span><i class="lg-plan"></i>规划</span>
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
/** 各端时间图：横轴是作息日（或最近 1 小时），第一行是日程规划，往下每个端一行，事件按发生时间画成点，
 * 最下面一行是日内时间线的四个时段块。轨道用 SVG 画：点位是动态百分比，
 * 用百分比坐标的 SVG 图元而不是动态内联样式，才能保持“不写 style 属性”的约定。
 *
 * 编辑模式（editing）下，盖在轨道上的交互层整层可拖：拖出新时段交给页面填表（draw），
 * 拖动 / 拉伸具体时刻的规划块交给页面改时间（movePlan），点规划块交给页面打开（openPlan）。 */
import { computed, onMounted, onUnmounted, ref } from "vue";
import type { LaneInfo, LaneSessionBlock, SlotBlock } from "./types";
import { formatHHMM, formatMonthDayHHMM } from "./format";
import { branchName, eventKindLabel, slotLabel } from "../../constants/labels";
import { formatDuration, windowMinuteToClock, type PlanBlock } from "./plans";
import { nextChartUid, usePlanCanvas, type MinuteRange } from "./planCanvas";

const props = defineProps<{
  lanes: LaneInfo[];
  slots: SlotBlock[];
  viewStartMs: number;
  viewEndMs: number;
  /** 作息日窗口的起点（规划块按窗口内的分钟换算）；全天模式下与 viewStartMs 相同。 */
  windowStartMs: number;
  /** 作息日起点的钟点（默认 4）。 */
  rolloverHour: number;
  /** 全天模式（横轴为作息日 24 小时）；最近 1 小时模式为 false。 */
  isFullDay: boolean;
  /** 查看今天时才有的“现在”毫秒时间戳；看历史日期时为 null，不画当前时刻线。 */
  nowMs: number | null;
  selectedSlotKey: string;
  axisCornerLabel: string;
  /** 查看的是不是今天；空行的说明文字据此写“今天”还是“这一天”。 */
  isToday: boolean;
  /** 这一天的规划块。 */
  plans: PlanBlock[];
  /** 编辑模式：整层可拖出新时段、拖动规划块。 */
  editing: boolean;
  /** 刚划好、正等着填表的那一段；表单关掉前一直画着。 */
  draft: MinuteRange | null;
}>();

const emit = defineEmits<{
  selectSlot: [slotKey: string];
  draw: [range: MinuteRange];
  movePlan: [plan: PlanBlock, range: MinuteRange];
  openPlan: [plan: PlanBlock];
}>();

/** 交互层里的几处纵向位置，必须与 branchChart.css 里横轴（40px）和规划行（46px + 1px 顶线）的高度一致。 */
const AXIS_H = 40;
const PLAN_Y = 41;

/** 时段底色的四个分段（自作息日 04:00 起算的小时数），与 compute_day_and_slot 的划分一致。 */
const BAND_KEYS = ["morning", "afternoon", "evening", "late_night"] as const;
const BAND_BOUNDARY_HOURS = [0, 8, 14, 19, 24];
/** 时段分界竖线画在内部分界处。 */
const CUT_HOURS = [8, 14, 19];

/** SVG 图案的 id 是整页共享的：每个图实例各取一个编号，免得两张图互相引用到对方的图案。 */
const uid = nextChartUid();
const hatchId = `chart-hatch-${uid}`;
const runId = `chart-run-${uid}`;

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

const chartEl = ref<HTMLElement | null>(null);
const layerEl = ref<SVGSVGElement | null>(null);

const spanMs = computed<number>(() => Math.max(1, props.viewEndMs - props.viewStartMs));

/** 时间 → 查看窗口内的横向百分比位置。 */
function pctOf(ms: number): number {
  return ((ms - props.viewStartMs) / spanMs.value) * 100;
}

/** 窗口内的分钟 → 横向百分比。 */
function pctOfMinute(minute: number): number {
  return pctOf(props.windowStartMs + minute * 60_000);
}

/** 时段边界（自 04:00 起的小时数）→ 横向百分比，裁剪进 [0,100]（最近 1 小时模式下界外分段宽度为 0）。 */
function boundaryPct(hoursFromStart: number): number {
  return Math.min(100, Math.max(0, pctOf(props.viewStartMs + hoursFromStart * 3600_000)));
}

// ---- 指针交互：准星、拖出新时段、拖动规划块 ----

const canvas = usePlanCanvas({
  layer: layerEl,
  viewOffsetMin: () => (props.viewStartMs - props.windowStartMs) / 60_000,
  viewSpanMin: () => spanMs.value / 60_000,
  editing: () => props.editing,
  onDraw: (range) => emit("draw", range),
  onMovePlan: (plan, range) => emit("movePlan", plan, range),
  onOpenPlan: (plan) => emit("openPlan", plan),
});

/** 拖动途中按 Esc 放弃这一次拖动；捕获阶段处理并拦下，页面那边的“Esc 退出编辑”就不会同时触发。 */
function onKeydown(event: KeyboardEvent): void {
  if (event.key !== "Escape") return;
  if (canvas.cancelDrag()) event.stopImmediatePropagation();
}

onMounted(() => window.addEventListener("keydown", onKeydown, true));
onUnmounted(() => window.removeEventListener("keydown", onKeydown, true));

/** 准星：指针在轨道上且没在拖动时画；读数是那一刻的钟面时间。贴近右边缘时牌子挪到线的左边。 */
const crosshair = computed<{ pct: number; text: string; chipShift: number } | null>(() => {
  const minute = canvas.hoverMin.value;
  if (minute === null || canvas.drag.value !== null) return null;
  const pct = pctOfMinute(minute);
  if (pct < 0 || pct > 100) return null;
  const text = formatHHMM(props.windowStartMs + minute * 60_000);
  return { pct, text, chipShift: pct > 92 ? -48 : 4 };
});

/** 正在划的或等着填表的那一段，换算成画法要的百分比与文字。拖动中优先显示拖动的区间。 */
const ghost = computed(() => {
  const range = canvas.drawRange.value ?? props.draft;
  if (!range) return null;
  const leftPct = pctOfMinute(range.startMin);
  const rightPct = pctOfMinute(range.endMin);
  return {
    leftPct,
    rightPct,
    widthPct: Math.max(0.15, rightPct - leftPct),
    midPct: (leftPct + rightPct) / 2,
    startText: windowMinuteToClock(range.startMin, props.rolloverHour),
    endText: windowMinuteToClock(range.endMin, props.rolloverHour),
    duration: range.endMin > range.startMin ? formatDuration(range.endMin - range.startMin) : "",
    // 起止时刻的字放在线的外侧；贴近图的左右边时往里收。
    leftAnchor: (leftPct < 6 ? "start" : "end") as "start" | "end",
    rightAnchor: (rightPct > 94 ? "end" : "start") as "start" | "end",
  };
});

/** 规划块的画法：位置（拖动中的那一块用预览区间）、纵向位置与时间文字。
 *  全天的规划画成规划行顶上一条细带，不挡其他块。 */
const planViews = computed(() => {
  const moving = canvas.movingPlan.value;
  return props.plans
    .map((plan) => {
      const range = moving && moving.key === plan.key ? moving.range : plan;
      const left = Math.max(0, pctOfMinute(range.startMin));
      const right = Math.min(100, pctOfMinute(range.endMin));
      const isAll = plan.kind === "all_day";
      const timeText =
        plan.kind === "slot"
          ? plan.occurrence.time_label
          : `${windowMinuteToClock(range.startMin, props.rolloverHour)}${
              plan.openEnded && !(moving && moving.key === plan.key)
                ? " 起"
                : `–${windowMinuteToClock(range.endMin, props.rolloverHour)}`
            }`;
      return {
        plan,
        moving: moving !== null && moving.key === plan.key,
        leftPct: left,
        widthPct: Math.max(0.3, right - left),
        y: isAll ? PLAN_Y + 1 : PLAN_Y + 5,
        h: isAll ? 13 : 36,
        timeText,
        visible: right > 0 && left < 100,
      };
    })
    .filter((view) => view.visible);
});

const planCountText = computed<string>(() => {
  const active = props.plans.filter((plan) => plan.occurrence.status === "planned").length;
  return active > 0 ? `${active} 项待办` : props.editing ? "拖动以新增" : "";
});

function planTitle(plan: PlanBlock): string {
  const occ = plan.occurrence;
  const tail = props.editing && plan.kind === "exact" ? "（拖动改时间，点击编辑）" : "（点击查看与编辑）";
  return `${occ.time_label} ${occ.title}${occ.notes ? `\n${occ.notes}` : ""}\n${tail}`;
}

const ticks = computed<Tick[]>(() => {
  const list: Tick[] = [];
  if (props.isFullDay) {
    // 全天：04:00 起每 2 小时一个刻度，标 HH:00；首尾刻度靠边对齐。
    for (let i = 0; i <= 12; i += 1) {
      const hour = (props.rolloverHour + i * 2) % 24;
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
const nowTipPct = computed<number>(() => ((nowPct.value ?? 0) > 88 ? (nowPct.value ?? 0) - 0.6 : (nowPct.value ?? 0) + 0.6));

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

<style scoped src="./branchChart.css"></style>
