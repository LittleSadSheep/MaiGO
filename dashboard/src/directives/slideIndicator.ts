/** v-slide-indicator：在容器里放一条跟着“当前项”滑动的线、框或实心滑块（阻尼弹簧物理驱动）。
 *
 * 用法：
 *   <nav class="topbar-nav" v-slide-indicator="{ variant: 'underline', selector: '.nav-link.on',
 *                                               hoverSelector: '.nav-link:hover' }">
 *   <div class="track mem" v-slide-indicator="{ variant: 'ring', selector: '.slotblock.picked' }">
 *   <div class="seg" v-slide-indicator="{ variant: 'pill' }">
 *
 * 物理可打断与防缝隙抖动：
 * - 位置与尺寸由 4 通道阻尼弹簧驱动，随时换目标保留实时位置与速度平滑转向；
 * - pill 形态用于分段开关（.seg）与筛选筹码栏：实心反白滑块垫在文字下方（z-index: 0），
 *   按钮文字在 z-index: 1 平滑过渡字色，连续快速点击时滑块带着惯性丝滑追赶；
 * - 指针在容器内经过按钮间隙（hoverSelector 暂时命不中）时保持停在最近悬停项上，不抽回激活项。
 */
import type { Directive } from "vue";
import { SPRINGS, SpringGroup } from "../utils/spring";

export type SlideVariant = "underline" | "ring" | "pill";

export interface SlideIndicatorValue {
  /** underline：贴当前项底边的粗线；ring：描边框；pill：实心反白滑动胶囊。 */
  variant?: SlideVariant;
  /** 当前项的选择器，在容器里找；默认 ".on"。 */
  selector?: string;
  /** 鼠标所在项的选择器（可选）。给了以后指示器优先跟鼠标，离开容器时滑回当前项。 */
  hoverSelector?: string;
  /** ring / pill 的圆角（像素）；不给就是直角。 */
  radius?: number;
  /** underline 的粗细（像素）；不给就是 2。 */
  thickness?: number;
}

const SVG_NS = "http://www.w3.org/2000/svg";
const READY_CLASS = "has-ind";
const HOVER_CLASS = "is-hover";

type IndKey = "x" | "y" | "w" | "h";

interface SlideState {
  svg: SVGSVGElement;
  rect: SVGRectElement;
  spring: SpringGroup<IndKey>;
  observer: ResizeObserver;
  selector: string;
  hoverSelector: string | null;
  variant: SlideVariant;
  /** underline 的粗细。 */
  thickness: number;
  /** 已经量到过第一下；首帧瞬移到位，之后才启动弹簧跟踪。 */
  measured: boolean;
  /** 正在被观察尺寸的目标项；换了一个就改观察对象。 */
  observed: HTMLElement | null;
  /** 指针是否在容器内；在容器内经过按钮缝隙时保持锁定在 lastHovered，不复位抽搐。 */
  pointerInside: boolean;
  /** 容器内最近一次命中的悬停项。 */
  lastHovered: HTMLElement | null;
  /** 摘掉指针监听的函数；没监听时为空。 */
  removePointerListeners: (() => void) | null;
}

const states = new WeakMap<HTMLElement, SlideState>();

/** 把弹簧算出的实时几何位置写进 SVG <rect>，宽度不低于 0。 */
function applyRect(rect: SVGRectElement, values: Record<IndKey, number>): void {
  rect.setAttribute("x", values.x.toFixed(2));
  rect.setAttribute("y", values.y.toFixed(2));
  rect.setAttribute("width", Math.max(0, values.w).toFixed(2));
  rect.setAttribute("height", Math.max(0, values.h).toFixed(2));
}

