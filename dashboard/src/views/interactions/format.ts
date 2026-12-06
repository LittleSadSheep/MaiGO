/** “往来”页用的时间与耗时显示。
 * 往来是按秒看的高频列表，不复用 api/client.ts 的 formatMs（带年月日），
 * 时间统一显示时:分:秒。 */

/** 毫秒时间戳 → 当地时分的 "HH:MM:SS"。 */
export function formatHHMMSS(ms: number): string {
  const d = new Date(ms);
  const hour = String(d.getHours()).padStart(2, "0");
  const minute = String(d.getMinutes()).padStart(2, "0");
  const second = String(d.getSeconds()).padStart(2, "0");
  return `${hour}:${minute}:${second}`;
}

/** 耗时显示：不足 1 秒写 “N ms”，满 1 秒写 “N.N 秒”，避免一长串毫秒数字不好比较。 */
export function formatDuration(durationMs: number): string {
  if (durationMs < 1000) return `${durationMs} ms`;
  return `${(durationMs / 1000).toFixed(1)} 秒`;
}
