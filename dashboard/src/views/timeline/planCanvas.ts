/** 时间图上的指针交互：十字准星读数、编辑模式下拖出新时段、拖动 / 拉伸已有规划块、取消拖动的弹簧回弹。
 *
 * 只管“指针落在哪一分钟、拖成了什么区间”这类换算与物理状态，画法归 BranchChart。
 * 坐标一律以交互层（覆盖在各行轨道上的那层 SVG）的左右边为 0–100%。
 *
 * 交互流程：
 * - 普通模式：指针在轨道上移动 → 准星跟着走，轴上显示这一刻的时间；点规划块 → 打开它。
 * - 编辑模式：在空白处按下 → 拖动 → 松开，得到一个吸附到 15 分钟（按住 Shift 为 5 分钟）的区间，
 *   交给页面打开表单；只点了一下没拖开，就以点下的时刻为起点给一小时。
 *   在可拖的规划块（具体时刻的）上按下：拖中间是整体平移，拖左右边缘是改开始 / 结束；
 *   没真正挪动就松开，算作点开它。
 * - 可打断回弹：拖动规划块途中按 Esc 或触控被取消，规划块不是生硬瞬移，而是由阻尼弹簧从当前拖拽区间
 *   丝滑弹回原位；弹回半空中再次抓住同一块规划，立即打断回弹并从当前实时位置无缝继续拖动。
 */
import { computed, onBeforeUnmount, ref, type Ref } from "vue";
import {
  CLICK_DEFAULT_MINUTES,
  DAY_MINUTES,
  FINE_SNAP_MINUTES,
  SNAP_MINUTES,
  snapMinute,
  type PlanBlock,
} from "./plans";
import { SPRINGS, SpringGroup } from "../../utils/spring";

export interface MinuteRange {
  startMin: number;
  endMin: number;
}

type DragState =
  | { mode: "draw"; pointerId: number; anchor: number; current: number }
  | {
      mode: "move" | "resize-start" | "resize-end";
      pointerId: number;
      plan: PlanBlock;
      /** 本次拖动起跳时的区间（正常等于 plan 原位；若打断了半空中的回弹，则是被截住那一瞬的区间）。 */
      baseRange: MinuteRange;
      grabMin: number;
      range: MinuteRange;
      moved: boolean;
    };

interface ReboundState {
  key: string;
  range: MinuteRange;
}

export interface PlanCanvasOptions {
  /** 交互层元素（量左右边用）。 */
  layer: Ref<Element | null>;
  /** 交互层左边缘对应窗口里的第几分钟、整层宽度代表多少分钟（全天模式为 0 与 1440）。 */
  viewOffsetMin: () => number;
  viewSpanMin: () => number;
  editing: () => boolean;
  onDraw: (range: MinuteRange) => void;
  onMovePlan: (plan: PlanBlock, range: MinuteRange) => void;
  onOpenPlan: (plan: PlanBlock) => void;
}

/** 拖动的最短时长：规划块不能被拉成比一个吸附格还短。 */
const MIN_PLAN_MINUTES = FINE_SNAP_MINUTES;

/** 时间图实例编号：SVG 图案的 id 整页共享，每张图各取一个，免得互相引用到对方的图案。 */
let chartSeq = 0;
export function nextChartUid(): number {
  chartSeq += 1;
  return chartSeq;
}

