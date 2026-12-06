/** v-slide-indicator：在容器里放一条跟着“当前项”滑动的线或一个框。
 *
 * 用法：
 *   <nav class="topbar-nav" v-slide-indicator="{ variant: 'underline', selector: '.nav-link.on',
 *                                               hoverSelector: '.nav-link:hover' }">
 *   <div class="track mem" v-slide-indicator="{ variant: 'ring', selector: '.slotblock.picked' }">
 *
 * 只画“标记”（下划线、描边框），不画铺满的底色：底色滑过文字会把反色的字拖成看不清。
 *
 * 位置由这里量出目标项的 offsetLeft / offsetTop / offsetWidth / offsetHeight，写进 <rect> 的属性；
 * 滑动靠 CSS 对 SVG 几何属性的过渡（见 styles.css 的 .slide-ind）。
 * 容器要 position: relative；下划线那种垫在下面的标记还需要 isolation: isolate。
 *
 * 给了 hoverSelector 就优先跟鼠标：鼠标在哪个项上指示器就滑到哪个项（换成浅色），
 * 鼠标离开容器就滑回当前项（换回墨色）。这样一条线从头滑到尾，不是每一格各自亮一下。
 *
 * 量到第一下之后给容器加 has-ind 类：各容器据此去掉自己那套“当前项”的静态描边，
 * 改由这块指示器提供，避免两套同时出现。
 */
import type { Directive } from "vue";

export type SlideVariant = "underline" | "ring";

export interface SlideIndicatorValue {
  /** underline：贴当前项底边的一条细线；ring：只描边的框。 */
  variant?: SlideVariant;
  /** 当前项的选择器，在容器里找；默认 ".on"。 */
  selector?: string;
  /** 鼠标所在项的选择器（可选）。给了以后指示器优先跟鼠标，离开容器时滑回当前项。 */
  hoverSelector?: string;
  /** ring 的圆角（像素）；不给就是直角。 */
  radius?: number;
}

const SVG_NS = "http://www.w3.org/2000/svg";
const READY_CLASS = "has-ind";
/** 量到第一下之后给 <svg> 加这个类，过渡才开（见 styles.css 的 .slide-ind.is-tracking）。 */
const TRACKING_CLASS = "is-tracking";
const HOVER_CLASS = "is-hover";

interface SlideState {
  svg: SVGSVGElement;
  rect: SVGRectElement;
  observer: ResizeObserver;
  selector: string;
  hoverSelector: string | null;
  variant: SlideVariant;
  /** 已经量到过第一下；之后才允许过渡，免得首帧从 0 滑过来。 */
  measured: boolean;
  /** 正在被观察尺寸的目标项；换了一个就改观察对象。 */
  observed: HTMLElement | null;
  /** 上一次指针所在项；没变就不重量。 */
  lastHovered: HTMLElement | null;
  /** 摘掉指针监听的函数；没监听时为空。 */
  removePointerListeners: (() => void) | null;
}

const states = new WeakMap<HTMLElement, SlideState>();

/** 把指示器摆到目标项上（鼠标所在项优先，其次当前项）；都找不到时收成零宽。 */
function place(el: HTMLElement): void {
  const state = states.get(el);
  if (!state) return;
  const active = el.querySelector<HTMLElement>(state.selector);
  const hovered = state.hoverSelector ? el.querySelector<HTMLElement>(state.hoverSelector) : null;
  const target = hovered ?? active;
  // 停在别的项上时换成浅色，停在当前项上或鼠标不在时是墨色。
  state.svg.classList.toggle(HOVER_CLASS, hovered !== null && hovered !== active);
  if (state.observed !== target) {
    if (state.observed) state.observer.unobserve(state.observed);
    if (target) state.observer.observe(target);
    state.observed = target;
  }
  if (!target) {
    state.rect.setAttribute("width", "0");
    return;
  }
  // ring 的描边画在框内：整体内缩半个线宽，外沿才正好贴着目标项的边。
  const inset = state.variant === "ring" ? 1 : 0;
  const x = target.offsetLeft + inset;
  const y = target.offsetTop + inset;
  const width = Math.max(0, target.offsetWidth - inset * 2);
  const height = Math.max(0, target.offsetHeight - inset * 2);
  state.rect.setAttribute("x", String(x));
  state.rect.setAttribute("y", state.variant === "underline" ? String(y + height - 2) : String(y));
  state.rect.setAttribute("width", String(width));
  state.rect.setAttribute("height", state.variant === "underline" ? "2" : String(height));
  if (!state.measured) {
    state.measured = true;
    el.classList.add(READY_CLASS);
    // 下一帧再开过渡：首帧的位置是直接摆过去的，不该从零滑过来。
    window.requestAnimationFrame(() => state.svg.classList.add(TRACKING_CLASS));
  }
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

    const state: SlideState = {
      svg,
      rect,
      // 容器或目标项的尺寸变了（窗口缩放、字体换上、字数变了）就重量一次。
      observer: new ResizeObserver(() => place(el)),
      selector: binding.value?.selector ?? ".on",
      hoverSelector: binding.value?.hoverSelector ?? null,
      variant,
      measured: false,
      observed: null,
      lastHovered: null,
      removePointerListeners: null,
    };
    states.set(el, state);
    state.observer.observe(el);
    place(el);

    if (state.hoverSelector) {
      // 指针在容器里移动时，鼠标所在项变了才重量；离开容器时滑回当前项。
      const onPointerMove = (): void => {
        const hovered = el.querySelector<HTMLElement>(state.hoverSelector!);
        if (hovered === state.lastHovered) return;
        state.lastHovered = hovered;
        place(el);
      };
      const onPointerLeave = (): void => {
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
    // 当前项换了一个（或还是同一个但尺寸变了）：量到新位置，CSS 过渡负责滑过去。
    place(el);
  },

  unmounted(el) {
    const state = states.get(el);
    if (!state) return;
    state.observer.disconnect();
    state.removePointerListeners?.();
    state.svg.remove();
    el.classList.remove(READY_CLASS);
    states.delete(el);
  },
};
