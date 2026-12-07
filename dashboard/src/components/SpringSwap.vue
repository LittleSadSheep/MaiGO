<template>
  <!-- 可打断内容切换容器：替代阻塞的 <Transition mode="out-in">。
       旧内容退场时不阻塞新内容进场（绝对定位叠在原位并禁止指针事件），
       新旧元素都由阻尼弹簧驱动；如果在半途连续切换或切回原内容，直接保留当前位置与速度丝滑转向。 -->
  <div class="spring-swap" :class="{ 'is-inline': inline }">
    <Transition
      :css="false"
      @enter="onEnter"
      @enter-cancelled="onCancelled"
      @leave="onLeave"
      @leave-cancelled="onCancelled"
    >
      <slot />
    </Transition>
  </div>
</template>

<script setup lang="ts">
/** 局部内容的无阻塞弹簧切换（时段纪要、日期文字、人物详情、预览文本等）。
 *  axis 决定滑动轴向（x 水平 / y 垂直）；direction 控制方向（1 向右/向下前进，-1 反向）。 */
import { SPRINGS, SpringGroup } from "../utils/spring";

const props = withDefaults(
  defineProps<{
    axis?: "x" | "y";
    /** 1 = 前进（新内容从右/下进，旧内容往左/上走）；-1 = 后退。 */
    direction?: 1 | -1;
    /** 滑入滑出的初始偏移像素。 */
    distance?: number;
    /** 行内文字模式（如日期按钮里的文字）：用 inline-grid 叠加，宽度不抖动。 */
    inline?: boolean;
  }>(),
  {
    axis: "y",
    direction: 1,
    distance: 18,
    inline: false,
  },
);

type SwapKey = "offset" | "opacity";

interface SwapMotion {
  spring: SpringGroup<SwapKey>;
  done: (() => void) | null;
}

const motions = new WeakMap<HTMLElement, SwapMotion>();

function applyFrame(el: HTMLElement, axis: "x" | "y", values: Record<SwapKey, number>): void {
  const shift = values.offset.toFixed(2);
  el.style.transform = axis === "x" ? `translate3d(${shift}px, 0, 0)` : `translate3d(0, ${shift}px, 0)`;
  el.style.opacity = String(Math.min(1, Math.max(0, values.opacity)));
}

/** 落定后清理内联定位与 transform，避免残留层叠上下文影响内部交互或弹窗。 */
function cleanupStyles(el: HTMLElement): void {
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

function getOrCreateMotion(el: HTMLElement, initialOffset: number, initialOpacity: number): SwapMotion {
  const existing = motions.get(el);
  if (existing) return existing;
  const axis = props.axis;
  const spring = new SpringGroup<SwapKey>(
    { offset: initialOffset, opacity: initialOpacity },
    {
      config: SPRINGS.SWAP,
      precisions: { offset: 0.3, opacity: 0.015 },
      onUpdate: (values) => applyFrame(el, axis, values),
    },
  );
  const motion: SwapMotion = { spring, done: null };
  motions.set(el, motion);
  return motion;
}

function onEnter(rawEl: Element, done: () => void): void {
  const el = rawEl as HTMLElement;
  const isResuming = motions.has(el);
  const startOffset = props.direction * props.distance;
  const motion = getOrCreateMotion(el, startOffset, 0);

  // 如果该元素原本正在退场中途被切回，立刻还原文档流定位，并沿当前位置与速度弹回正中。
  el.style.position = "";
  el.style.top = "";
  el.style.left = "";
  el.style.right = "";
  el.style.pointerEvents = "";
  el.style.zIndex = "1";
  el.style.willChange = "transform, opacity";

  if (!isResuming) {
    motion.spring.jump({ offset: startOffset, opacity: 0 });
  }
  motion.done = done;
  motion.spring.setTarget(
    { offset: 0, opacity: 1 },
    {
      config: SPRINGS.SWAP,
      onRest: () => {
        if (motion.done === done) {
          motion.done = null;
          cleanupStyles(el);
          done();
        }
      },
    },
  );
}

function onLeave(rawEl: Element, done: () => void): void {
  const el = rawEl as HTMLElement;
  const motion = getOrCreateMotion(el, 0, 1);

  // 退场项脱离文档流叠在原位，让新项立刻落位进场，实现零等待的可打断切换。
  if (!props.inline) {
    el.style.position = "absolute";
    el.style.top = "0";
    el.style.left = "0";
    el.style.right = "0";
  }
  el.style.pointerEvents = "none";
  el.style.zIndex = "0";
  el.style.willChange = "transform, opacity";

  const exitOffset = -props.direction * props.distance;
  motion.done = done;
  motion.spring.setTarget(
    { offset: exitOffset, opacity: 0 },
    {
      // 退场刚度更高、收敛更快，不让旧大视图长时间半透明叠在新视图背后。
      config: { stiffness: 620, damping: 44, mass: 1 },
      onRest: () => {
        if (motion.done === done) {
          motion.done = null;
          cleanupStyles(el);
          done();
        }
      },
    },
  );
}

function onCancelled(rawEl: Element): void {
  const el = rawEl as HTMLElement;
  const motion = motions.get(el);
  if (!motion) return;
  // 只作废旧的 done 回调，保留弹簧当前实时位置和速度，紧接着由新的 enter/leave 无缝接管！
  motion.done = null;
}
</script>

<style scoped>
.spring-swap {
  position: relative;
}

/* 行内模式：所有子项共享同一个 grid 单元，新旧文字在原地重叠滑过，按钮宽度不会突然塌缩。 */
.spring-swap.is-inline {
  display: inline-grid;
  align-items: center;
  justify-items: center;
}

.spring-swap.is-inline > :deep(*) {
  grid-area: 1 / 1;
}
</style>
