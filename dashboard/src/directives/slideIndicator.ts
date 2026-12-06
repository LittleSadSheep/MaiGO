/** v-slide-indicator：在容器里放一块跟着“当前项”滑动的底、一条线或一个框。
 *
 * 用法：
 *   <div class="seg" v-slide-indicator>                      选中块（铺满 .on 的高度）
 *   <nav class="topbar-nav" v-slide-indicator="{ variant: 'underline', selector: '.nav-link.on' }">
 *   <div class="track mem" v-slide-indicator="{ variant: 'ring', selector: '.slotblock.picked' }">
 *
 * 位置由这里量出当前项的 offsetLeft / offsetTop / offsetWidth / offsetHeight，写进 <rect> 的属性；
 * 滑动靠 CSS 对 SVG 几何属性的过渡（见 styles.css 的 .slide-ind）。
 * 容器要 position: relative；铺底的两种（thumb / underline）还需要 isolation: isolate。
 *
 * 量到第一下之后给容器加 has-ind 类：各容器据此去掉自己那套“当前项”的静态底色或描边，
 * 改由这块指示器提供，避免两套同时出现。
 */
import type { Directive } from "vue";

export type SlideVariant = "thumb" | "underline" | "ring";

export interface SlideIndicatorValue {
  /** thumb：铺满当前项的一块底；underline：贴当前项底边的一条细线；ring：只描边的框。 */
  variant?: SlideVariant;
  /** 当前项的选择器，在容器里找；默认 ".on"。 */
  selector?: string;
  /** ring 的圆角（像素）；不给就是直角。 */
  radius?: number;
}

const SVG_NS = "http://www.w3.org/2000/svg";
const READY_CLASS = "has-ind";
const LIVE_CLASS = "is-live";

interface SlideState {
  svg: SVGSVGElement;
  rect: SVGRectElement;
  observer: ResizeObserver;
  selector: string;
  variant: SlideVariant;
  /** 已经量到过第一下；之后才允许过渡，免得首帧从 0 滑过来。 */
  measured: boolean;
  /** 正在被观察尺寸的当前项；换了一个就改观察对象。 */
  observed: HTMLElement | null;
}

const states = new WeakMap<HTMLElement, SlideState>();

/** 把指示器摆到当前项上；找不到当前项时收成零宽。 */
function place(el: HTMLElement): void {
  const state = states.get(el);
  if (!state) return;
  const target = el.querySelector<HTMLElement>(state.selector);
  if (state.observed !== target) {
    if (state.observed) state.observer.unobserve(state.observed);
    if (target) state.observer.observe(target);
    state.observed = target;
  }
  if (!target) {
    state.rect.setAttribute("width", "0");
    return;
  }
  // ring 的描边画在框内：整体内缩半个线宽，外沿才正好贴着当前项的边。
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
    window.requestAnimationFrame(() => state.svg.classList.add(LIVE_CLASS));
  }
}

export const slideIndicator: Directive<HTMLElement, SlideIndicatorValue | undefined> = {
  mounted(el, binding) {
    const variant = binding.value?.variant ?? "thumb";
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
      // 容器或当前项的尺寸变了（窗口缩放、字体换上、字数变了）就重量一次。
      observer: new ResizeObserver(() => place(el)),
      selector: binding.value?.selector ?? ".on",
      variant,
      measured: false,
      observed: null,
    };
    states.set(el, state);
    state.observer.observe(el);
    place(el);
  },

  updated(el) {
    // 当前项换了一个（或还是同一个但尺寸变了）：量到新位置，CSS 过渡负责滑过去。
    place(el);
  },

  unmounted(el) {
    const state = states.get(el);
    if (!state) return;
    state.observer.disconnect();
    state.svg.remove();
    el.classList.remove(READY_CLASS);
    states.delete(el);
  },
};
