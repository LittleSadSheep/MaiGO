/** 后端 SSE 实时通知流订阅（GET /api/v1/stream/notifications）。
 *
 * 为什么不用浏览器自带的 EventSource：后端设置了访问令牌时 EventSource 带不上
 * Authorization 头，所以用 fetch 读流并自己解析 SSE 帧。
 * 连续多帧会合并成一次回调（约 200ms 窗口），避免页面在事件突发时反复重新取数。
 */
import { ref } from "vue";
import { getStoredToken, notifyAuthRequired, TOKEN_CHANGED_EVENT } from "../api/client";

/** 后端实际推送的事件类型（核对 src/maigo/core/ingest.py、sessions.py 与各路由的 broker.publish）。 */
export type ServerEventType =
  | "connected"
  | "brief_updated"
  | "events_ingested"
  | "session_signal"
  | "signal_updated"
  | "presence_updated"
  | "interaction_logged"
  | "board_message"
  | "board_read";

export type ServerEventHandler = (data: unknown) => void;

/** 断线重连的初始等待（毫秒），按 1.5 倍退避，封顶 15 秒。 */
const RECONNECT_DELAY_BASE_MS = 1000;
const RECONNECT_DELAY_MAX_MS = 15000;
/** 多帧合并窗口（毫秒）。 */
const COALESCE_WINDOW_MS = 200;

/** 通知流链路状态：连上并拿到响应体时为 true，断线重连期间为 false。顶栏的链路灯看这个。 */
const linkUp = ref<boolean>(false);
/** 每收到一帧服务端事件就加一；顶栏据此让链路灯闪一下，提示“刚有数据进来”。 */
const eventPulse = ref<number>(0);

interface SubscriptionState {
  handlers: Map<ServerEventType, Set<ServerEventHandler>>;
  controller: AbortController | null;
  reconnectTimer: number | null;
  reconnectDelayMs: number;
  tokenListenerTarget: Window;
}

// 模块级单例：整个应用只需要一条通知流连接，多个页面共享同一个订阅分发。
const state: SubscriptionState = {
  handlers: new Map(),
  controller: null,
  reconnectTimer: null,
  reconnectDelayMs: RECONNECT_DELAY_BASE_MS,
  tokenListenerTarget: window,
};

/** 每种事件类型各自待合并的数据；窗口到期统一 flush 一次。 */
const pendingEvents = new Map<ServerEventType, unknown[]>();
let coalesceTimer: number | null = null;

function scheduleFlush(): void {
  if (coalesceTimer !== null) return;
  coalesceTimer = window.setTimeout(() => {
    coalesceTimer = null;
    for (const [eventType, dataList] of pendingEvents) {
      const handlers = state.handlers.get(eventType);
      if (!handlers) continue;
      // 合并窗口内只回调一次；最后一条数据最完整，只把最后一条交给页面。
      const lastData = dataList[dataList.length - 1];
      for (const handler of handlers) {
        try {
          handler(lastData);
        } catch (error) {
          // 页面自己的处理器出错不该拖垮通知分发，记录后继续。
          console.error("[server-events] 事件处理器出错", eventType, error);
        }
      }
    }
    pendingEvents.clear();
  }, COALESCE_WINDOW_MS);
}

function dispatch(eventType: ServerEventType, data: unknown): void {
  if (!state.handlers.has(eventType)) return;
  const list = pendingEvents.get(eventType) ?? [];
  list.push(data);
  pendingEvents.set(eventType, list);
  scheduleFlush();
}

/** 解析一段 SSE 文本，产出 [事件类型, 数据] 序列。data 可能跨多行，按 SSE 规范拼接。 */
function parseSseChunk(chunk: string): Array<[ServerEventType, string]> {
  const frames: Array<[ServerEventType, string]> = [];
  for (const rawFrame of chunk.split("\n\n")) {
    let eventType: ServerEventType | null = null;
    const dataLines: string[] = [];
    for (const line of rawFrame.split("\n")) {
      if (line.startsWith(":")) continue; // keepalive 注释行
      if (line.startsWith("event:")) eventType = line.slice(6).trim() as ServerEventType;
      if (line.startsWith("data:")) dataLines.push(line.slice(5).trimStart());
    }
    if (eventType !== null) frames.push([eventType, dataLines.join("\n")]);
  }
  return frames;
}

