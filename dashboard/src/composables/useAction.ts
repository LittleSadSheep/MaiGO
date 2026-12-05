/** 写操作统一处理：运行中禁用按钮、失败进全局消息区并带上下文日志、成功可选提示。
 * 所有发往看板的写请求（POST/PATCH/DELETE）都应经由这里，不允许静默吞掉异常。
 */
import { ref, type Ref } from "vue";
import { useMessages } from "./useMessages";

export interface RunActionOptions {
  /** 操作名，用于日志与错误信息前缀，例如“删除主线”。 */
  actionName: string;
  /** 成功且传入提示文字时，在全局消息区显示一句成功提示。 */
  successMessage?: string;
}

export interface UseActionReturn {
  /** 当前是否有写操作在运行；用于禁用按钮。 */
  running: Ref<boolean>;
  /** 执行一个写操作。抛出的错误已按约定处理过，调用方一般只需 `void run(...)`。 */
  run: <T>(work: () => Promise<T>, options: RunActionOptions) => Promise<T | undefined>;
}

export function useAction(): UseActionReturn {
  const running = ref(false);
  const { showError, showSuccess } = useMessages();

  async function run<T>(work: () => Promise<T>, options: RunActionOptions): Promise<T | undefined> {
    if (running.value) return undefined;
    running.value = true;
    try {
      const result = await work();
      if (options.successMessage) showSuccess(options.successMessage);
      return result;
    } catch (error) {
      // 失败三件事：控制台留上下文日志、全局消息区显示、不再向上抛（调用方无需各自 try/catch）。
      console.error(`[${options.actionName}] 操作失败`, error);
      const detail = error instanceof Error ? error.message : String(error);
      showError(`${options.actionName}失败：${detail}`);
      return undefined;
    } finally {
      running.value = false;
    }
  }

  return { running, run };
}
