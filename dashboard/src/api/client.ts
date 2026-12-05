/** MaiGO 看板前端 HTTP API 轻量客户端。 */

const TOKEN_STORAGE_KEY = "maigo_auth_token";

export function getStoredToken(): string {
  return localStorage.getItem(TOKEN_STORAGE_KEY) || "";
}

export function setStoredToken(token: string): void {
  localStorage.setItem(TOKEN_STORAGE_KEY, token.trim());
  // 通知订阅方（如实时通知流）令牌已变化，需要用新令牌重新订阅。
  window.dispatchEvent(new CustomEvent(TOKEN_CHANGED_EVENT));
}

/** 令牌在本地被改写后派发的自定义事件名，供 SSE 订阅等模块监听。 */
export const TOKEN_CHANGED_EVENT = "maigo-token-changed";

export async function apiRequest<T>(path: string, init: RequestInit = {}): Promise<T> {
  const headers = new Headers(init.headers || {});
  if (!headers.has("Content-Type") && init.body) {
    headers.set("Content-Type", "application/json");
  }
  const token = getStoredToken();
  if (token) {
    headers.set("Authorization", `Bearer ${token}`);
  }
  const res = await fetch(path, { ...init, headers });
  if (!res.ok) {
    let detail = `请求失败 (${res.status})`;
    try {
      const data = (await res.json()) as { detail?: unknown };
      if (typeof data.detail === "string" && data.detail) {
        detail = data.detail;
      } else if (Array.isArray(data.detail) && data.detail.length > 0) {
        // 请求体校验不通过（422）时后端的 detail 是数组，每项带字段位置和说明；
        // 逐项拼成一句话，否则界面上只会显示“[object Object]”。
        detail = data.detail
          .map((item) => {
            const issue = item as { loc?: unknown; msg?: unknown };
            const path = Array.isArray(issue.loc) ? issue.loc.filter((part) => part !== "body") : [];
            const field = path.map(String).join(".");
            const message = String(issue.msg ?? "");
            return field ? `${field}：${message}` : message;
          })
          .filter(Boolean)
          .join("；");
      }
    } catch {
      // 忽略非 JSON 错误体
    }
    throw new Error(detail);
  }
  return (await res.json()) as T;
}

export function formatMs(ts?: number | null): string {
  if (!ts) return "—";
  const d = new Date(ts);
  return d.toLocaleString("zh-CN", {
    hour12: false,
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
  });
}
