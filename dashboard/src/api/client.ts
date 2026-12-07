/** MaiGO 看板前端 HTTP API 轻量客户端。 */

const TOKEN_STORAGE_KEY = "maigo_auth_token";

export function getStoredToken(): string {
  return localStorage.getItem(TOKEN_STORAGE_KEY) || "";
}

export function setStoredToken(token: string): void {
  const trimmed = token.trim();
  if (trimmed) {
    localStorage.setItem(TOKEN_STORAGE_KEY, trimmed);
  } else {
    localStorage.removeItem(TOKEN_STORAGE_KEY);
  }
  // 通知订阅方（如实时通知流、调试面板）令牌已变化，需要用新令牌重新订阅。
  window.dispatchEvent(new CustomEvent(TOKEN_CHANGED_EVENT));
}

export function clearStoredToken(): void {
  localStorage.removeItem(TOKEN_STORAGE_KEY);
  window.dispatchEvent(new CustomEvent(TOKEN_CHANGED_EVENT));
}

/** 令牌在本地被改写后派发的自定义事件名，供 SSE 订阅等模块监听。 */
export const TOKEN_CHANGED_EVENT = "maigo-token-changed";

/** 任一请求收到 401 未鉴权响应时派发的全局事件名，供顶层弹出令牌登录框。 */
export const AUTH_REQUIRED_EVENT = "maigo-auth-required";

/** 通知全局壳层当前缺少或提交了无效的 Bearer 令牌。 */
export function notifyAuthRequired(detail = "无效或缺失的 Bearer 访问令牌"): void {
  window.dispatchEvent(new CustomEvent<string>(AUTH_REQUIRED_EVENT, { detail }));
}

/** 从非 2xx 响应体中提取可读的中文错误说明。 */
async function extractErrorDetail(res: Response): Promise<string> {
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
  return detail;
}

/** 校验候选令牌能否访问受保护看板接口；不触发全局 401 弹窗，供启动探测与登录闸门使用。 */
export async function verifyAuthToken(
  candidateToken: string,
): Promise<{ ok: true } | { ok: false; status: number; detail: string }> {
  const headers = new Headers();
  const trimmed = candidateToken.trim();
  if (trimmed) {
    headers.set("Authorization", `Bearer ${trimmed}`);
  }
  try {
    // 禁用浏览器缓存，避免令牌变更后读到旧的 200/401 响应。
    const res = await fetch("/api/v1/dashboard/status", { headers, cache: "no-store" });
    if (res.ok) return { ok: true };
    return { ok: false, status: res.status, detail: await extractErrorDetail(res) };
  } catch (error) {
    console.error("[api] 校验访问令牌时网络异常", error);
    return { ok: false, status: 0, detail: "网络异常：无法连接到 MaiGO 服务端" };
  }
}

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
    const detail = await extractErrorDetail(res);
    // 收到 401 时广播鉴权需求事件，由顶层外壳弹出登录窗口引导输入访问令牌。
    if (res.status === 401) {
      notifyAuthRequired(detail);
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
