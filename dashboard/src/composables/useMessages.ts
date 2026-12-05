/** 全局消息区状态：成功提示自动消失，错误提示手动关闭。
 * 状态放在模块级单例上，供 useAction 与 MessageBox.vue 共享。
 */
import { reactive } from "vue";

export interface AppMessage {
  id: number;
  kind: "success" | "error";
  text: string;
}

interface MessageState {
  messages: AppMessage[];
}

// 模块级单例：整个应用共用一个消息列表，任何地方写入这里都渲染到全局消息区。
const state = reactive<MessageState>({ messages: [] });

let nextId = 1;

/** 成功提示默认展示时长（毫秒），到时自动消失。 */
const SUCCESS_TTL_MS = 4000;

export function useMessages() {
  function showSuccess(text: string): void {
    const id = nextId++;
    state.messages.push({ id, kind: "success", text });
    // 成功提示到期自动移除；错误提示不走这里，只能手动关。
    window.setTimeout(() => dismiss(id), SUCCESS_TTL_MS);
  }

  function showError(text: string): void {
    const id = nextId++;
    state.messages.push({ id, kind: "error", text });
  }

  function dismiss(id: number): void {
    const index = state.messages.findIndex((m) => m.id === id);
    if (index >= 0) state.messages.splice(index, 1);
  }

  return { messages: state.messages, showSuccess, showError, dismiss };
}
