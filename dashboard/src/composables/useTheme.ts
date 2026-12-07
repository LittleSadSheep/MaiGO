/** 外观：日间（浅色）、夜间（深色）、跟随系统。
 *
 * 解析好的结果（light / dark）写进 <html> 的 data-theme，样式只看这个属性；
 * 用户选的是哪一档记在浏览器本地，下次打开时由 index.html 里的内联脚本赶在样式生效前先定好，
 * 免得先亮一下再变暗。选了“跟随系统”时，系统外观变了就重新解析。
 *
 * 零延迟、100% 可打断的切换动效：
 * 为什么放弃浏览器原生 document.startViewTransition：
 * - Chromium 截屏准备阶段会强制冻结输入 ~150ms，高速连续点切换按钮时页面明显跟不上；
 * - 改用全页统一节奏的色彩平滑渐变（.theme-morph，所有色块同频过渡、随时反向打断无延迟）
 *   配合从点击位置向外扩散的全屏径向光波涟漪（纯视觉层 pointer-events: none，高速连点可叠加多圈同心波），
 *   0ms 响应且 100% 覆盖屏幕四角，绝不丢点击、绝不留左下角残块。
 */
import { ref, type Ref } from "vue";

export type ThemeMode = "light" | "dark" | "system";
export type ResolvedTheme = "light" | "dark";

/** 本地存储键。index.html 的内联脚本里用的是同一个字符串，改这里要一起改。 */
const STORAGE_KEY = "maigo_theme";
/** 全页同步色彩渐变持续时长（毫秒），结束后摘掉 .theme-morph，避免平时影响其他过渡。 */
const MORPH_DURATION_MS = 320;

export const THEME_MODES: Array<{ mode: ThemeMode; label: string; shortLabel: string }> = [
  { mode: "light", label: "浅色（日间）", shortLabel: "日间" },
  { mode: "dark", label: "深色（夜间）", shortLabel: "夜间" },
  { mode: "system", label: "跟随系统", shortLabel: "自动" },
];

const currentMode = ref<ThemeMode>(readStoredMode());
const resolvedTheme = ref<ResolvedTheme>(resolve(currentMode.value));
let listening = false;
let morphTimer: number | null = null;

function readStoredMode(): ThemeMode {
  try {
    const stored = window.localStorage.getItem(STORAGE_KEY);
    return stored === "light" || stored === "dark" ? stored : "system";
  } catch {
    // 本地存储不可用（隐私模式、被禁用）时按“跟随系统”处理，不影响使用。
    return "system";
  }
}

function resolve(mode: ThemeMode): ResolvedTheme {
  if (mode !== "system") return mode;
  return window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
}

/** 从点击处荡开一圈全屏径向光波（不拦截指针事件，高速连点自动叠加多圈同心波并各自销毁）。 */
function spawnRipple(origin: ThemeOrigin, toTheme: ResolvedTheme): void {
  const vw = Math.max(window.innerWidth, document.documentElement.clientWidth);
  const vh = Math.max(window.innerHeight, document.documentElement.clientHeight);
  const radius = Math.ceil(Math.hypot(Math.max(origin.x, vw - origin.x), Math.max(origin.y, vh - origin.y)) * 1.15);

  const wave = document.createElement("div");
  wave.className = `theme-wave ${toTheme === "dark" ? "to-dark" : "to-light"}`;
  wave.setAttribute("aria-hidden", "true");
  wave.style.left = `${origin.x}px`;
  wave.style.top = `${origin.y}px`;
  wave.style.width = `${radius * 2}px`;
  wave.style.height = `${radius * 2}px`;
  document.body.appendChild(wave);

  const anim = wave.animate(
    [
      { transform: "translate(-50%, -50%) scale(0)", opacity: 0.9 },
      { transform: "translate(-50%, -50%) scale(0.55)", opacity: 0.45, offset: 0.45 },
      { transform: "translate(-50%, -50%) scale(1.06)", opacity: 0 },
    ],
    {
      duration: 520,
      easing: "cubic-bezier(0.22, 1, 0.36, 1)",
      fill: "forwards",
    },
  );
  anim.onfinish = () => wave.remove();
  anim.oncancel = () => wave.remove();
}

/** 把解析结果写进 <html>。
 *  给了 origin（手动点击切换）且未关闭动效时，全页同步进入 320ms 平滑色彩渐变并释放径向光波；
 *  连续高速点击时立即重置计时器、直接从当前中间色丝滑倒回，零卡顿、零吞点击。 */
function apply(origin?: ThemeOrigin): void {
  const root = document.documentElement;
  const next = resolve(currentMode.value);
  resolvedTheme.value = next;
  if (root.dataset.theme === next) return;

  const reduced = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  if (!origin || reduced) {
    root.dataset.theme = next;
    return;
  }

  root.classList.add("theme-morph");
  root.dataset.theme = next;
  spawnRipple(origin, next);

  if (morphTimer !== null) window.clearTimeout(morphTimer);
  morphTimer = window.setTimeout(() => {
    morphTimer = null;
    root.classList.remove("theme-morph");
  }, MORPH_DURATION_MS + 40);
}

/** 换外观时径向光波的起点（视口坐标）。 */
export interface ThemeOrigin {
  x: number;
  y: number;
}

export interface UseThemeReturn {
  /** 用户选的那一档。 */
  mode: Ref<ThemeMode>;
  /** 当前实际生效的浅色/深色。 */
  resolved: Ref<ResolvedTheme>;
  /** 换一档并记到浏览器本地；下次打开时在首屏就按这一档显示。 */
  setMode: (mode: ThemeMode, origin?: ThemeOrigin) => void;
  /** 按“当前为亮则切夜、当前为暗则切日”快速切换（对齐遥测控制台单按钮体验）。 */
  toggleDayNight: (origin?: ThemeOrigin) => void;
}

export function useTheme(): UseThemeReturn {
  // 首次调用时核对一次（内联脚本已经写过，通常什么都不用改），并开始听系统外观的变化。
  apply();
  if (!listening) {
    listening = true;
    window.matchMedia("(prefers-color-scheme: dark)").addEventListener("change", () => apply());
  }

  function setMode(mode: ThemeMode, origin?: ThemeOrigin): void {
    if (mode === currentMode.value) return;
    currentMode.value = mode;
    try {
      window.localStorage.setItem(STORAGE_KEY, mode);
    } catch {
      // 记不下来只影响下次打开时的默认外观，本次切换照常生效。
    }
    apply(origin);
  }

  function toggleDayNight(origin?: ThemeOrigin): void {
    setMode(resolvedTheme.value === "dark" ? "light" : "dark", origin);
  }

  return { mode: currentMode, resolved: resolvedTheme, setMode, toggleDayNight };
}
