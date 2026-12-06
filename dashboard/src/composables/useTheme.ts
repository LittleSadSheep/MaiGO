/** 外观：浅色、深色、跟随系统。
 *
 * 解析好的结果（light / dark）写进 <html> 的 data-theme，样式只看这个属性；
 * 用户选的是哪一档记在浏览器本地，下次打开时由 index.html 里的内联脚本赶在样式生效前先定好，
 * 免得先亮一下再变暗。选了“跟随系统”时，系统外观变了就重新解析。
 */
import { ref, type Ref } from "vue";

export type ThemeMode = "light" | "dark" | "system";
export type ResolvedTheme = "light" | "dark";

/** 本地存储键。index.html 的内联脚本里用的是同一个字符串，改这里要一起改。 */
const STORAGE_KEY = "maigo_theme";

export const THEME_MODES: Array<{ mode: ThemeMode; label: string }> = [
  { mode: "light", label: "浅色" },
  { mode: "dark", label: "深色" },
  { mode: "system", label: "跟随系统" },
];

/** 全页颜色过渡的时长（毫秒），与 styles.css 里 .theme-switching 的时长一致，多留一点余量再摘类。 */
const SWITCH_MS = 380;

const currentMode = ref<ThemeMode>(readStoredMode());
let switchTimer: number | null = null;
let listening = false;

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

/** 把解析结果写进 <html>；animate 为真时给全页一次短暂的颜色过渡（见 styles.css 的 .theme-switching）。 */
function apply(animate: boolean): void {
  const root = document.documentElement;
  const next = resolve(currentMode.value);
  if (root.dataset.theme === next) return;
  root.dataset.theme = next;
  if (!animate) return;
  // 先摘再挂（中间强制重排一次），连点两下也能重新过渡；到点摘掉，全页恢复各自的常态过渡。
  root.classList.remove("theme-switching");
  void root.offsetWidth;
  root.classList.add("theme-switching");
  if (switchTimer !== null) window.clearTimeout(switchTimer);
  switchTimer = window.setTimeout(() => {
    root.classList.remove("theme-switching");
    switchTimer = null;
  }, SWITCH_MS);
}

export interface UseThemeReturn {
  /** 用户选的那一档。 */
  mode: Ref<ThemeMode>;
  /** 换一档并记到浏览器本地；下次打开时在首屏就按这一档显示。 */
  setMode: (mode: ThemeMode) => void;
}

export function useTheme(): UseThemeReturn {
  // 首次调用时核对一次（内联脚本已经写过，通常什么都不用改），并开始听系统外观的变化。
  apply(false);
  if (!listening) {
    listening = true;
    window.matchMedia("(prefers-color-scheme: dark)").addEventListener("change", () => apply(true));
  }

  function setMode(mode: ThemeMode): void {
    if (mode === currentMode.value) return;
    currentMode.value = mode;
    try {
      window.localStorage.setItem(STORAGE_KEY, mode);
    } catch {
      // 记不下来只影响下次打开时的默认外观，本次切换照常生效。
    }
    apply(true);
  }

  return { mode: currentMode, setMode };
}
