/** 指针聚光：指针在面板（.panel）或带 data-spot 的块上移动时，把指针相对这一块的位置
 * 写进它的 --mx / --my，样式那边据此画一团跟着指针走的淡光（见 styles.css 的 .panel::before）。
 *
 * 整页只装一个监听：指针移动 → 找最近的可聚光块 → 下一帧再写变量（一帧只写一次，不抢主线程）。
 * 从一块移到另一块时，把上一块的变量清掉，光团不会停在离开的地方。
 */

const SPOT_SELECTOR = ".panel, [data-spot]";

let installed = false;
let pending: { el: HTMLElement; x: number; y: number } | null = null;
let frame = 0;
let lastEl: HTMLElement | null = null;

function flush(): void {
  frame = 0;
  const next = pending;
  pending = null;
  if (!next) return;
  // 换了一块：先把上一块的光团挪到画面外，免得两块同时亮。
  if (lastEl && lastEl !== next.el) {
    lastEl.style.removeProperty("--mx");
    lastEl.style.removeProperty("--my");
  }
  lastEl = next.el;
  next.el.style.setProperty("--mx", `${next.x.toFixed(0)}px`);
  next.el.style.setProperty("--my", `${next.y.toFixed(0)}px`);
}

function onPointerMove(event: PointerEvent): void {
  // 触屏拖动不需要聚光，只跟鼠标与触控笔。
  if (event.pointerType === "touch") return;
  const target = event.target instanceof Element ? event.target.closest<HTMLElement>(SPOT_SELECTOR) : null;
  if (!target) {
    if (lastEl) {
      lastEl.style.removeProperty("--mx");
      lastEl.style.removeProperty("--my");
      lastEl = null;
    }
    return;
  }
  const rect = target.getBoundingClientRect();
  pending = { el: target, x: event.clientX - rect.left, y: event.clientY - rect.top };
  if (!frame) frame = window.requestAnimationFrame(flush);
}

/** 在 main.ts 里装一次；用户关掉了动效时不装，面板就只剩静态描边。 */
export function installSpotlight(): void {
  if (installed) return;
  installed = true;
  if (window.matchMedia("(prefers-reduced-motion: reduce)").matches) return;
  window.addEventListener("pointermove", onPointerMove, { passive: true });
}