/** 把指示器摆到目标项上（指针在容器内优先跟最近悬停项，离开容器后回当前激活项）。 */
function place(el: HTMLElement, instant = false): void {
  const state = states.get(el);
  if (!state) return;
  const active = el.querySelector<HTMLElement>(state.selector);

  let hovered: HTMLElement | null = null;
  if (state.hoverSelector && state.pointerInside) {
    const direct = el.querySelector<HTMLElement>(state.hoverSelector);
    if (direct) {
      state.lastHovered = direct;
    }
    // 如果落在按钮之间的缝隙里（direct 为 null），继续停在 lastHovered 上，绝不抽回 active。
    if (state.lastHovered && state.lastHovered.isConnected) {
      hovered = state.lastHovered;
    }
  }

  const target = hovered ?? active;
  // 停在别的项上时换成浅色，停在当前项上或鼠标离开后恢复主题色。
  state.svg.classList.toggle(HOVER_CLASS, hovered !== null && hovered !== active);
  if (state.observed !== target) {
    if (state.observed) state.observer.unobserve(state.observed);
    if (target) state.observer.observe(target);
    state.observed = target;
  }
  if (!target) {
    state.spring.setTarget({ w: 0 });
    return;
  }
  // 容器隐藏期间（如在未打开的弹窗或 v-show=false 中）offsetWidth 为 0，等真正可见时再首帧定位。
  if (target.offsetWidth === 0 && target.offsetHeight === 0) return;

  // ring 的描边画在框内：整体内缩半个线宽，外沿才正好贴着目标项的边。
  const inset = state.variant === "ring" ? 1 : 0;
  const x = target.offsetLeft + inset;
  const y = target.offsetTop + inset;
  const width = Math.max(0, target.offsetWidth - inset * 2);
  const height = Math.max(0, target.offsetHeight - inset * 2);
  const goal: Record<IndKey, number> = {
    x,
    y: state.variant === "underline" ? y + height - state.thickness : y,
    w: width,
    h: state.variant === "underline" ? state.thickness : height,
  };

  if (!state.measured) {
    state.measured = true;
    el.classList.add(READY_CLASS);
    state.spring.jump(goal);
    return;
  }
  if (instant) {
    state.spring.jump(goal);
    return;
  }
  state.spring.setTarget(goal);
}

export const slideIndicator: Directive<HTMLElement, SlideIndicatorValue | undefined> = {
  mounted(el, binding) {
    const variant = binding.value?.variant ?? "underline";
    const svg = document.createElementNS(SVG_NS, "svg");
    svg.setAttribute("class", `slide-ind slide-ind--${variant}`);
    svg.setAttribute("aria-hidden", "true");
    const rect = document.createElementNS(SVG_NS, "rect");
    if (binding.value?.radius) {
      rect.setAttribute("rx", String(binding.value.radius));
      rect.setAttribute("ry", String(binding.value.radius));
    }
    svg.appendChild(rect);
    el.appendChild(svg);

    const spring = new SpringGroup<IndKey>(
      { x: 0, y: 0, w: 0, h: 0 },
      {
        config: SPRINGS.SNAPPY,
        precisions: { x: 0.15, y: 0.15, w: 0.15, h: 0.15 },
        onUpdate: (values) => applyRect(rect, values),
      },
    );

    const state: SlideState = {
      svg,
      rect,
      spring,
      // 容器或目标项尺寸变化（窗口缩放、字体加载、动态增减选项）时平滑追上新尺寸。
      observer: new ResizeObserver(() => place(el)),
      selector: binding.value?.selector ?? ".on",
      hoverSelector: binding.value?.hoverSelector ?? null,
      variant,
      thickness: binding.value?.thickness ?? 2,
      measured: false,
      observed: null,
      pointerInside: false,
      lastHovered: null,
      removePointerListeners: null,
    };
    states.set(el, state);
    state.observer.observe(el);
    place(el);

    if (state.hoverSelector) {
      const onPointerMove = (): void => {
        state.pointerInside = true;
        const hovered = el.querySelector<HTMLElement>(state.hoverSelector!);
        // 只有真正命中的按钮变了才更新目标；落在按钮间隙里（hovered 为 null）保持不动。
        if (!hovered || hovered === state.lastHovered) return;
        state.lastHovered = hovered;
        place(el);
      };
      const onPointerLeave = (): void => {
        state.pointerInside = false;
        state.lastHovered = null;
        place(el);
      };
      el.addEventListener("pointermove", onPointerMove);
      el.addEventListener("pointerleave", onPointerLeave);
      state.removePointerListeners = () => {
        el.removeEventListener("pointermove", onPointerMove);
        el.removeEventListener("pointerleave", onPointerLeave);
      };
    }
  },

  updated(el) {
    // 当前项换了一个（或选项异步加载完成后刚出现）：更新弹簧目标，保留此刻速度无缝滑过去。
    place(el);
  },

  unmounted(el) {
    const state = states.get(el);
    if (!state) return;
    state.spring.stop();
    state.observer.disconnect();
    state.removePointerListeners?.();
    state.svg.remove();
    el.classList.remove(READY_CLASS);
    states.delete(el);
  },
};
