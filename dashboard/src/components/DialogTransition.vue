<template>
  <!-- 传送到 body 下：即使祖先页面正处在切换弹簧 transform 中途，遮罩与面板依然严格相对视口居中。
       进出场完全由阻尼弹簧驱动，随时可打断：弹到一半按 Esc 或点遮罩，直接带着当前惯性从半空中缩回触发点；
       缩到一半再次打开，立刻在半空中接住重新展开。 -->
  <Teleport to="body">
    <Transition
      :css="false"
      @enter="onEnter"
      @enter-cancelled="onCancelled"
      @leave="onLeave"
      @leave-cancelled="onCancelled"
    >
      <slot />
    </Transition>
  </Teleport>
</template>

<script setup lang="ts">
/** 可打断弹簧对话框过渡：把面板的来处（最近一次点击或键盘激活的位置）换算成相对中心的偏移与缩放，
 * 再由双通道弹簧（progress 控制面板位移/缩放/透明度，mask 控制遮罩淡入淡出）驱动整段过程。 */
import { originPoint } from "../composables/useOrigin";
import { SPRINGS, SpringGroup } from "../utils/spring";

/** 起点缩放：来处离面板中心越远缩得越小，但不低于下限，免得糊成一团。 */
const MIN_SCALE = 0.62;
const MAX_SCALE = 0.92;

type DialogKey = "progress" | "mask";

interface DialogMotion {
  spring: SpringGroup<DialogKey>;
  fromX: number;
  fromY: number;
  fromScale: number;
  done: (() => void) | null;
}

const motions = new WeakMap<HTMLElement, DialogMotion>();

function applyDialogFrame(mask: HTMLElement, panel: HTMLElement | null, motion: DialogMotion, values: Record<DialogKey, number>): void {
  const m = Math.min(1, Math.max(0, values.mask));
  mask.style.opacity = m.toFixed(3);
  if (!panel) return;
  const p = values.progress;
  const inv = 1 - p;
  const tx = motion.fromX * inv;
  const ty = motion.fromY * inv;
  const sc = motion.fromScale + (1 - motion.fromScale) * p;
  // 面板透明度比位移稍早显清，看起来通透干脆；落定时的轻微弹簧过冲不影响清晰度。
  const panelOpacity = Math.min(1, Math.max(0, p * 1.45));
  panel.style.transform = `translate3d(${tx.toFixed(2)}px, ${ty.toFixed(2)}px, 0) scale(${sc.toFixed(4)})`;
  panel.style.opacity = panelOpacity.toFixed(3);
}

function clearDialogStyles(mask: HTMLElement, panel: HTMLElement | null): void {
  mask.style.opacity = "";
  mask.style.pointerEvents = "";
  if (panel) {
    panel.style.transform = "";
    panel.style.opacity = "";
    panel.style.willChange = "";
  }
}

function measureOrigin(panel: HTMLElement | null): { fromX: number; fromY: number; fromScale: number } {
  if (!panel) return { fromX: 0, fromY: 16, fromScale: 0.92 };
  const origin = originPoint();
  // offsetLeft / offsetTop 不受 transform 影响，量到的是面板最终停在遮罩正中的位置。
  const dx = origin.x - (panel.offsetLeft + panel.offsetWidth / 2);
  const dy = origin.y - (panel.offsetTop + panel.offsetHeight / 2);
  const scale = Math.min(MAX_SCALE, Math.max(MIN_SCALE, 1 - Math.hypot(dx, dy) / 1600));
  return { fromX: dx, fromY: dy, fromScale: scale };
}

function onEnter(rawMask: Element, done: () => void): void {
  const mask = rawMask as HTMLElement;
  const panel = mask.querySelector<HTMLElement>(".dialog");
  let motion = motions.get(mask);

  mask.style.pointerEvents = "";
  if (panel) panel.style.willChange = "transform, opacity";

  if (!motion) {
    const { fromX, fromY, fromScale } = measureOrigin(panel);
    // 先占位再建弹簧，保证 onUpdate 闭包拿到完整引用。
    const holder = {} as DialogMotion;
    holder.fromX = fromX;
    holder.fromY = fromY;
    holder.fromScale = fromScale;
    holder.done = null;
    holder.spring = new SpringGroup<DialogKey>(
      { progress: 0, mask: 0 },
      {
        config: SPRINGS.DIALOG,
        precisions: { progress: 0.002, mask: 0.005 },
        onUpdate: (values) => applyDialogFrame(mask, panel, holder, values),
      },
    );
    motion = holder;
    motions.set(mask, motion);
    motion.spring.jump({ progress: 0, mask: 0 });
  }

  motion.done = done;
  motion.spring.setTarget(
    { progress: 1, mask: 1 },
    {
      config: SPRINGS.DIALOG,
      onRest: () => {
        if (motion && motion.done === done) {
          motion.done = null;
          clearDialogStyles(mask, panel);
          done();
        }
      },
    },
  );
}

function onLeave(rawMask: Element, done: () => void): void {
  const mask = rawMask as HTMLElement;
  const panel = mask.querySelector<HTMLElement>(".dialog");
  let motion = motions.get(mask);

  // 退场期间放开遮罩指针事件，避免关闭动画途中挡住用户紧接着去点底层按钮。
  mask.style.pointerEvents = "none";
  if (panel) panel.style.willChange = "transform, opacity";

  if (!motion) {
    const { fromX, fromY, fromScale } = measureOrigin(panel);
    const holder = {} as DialogMotion;
    holder.fromX = fromX;
    holder.fromY = fromY;
    holder.fromScale = fromScale;
    holder.done = null;
    holder.spring = new SpringGroup<DialogKey>(
      { progress: 1, mask: 1 },
      {
        config: SPRINGS.DIALOG,
        precisions: { progress: 0.002, mask: 0.005 },
        onUpdate: (values) => applyDialogFrame(mask, panel, holder, values),
      },
    );
    motion = holder;
    motions.set(mask, motion);
    motion.spring.jump({ progress: 1, mask: 1 });
  }

  motion.done = done;
  motion.spring.setTarget(
    { progress: 0, mask: 0 },
    {
      // 退场比入场更果断：刚度更高、阻尼足、绝不拖泥带水。
      config: { stiffness: 480, damping: 36, mass: 1 },
      onRest: () => {
        if (motion && motion.done === done) {
          motion.done = null;
          clearDialogStyles(mask, panel);
          done();
        }
      },
    },
  );
}

function onCancelled(rawMask: Element): void {
  const mask = rawMask as HTMLElement;
  const motion = motions.get(mask);
  if (!motion) return;
  // 只作废上一次的 done 回调，保留弹簧此刻的真实进度与速度，交由反向 enter/leave 无缝接管。
  motion.done = null;
}
</script>
