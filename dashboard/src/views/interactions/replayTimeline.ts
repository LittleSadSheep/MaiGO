/** 动画回放的时间换算与画布节点排布：只放不依赖组件状态的纯函数，便于逐条核对边界。 */
import type { InteractionEntry } from "../../api/types";
import { interactionSourceMark, interactionSourceName } from "../../constants/labels";

/** 中心节点的标识：整理引擎自己的动作（kind 为 synthesis）归到 MaiGO 自己，画在画布正中。 */
export const CENTER_KEY = "maigo";

/** 画布尺寸与椭圆环的几何参数（SVG viewBox 坐标）。 */
export const STAGE = {
  width: 760,
  height: 420,
  centerX: 380,
  centerY: 215,
  radiusX: 300,
  radiusY: 160,
} as const;

/** 画布上的一个"谁"：中间的 MaiGO，或周围某个端。 */
export interface ReplayNode {
  /** 稳定标识：端的 branch_id、中心固定为 CENTER_KEY、没带端标识的统一为 "unknown"。 */
  key: string;
  name: string;
  mark: string;
  isCenter: boolean;
}

/** 被拒或失败的往来：飞行圆点要画成红色。 */
export function isBad(entry: InteractionEntry): boolean {
  return entry.status === "rejected" || entry.status === "failed";
}

/** 这次往来归到画布上哪个节点。空 branch_id 时按种类分：整理动作归中心，其余归"未标明是哪个端"。 */
export function nodeKeyOf(entry: InteractionEntry): string {
  if (entry.branch_id) return entry.branch_id;
  return entry.kind === "synthesis" ? CENTER_KEY : "unknown";
}

/** 按时间先后排序（同一毫秒按记录编号），回放指针依赖这个顺序。 */
export function sortEntries(entries: InteractionEntry[]): InteractionEntry[] {
  return [...entries].sort((a, b) => a.occurred_ms - b.occurred_ms || a.id - b.id);
}

/** 从排好序的往来里收集画布节点：中心必有，环上节点按首次出现的先后排，避免每帧跳动。 */
export function collectNodes(sorted: InteractionEntry[]): ReplayNode[] {
  const nodes: ReplayNode[] = [{ key: CENTER_KEY, name: "MaiGO", mark: "麦", isCenter: true }];
  const seen = new Set<string>([CENTER_KEY]);
  for (const entry of sorted) {
    const key = nodeKeyOf(entry);
    if (seen.has(key)) continue;
    seen.add(key);
    nodes.push({
      key,
      name: interactionSourceName(entry),
      mark: interactionSourceMark(entry),
      isCenter: false,
    });
  }
  return nodes;
}

/** 回放窗口的时长（毫秒）；起点不晚于终点时为 0。 */
export function durationMsOf(sinceMs: number, untilMs: number): number {
  return Math.max(0, untilMs - sinceMs);
}

/** 把任意毫秒时间戳钳制回放窗口之内。 */
export function clampMs(ms: number, sinceMs: number, untilMs: number): number {
  return Math.min(Math.max(ms, sinceMs), Math.max(sinceMs, untilMs));
}

/** 回放头位置对应的往来下标：最后一个 occurred_ms 不晚于该时刻的记录；一个都没有时为 -1。 */
export function indexAtTime(sorted: InteractionEntry[], ms: number): number {
  let lo = 0;
  let hi = sorted.length - 1;
  let ans = -1;
  while (lo <= hi) {
    const mid = (lo + hi) >> 1;
    if (sorted[mid].occurred_ms <= ms) {
      ans = mid;
      lo = mid + 1;
    } else {
      hi = mid - 1;
    }
  }
  return ans;
}

/** 环上第 index 个节点的坐标：从正上方开始沿椭圆均匀分布。 */
export function ringPosition(index: number, total: number): { x: number; y: number } {
  const step = total > 0 ? 360 / total : 0;
  const angle = ((-90 + index * step) * Math.PI) / 180;
  return {
    x: STAGE.centerX + STAGE.radiusX * Math.cos(angle),
    y: STAGE.centerY + STAGE.radiusY * Math.sin(angle),
  };
}

/** 毫秒时间戳转一天内的钟面文字（HH:MM:SS，本地时区）。 */
export function formatClock(ms: number): string {
  const d = new Date(ms);
  const pad = (n: number): string => String(n).padStart(2, "0");
  return `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
}
