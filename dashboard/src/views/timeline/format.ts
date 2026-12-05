/** “今天”页用的时间显示工具。
 * 不复用 api/client.ts 的 formatMs——它带年月日和秒，在时间轴、图例和记录列表里太长；
 * 这里只提供时:分、作息日短叫法与作息日加减一天。 */

/** 毫秒时间戳 → 当地时分的 "HH:MM"。 */
export function formatHHMM(ms: number): string {
  const d = new Date(ms);
  const hour = String(d.getHours()).padStart(2, "0");
  const minute = String(d.getMinutes()).padStart(2, "0");
  return `${hour}:${minute}`;
}

/** 作息日 key（YYYY-MM-DD）→ "M月D日"；不是这个格式时原样返回。 */
export function formatDayLabel(dayKey: string): string {
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(dayKey);
  if (!match) return dayKey;
  const month = Number(match[2] ?? "0");
  const day = Number(match[3] ?? "0");
  return `${month}月${day}日`;
}

/** 作息日 key 按日期加减整天（用 UTC 日期做加减，避免时区偏移把日子拨错）。
 * 输入不是 YYYY-MM-DD 时原样返回，调用方无需重复校验。 */
export function shiftDayKey(dayKey: string, deltaDays: number): string {
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(dayKey);
  if (!match) return dayKey;
  const year = Number(match[1] ?? "0");
  const month = Number(match[2] ?? "1");
  const day = Number(match[3] ?? "0");
  const next = new Date(Date.UTC(year, month - 1, day + deltaDays));
  const nextMonth = String(next.getUTCMonth() + 1).padStart(2, "0");
  const nextDay = String(next.getUTCDate()).padStart(2, "0");
  return `${next.getUTCFullYear()}-${nextMonth}-${nextDay}`;
}

/** 作息日 key（YYYY-MM-DD）→ "星期六" 这类星期叫法；不是这个格式时返回空串。
 * 用 UTC 日期取星期，和 shiftDayKey 的加减口径一致，不会被时区偏移拨到相邻一天。 */
const WEEKDAY_NAMES = ["星期日", "星期一", "星期二", "星期三", "星期四", "星期五", "星期六"];

export function formatWeekday(dayKey: string): string {
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(dayKey);
  if (!match) return "";
  const year = Number(match[1] ?? "0");
  const month = Number(match[2] ?? "1");
  const day = Number(match[3] ?? "0");
  const d = new Date(Date.UTC(year, month - 1, day));
  return WEEKDAY_NAMES[d.getUTCDay()] ?? "";
}

/** 毫秒时间戳 → "M月D日 HH:MM"（写“上一场是 … 到 …”这种带日期的短写法）。 */
export function formatMonthDayHHMM(ms: number): string {
  const d = new Date(ms);
  return `${d.getMonth() + 1}月${d.getDate()}日 ${formatHHMM(ms)}`;
}
