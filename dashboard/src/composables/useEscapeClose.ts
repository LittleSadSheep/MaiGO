/** 对话框按 Esc 关闭。
 * 各对话框共用这一份键盘监听：对话框显示期间按 Esc 等同于点“取消”。
 * 页面被 keep-alive 保活、切走后监听还在，所以每次按键都先问一遍对话框当前是否显示。 */

import { onMounted, onUnmounted, toValue, type MaybeRefOrGetter } from "vue";

/** `isVisible` 可以直接传响应式的开关，也可以传一个返回当前是否显示的函数。 */
export function useEscapeClose(isVisible: MaybeRefOrGetter<boolean>, close: () => void): void {
  function handleKeydown(event: KeyboardEvent): void {
    if (event.key === "Escape" && toValue(isVisible)) close();
  }

  onMounted(() => window.addEventListener("keydown", handleKeydown));
  onUnmounted(() => window.removeEventListener("keydown", handleKeydown));
}