async function connectLoop(signal: AbortSignal): Promise<void> {
  // 后端路由要求 Bearer 令牌；未设令牌时也照常带空，由服务端决定是否放行。
  while (!signal.aborted) {
    try {
      const headers: Record<string, string> = { Accept: "text/event-stream" };
      const token = getStoredToken();
      if (token) headers.Authorization = `Bearer ${token}`;
      const res = await fetch("/api/v1/stream/notifications", { headers, signal });
      if (res.status === 401) {
        // 服务端拒绝鉴权时暂停退避重连并通知顶层弹窗，避免无效令牌持续刷日志；
        // 用户通过登录弹窗写入新令牌后，TOKEN_CHANGED_EVENT 会立即重连。
        linkUp.value = false;
        notifyAuthRequired("无效或缺失的 Bearer 访问令牌");
        return;
      }
      if (!res.ok || !res.body) throw new Error(`通知流连接失败 (${res.status})`);

      const reader = res.body.getReader();
      const decoder = new TextDecoder();
      let buffer = "";
      state.reconnectDelayMs = RECONNECT_DELAY_BASE_MS;
      linkUp.value = true;
      for (;;) {
        const { done, value } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        // 帧以空行结尾；最后一段可能不完整，留在缓冲区等下一块。
        const lastBreak = buffer.lastIndexOf("\n\n");
        if (lastBreak === -1) continue;
        const ready = buffer.slice(0, lastBreak + 2);
        buffer = buffer.slice(lastBreak + 2);
        for (const [eventType, dataText] of parseSseChunk(ready)) {
          let data: unknown = null;
          if (dataText) {
            try {
              data = JSON.parse(dataText) as unknown;
            } catch {
              data = dataText;
            }
          }
          eventPulse.value += 1;
          dispatch(eventType, data);
        }
      }
    } catch (error) {
      linkUp.value = false;
      if (signal.aborted) return; // 主动取消不算错误，也不再重连。
      console.error("[server-events] 通知流断开，稍后重连", error);
    }
    // 服务端正常关流也算断线，等重连成功再亮灯。
    linkUp.value = false;
    if (signal.aborted) return;
    // 断线退避重连后再检查一次令牌：令牌变化会中断旧连接并触发这里。
    await new Promise<void>((resolve) => {
      state.reconnectTimer = window.setTimeout(resolve, state.reconnectDelayMs);
    });
    state.reconnectDelayMs = Math.min(state.reconnectDelayMs * 1.5, RECONNECT_DELAY_MAX_MS);
  }
}

function startConnection(): void {
  if (state.controller) return;
  const controller = new AbortController();
  state.controller = controller;
  void connectLoop(controller.signal);
}

function stopConnection(): void {
  if (state.reconnectTimer !== null) {
    window.clearTimeout(state.reconnectTimer);
    state.reconnectTimer = null;
  }
  state.controller?.abort();
  state.controller = null;
}

/** 令牌变化后重开连接（fetch 每次取最新令牌，旧连接的 Authorization 已定死）。 */
function handleTokenChanged(): void {
  stopConnection();
  if (state.handlers.size > 0) startConnection();
}

let tokenListenerInstalled = false;

export function useServerEvents() {
  /** 订阅某类服务端事件，返回取消订阅函数。组件卸载时务必调用返回的函数。 */
  function onServerEvent(eventType: ServerEventType, handler: ServerEventHandler): () => void {
    let set = state.handlers.get(eventType);
    if (!set) {
      set = new Set();
      state.handlers.set(eventType, set);
    }
    set.add(handler);
    if (!tokenListenerInstalled) {
      tokenListenerInstalled = true;
      state.tokenListenerTarget.addEventListener(TOKEN_CHANGED_EVENT, handleTokenChanged);
    }
    startConnection();
    return () => {
      const current = state.handlers.get(eventType);
      if (!current) return;
      current.delete(handler);
      if (current.size === 0) state.handlers.delete(eventType);
      // 没有任何订阅者时挂起连接，避免空转。
      if (state.handlers.size === 0) stopConnection();
    };
  }

  return { onServerEvent, linkUp, eventPulse };
}
