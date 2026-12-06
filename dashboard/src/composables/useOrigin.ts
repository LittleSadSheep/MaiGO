/** 浮层的“来处”：最近一次指针按下的位置，或最近一次用键盘激活的按钮。
 *
 * 对话框据此从触发它的那一点长出来、关掉时回到那一点：运动方向跟着上一次操作的位置走，
 * 而不是凭空从屏幕中间冒出来。整个页面共用一份来处，装一次即可。
 */

type Origin = { kind: "pointer"; x: number; y: number } | { kind: "element"; el: Element };

let lastOrigin: Origin | null = null;
let installed = false;

function recordPointer(event: PointerEvent): void {
  lastOrigin = { kind: "pointer", x: event.clientX, y: event.clientY };
}

function recordKey(event: KeyboardEvent): void {
  // 只有 Enter 与空格算“按下了一个按钮”；其余按键（翻页、快捷键）不改变来处。
  if (event.key !== "Enter" && event.key !== " ") return;
  const el = document.activeElement;
  if (el && el !== document.body) lastOrigin = { kind: "element", el };
}

/** 在 main.ts 里装一次：捕获阶段监听，按钮自己的处理函数先跑也没关系。 */
export function installOriginTracking(): void {
  if (installed) return;
  installed = true;
  window.addEventListener("pointerdown", recordPointer, true);
  window.addEventListener("keydown", recordKey, true);
}

export interface OriginPoint {
  x: number;
  y: number;
}

/** 来处坐标（视口坐标）。键盘激活的按钮已经不在页面上时退回屏幕中心。 */
export function originPoint(): OriginPoint {
  const origin = lastOrigin;
  if (origin?.kind === "pointer") return { x: origin.x, y: origin.y };
  if (origin?.kind === "element" && origin.el.isConnected) {
    const rect = origin.el.getBoundingClientRect();
    return { x: rect.left + rect.width / 2, y: rect.top + rect.height / 2 };
  }
  return { x: window.innerWidth / 2, y: window.innerHeight / 2 };
}
