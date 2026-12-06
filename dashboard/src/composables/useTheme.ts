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

const currentMode = ref<ThemeMode>(readStoredMode());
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

/** 把解析结果写进 <html>。
 *  换外观是整页换一套颜色：先把全页的过渡停一帧，让新颜色一次性落下，
 *  否则按钮、选中格这些带颜色过渡的元素会各自淡过去，看着像闪。 */
function apply(): void {
  const root = document.documentElement;
  const next = resolve(currentMode.value);
  if (root.dataset.theme === next) return;
  root.classList.add("theme-switch");
  root.dataset.theme = next;
  // 两帧之后放开过渡：第一帧已经用新颜色画完，这时再摘掉类不会触发任何补间。
  window.requestAnimationFrame(() => {
    window.requestAnimationFrame(() => root.classList.remove("theme-switch"));
  });
}

export interface UseThemeReturn {
  /** 用户选的那一档。 */
  mode: Ref<ThemeMode>;
  /** 换一档并记到浏览器本地；下次打开时在首屏就按这一档显示。 */
  setMode: (mode: ThemeMode) => void;
}

export function useTheme(): UseThemeReturn {
  // 首次调用时核对一次（内联脚本已经写过，通常什么都不用改），并开始听系统外观的变化。
  apply();
  if (!listening) {
    listening = true;
    window.matchMedia("(prefers-color-scheme: dark)").addEventListener("change", () => apply());
  }

  function setMode(mode: ThemeMode): void {
    if (mode === currentMode.value) return;
    currentMode.value = mode;
    try {
      window.localStorage.setItem(STORAGE_KEY, mode);
    } catch {
      // 记不下来只影响下次打开时的默认外观，本次切换照常生效。
    }
    apply();
  }

  return { mode: currentMode, setMode };
}
