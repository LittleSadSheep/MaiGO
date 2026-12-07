/** 时间图上的“规划”行：把日程安排的单日实例换算成作息日窗口里的分钟区间，
 * 以及拖拽划时段时用到的分钟 ↔ “HH:MM” 换算。
 *
 * 作息日窗口从 day_rollover_hour（默认 04:00）起算 24 小时，所以：
 * - 窗口内第 m 分钟对应的钟面时间是 (04:00 + m) 对 24 小时取余；
 * - 00:00–03:59 的时刻属于这个作息日的末尾（深夜），换算成分钟时要加一整天。
 * 这与后端把 late_night 排在一天最后、时段划分 04/12/18/23 的口径一致。
 */
import type { ScheduleOccurrence } from "../../api/types";

/** 一天的分钟数。 */
export const DAY_MINUTES = 1440;
/** 拖拽划时段的默认吸附粒度（分钟）；按住 Shift 时改用精细粒度。 */
export const SNAP_MINUTES = 15;
export const FINE_SNAP_MINUTES = 5;
/** 只点了一下没拖开时，默认给出的时长（分钟）。 */
export const CLICK_DEFAULT_MINUTES = 60;
/** 只写了开始时刻、没写结束时刻的规划，在图上先画这么长，并做成渐隐的尾巴。 */
export const OPEN_END_MINUTES = 60;

/** 作息时段在窗口里的分钟区间（上午 04–12、下午 12–18、晚上 18–23、深夜 23–04）。 */
const SLOT_MINUTE_RANGES: Record<string, [number, number]> = {
  morning: [0, 480],
  afternoon: [480, 840],
  evening: [840, 1140],
  late_night: [1140, 1440],
};

/** 规划行上的一块。 */
export interface PlanBlock {
  /** 同一天里唯一：母规则 id + 原定日期。 */
  key: string;
  occurrence: ScheduleOccurrence;
  /** 窗口内的起止分钟（0–1440）。 */
  startMin: number;
  endMin: number;
  /** 时间粒度：exact 可以拖动改时间；slot / all_day 只能点开编辑。 */
  kind: "exact" | "slot" | "all_day";
  /** 只有开始时刻、没写结束时刻。 */
  openEnded: boolean;
}

/** "HH:MM" → 窗口内的分钟；格式不对时返回 null。rolloverHour 是作息日起点的钟点。 */
export function clockToWindowMinute(clock: string, rolloverHour: number): number | null {
  const match = /^(\d{1,2}):(\d{2})$/.exec(clock.trim());
  if (!match) return null;
  const hour = Number(match[1]);
  const minute = Number(match[2]);
  if (hour > 23 || minute > 59) return null;
  // 早于作息日起点的钟点（例如 01:30）属于这一天的末尾，往后加一整天。
  let value = hour * 60 + minute - rolloverHour * 60;
  if (value < 0) value += DAY_MINUTES;
  return value;
}

/** 窗口内的分钟 → "HH:MM"；1440 正好是下一个作息日的起点，写成起点钟点（如 "04:00"）。 */
export function windowMinuteToClock(minuteInWindow: number, rolloverHour: number): string {
  const total = (((rolloverHour * 60 + Math.round(minuteInWindow)) % DAY_MINUTES) + DAY_MINUTES) % DAY_MINUTES;
  const hour = Math.floor(total / 60);
  const minute = total % 60;
  return `${String(hour).padStart(2, "0")}:${String(minute).padStart(2, "0")}`;
}

/** 时长（分钟）→ “2 小时 15 分”这类说法。 */
export function formatDuration(minutes: number): string {
  const safe = Math.max(0, Math.round(minutes));
  const hours = Math.floor(safe / 60);
  const rest = safe % 60;
  if (hours === 0) return `${rest} 分钟`;
  if (rest === 0) return `${hours} 小时`;
  return `${hours} 小时 ${rest} 分`;
}

/** 按吸附粒度取整，并夹进 [0, 1440]。 */
export function snapMinute(minute: number, step: number): number {
  const snapped = Math.round(minute / step) * step;
  return Math.min(DAY_MINUTES, Math.max(0, snapped));
}

/** 把一天的日程实例换算成规划行上的块；已取消的不画（列表里仍能看到）。 */
export function buildPlanBlocks(occurrences: ScheduleOccurrence[], rolloverHour: number): PlanBlock[] {
  const blocks: PlanBlock[] = [];
  for (const occ of occurrences) {
    if (occ.status === "cancelled") continue;
    const key = `${occ.item_id}-${occ.original_date}`;
    if (occ.time_mode === "all_day") {
      blocks.push({ key, occurrence: occ, startMin: 0, endMin: DAY_MINUTES, kind: "all_day", openEnded: false });
      continue;
    }
    if (occ.time_mode === "slot") {
      const range = SLOT_MINUTE_RANGES[occ.slot_key] ?? SLOT_MINUTE_RANGES.evening ?? [840, 1140];
      blocks.push({ key, occurrence: occ, startMin: range[0], endMin: range[1], kind: "slot", openEnded: false });
      continue;
    }
    const start = clockToWindowMinute(occ.start_time, rolloverHour);
    if (start === null) continue;
    const parsedEnd = occ.end_time ? clockToWindowMinute(occ.end_time, rolloverHour) : null;
    let end = parsedEnd;
    // 结束时刻早于开始（跨过了作息日起点）或等于开始时，按“到窗口末尾为止”处理。
    if (end !== null && end <= start) end = DAY_MINUTES;
    blocks.push({
      key,
      occurrence: occ,
      startMin: start,
      endMin: end ?? Math.min(DAY_MINUTES, start + OPEN_END_MINUTES),
      kind: "exact",
      openEnded: end === null,
    });
  }
  // 全天的垫在最底下，其余按开始时间排：后画的压在先画的上面，短块不会被长块盖住。
  return blocks.sort((a, b) => {
    if (a.kind === "all_day" && b.kind !== "all_day") return -1;
    if (b.kind === "all_day" && a.kind !== "all_day") return 1;
    return a.startMin - b.startMin || b.endMin - b.startMin - (a.endMin - a.startMin);
  });
}