export function usePlanCanvas(options: PlanCanvasOptions) {
  /** 准星所在的分钟（窗口内）；指针不在轨道上时为 null。 */
  const hoverMin = ref<number | null>(null);
  const drag = ref<DragState | null>(null);
  /** 规划块取消拖动后正在弹簧弹回原位的实时位置。 */
  const rebound = ref<ReboundState | null>(null);
  let reboundSpring: SpringGroup<"start" | "end"> | null = null;

  function stopRebound(): void {
    reboundSpring?.stop();
    reboundSpring = null;
    rebound.value = null;
  }

  /** 启动回弹弹簧：把规划块从被取消时的位置弹回原位。 */
  function startRebound(plan: PlanBlock, fromRange: MinuteRange): void {
    stopRebound();
    const key = plan.key;
    rebound.value = { key, range: { ...fromRange } };
    reboundSpring = new SpringGroup<"start" | "end">(
      { start: fromRange.startMin, end: fromRange.endMin },
      {
        config: SPRINGS.PLAN,
        precisions: { start: 0.25, end: 0.25 },
        onUpdate: ({ start, end }) => {
          rebound.value = { key, range: { startMin: start, endMin: end } };
        },
      },
    );
    reboundSpring.setTarget(
      { start: plan.startMin, end: plan.endMin },
      {
        onRest: () => {
          rebound.value = null;
          reboundSpring = null;
        },
      },
    );
  }

  onBeforeUnmount(stopRebound);

  /** 指针横坐标 → 窗口内的分钟（未吸附）。 */
  function rawMinuteAt(clientX: number): number {
    const el = options.layer.value;
    if (!el) return 0;
    const rect = el.getBoundingClientRect();
    const frac = rect.width > 0 ? Math.min(1, Math.max(0, (clientX - rect.left) / rect.width)) : 0;
    return options.viewOffsetMin() + frac * options.viewSpanMin();
  }

  function stepOf(event: PointerEvent): number {
    return event.shiftKey ? FINE_SNAP_MINUTES : SNAP_MINUTES;
  }

  /** 正在拖出的新时段（已排好先后）。 */
  const drawRange = computed<MinuteRange | null>(() => {
    const state = drag.value;
    if (!state || state.mode !== "draw") return null;
    return { startMin: Math.min(state.anchor, state.current), endMin: Math.max(state.anchor, state.current) };
  });

  /** 正在被拖动或正在弹簧回弹的规划块的 key 与它的实时区间；画法据此渲染块位置。 */
  const movingPlan = computed<{ key: string; range: MinuteRange } | null>(() => {
    const state = drag.value;
    if (state && state.mode !== "draw") return { key: state.plan.key, range: state.range };
    if (rebound.value) return { key: rebound.value.key, range: rebound.value.range };
    return null;
  });

  function capture(event: PointerEvent): void {
    const el = options.layer.value;
    if (el && "setPointerCapture" in el) (el as Element).setPointerCapture(event.pointerId);
  }

  /** 在交互层空白处按下：编辑模式下开始拖一个新时段。 */
  function onLayerPointerDown(event: PointerEvent): void {
    if (!options.editing() || event.button !== 0) return;
    event.preventDefault();
    stopRebound();
    const minute = snapMinute(rawMinuteAt(event.clientX), stepOf(event));
    drag.value = { mode: "draw", pointerId: event.pointerId, anchor: minute, current: minute };
    capture(event);
  }

  /** 在规划块上按下：编辑模式下可拖的块开始平移 / 拉伸（若正处于回弹途中，立刻半空截住接管）；其余情况直接打开。 */
  function onPlanPointerDown(event: PointerEvent, plan: PlanBlock, handle: "body" | "start" | "end"): void {
    if (event.button !== 0) return;
    event.stopPropagation();
    const draggable = options.editing() && plan.kind === "exact";
    if (!draggable) {
      // 不能拖的块：直接打开，不进入拖动状态。
      options.onOpenPlan(plan);
      return;
    }
    event.preventDefault();
    // 如果这块规划正在弹回原位的半空中被再次一把抓住，从它此刻实时位置继续拖！
    const caught = rebound.value?.key === plan.key ? { ...rebound.value.range } : null;
    stopRebound();
    const baseRange: MinuteRange = caught ?? { startMin: plan.startMin, endMin: plan.endMin };
    const mode = handle === "start" ? "resize-start" : handle === "end" ? "resize-end" : "move";
    drag.value = {
      mode,
      pointerId: event.pointerId,
      plan,
      baseRange,
      grabMin: rawMinuteAt(event.clientX),
      range: { ...baseRange },
      moved: caught !== null,
    };
    capture(event);
  }

  function onPointerMove(event: PointerEvent): void {
    const state = drag.value;
    // 指针在端名那一列（交互层左边以外）时不画准星；拖动中照常跟随，夹到边上。
    const el = options.layer.value;
    const left = el ? el.getBoundingClientRect().left : 0;
    hoverMin.value = !state && event.clientX < left ? null : rawMinuteAt(event.clientX);
    if (!state || state.pointerId !== event.pointerId || hoverMin.value === null) return;
    const step = stepOf(event);
    if (state.mode === "draw") {
      state.current = snapMinute(hoverMin.value, step);
      return;
    }
    // 平移：整块跟着指针走，时长不变，夹在窗口内；拉伸：只动一条边，且不短于最短时长。
    const delta = hoverMin.value - state.grabMin;
    const { startMin, endMin } = state.baseRange;
    const duration = endMin - startMin;
    if (state.mode === "move") {
      const nextStart = Math.min(DAY_MINUTES - duration, Math.max(0, snapMinute(startMin + delta, step)));
      state.range = { startMin: nextStart, endMin: nextStart + duration };
    } else if (state.mode === "resize-start") {
      const nextStart = Math.min(endMin - MIN_PLAN_MINUTES, snapMinute(startMin + delta, step));
      state.range = { startMin: nextStart, endMin };
    } else {
      const nextEnd = Math.max(startMin + MIN_PLAN_MINUTES, snapMinute(endMin + delta, step));
      state.range = { startMin, endMin: nextEnd };
    }
    state.moved = state.range.startMin !== state.plan.startMin || state.range.endMin !== state.plan.endMin;
  }

  function onPointerUp(event: PointerEvent): void {
    const state = drag.value;
    if (!state || state.pointerId !== event.pointerId) return;
    drag.value = null;
    if (state.mode === "draw") {
      let startMin = Math.min(state.anchor, state.current);
      let endMin = Math.max(state.anchor, state.current);
      // 只点了一下（没拖开一个吸附格）：从点下的时刻起给一小时，碰到窗口末尾就往前挪。
      if (endMin - startMin < FINE_SNAP_MINUTES) {
        startMin = Math.min(state.anchor, DAY_MINUTES - CLICK_DEFAULT_MINUTES);
        endMin = startMin + CLICK_DEFAULT_MINUTES;
      }
      options.onDraw({ startMin, endMin });
      return;
    }
    if (state.moved) options.onMovePlan(state.plan, state.range);
    else options.onOpenPlan(state.plan);
  }

  function onPointerLeave(): void {
    // 拖动中指针已被捕获，离开不会触发；这里只是普通移动时收起准星。
    if (!drag.value) hoverMin.value = null;
  }

  /** 拖动途中按 Esc 或触控中断：放弃本次拖动；若是在拖规划块，触发物理弹簧丝滑弹回原位。 */
  function cancelDrag(): boolean {
    const state = drag.value;
    if (!state) return false;
    drag.value = null;
    if (state.mode !== "draw" && state.moved) {
      startRebound(state.plan, state.range);
    }
    return true;
  }

  return {
    hoverMin,
    drag,
    drawRange,
    movingPlan,
    onLayerPointerDown,
    onPlanPointerDown,
    onPointerMove,
    onPointerUp,
    onPointerLeave,
    cancelDrag,
  };
}
