/** 往来列表的折叠规则与折叠行的合计文字。
 * 折叠的目的：心跳、后台拉取上下文这类高频往来折成一行，让被拒、失败和一次性的动作在列表里显出来。
 */
import type { InteractionEntry } from "../../api/types";
import { visibilityLabel } from "../../constants/labels";
import { formatHHMMSS } from "./format";

/** 列表里一行显示的内容：要么是折起来的一组同类往来，要么是单独的一条。 */
export interface InteractionRow {
  /** 展开状态用的稳定标识：取组里最新一条的 id（列表新的在前，组首条 id 最大）。
   * 加载更早的一页时补进来的条目若并进已有组，组首条不变，标识也就不变，展开状态不会丢。 */
  key: number;
  /** 组里的往来，新的在前。 */
  entries: InteractionEntry[];
}

/** 哪些往来可以折成一组：心跳总是可以；拉取上下文只要不是带在场人物的形态就可以；
 * 拉取信令（收发信令且形态为 list）可以。其余种类各占一行。 */
export function isCollapsible(entry: InteractionEntry): boolean {
  if (entry.status !== "ok") return false;
  return (
    entry.kind === "heartbeat" ||
    (entry.kind === "pull" && entry.shape !== "actors") ||
    (entry.kind === "signal" && entry.shape === "list")
  );
}

/** 把往来列表（新的在前）折成一行行的组。
 * 规则：同一个端、同一种类、同一种形态的连续往来折成一组；同端同种类换了形态就断开；
 * 不可折叠的往来各占一行，并隔开前后的组（被打断的组不再接受后面的同类往来，
 * 否则一次被拒或一次别的动作会“藏”在两段看起来连续的往来中间，时间顺序看不出来）。 */
export function foldEntries(entries: InteractionEntry[]): InteractionRow[] {
  const rows: InteractionRow[] = [];
  // 正在积累中的折叠组，键是“端|种类|形态”；组对象同时挂在这张表和 rows 里。
  const openGroups = new Map<string, InteractionRow>();
  for (const entry of entries) {
    if (!isCollapsible(entry)) {
      openGroups.clear();
      rows.push({ key: entry.id, entries: [entry] });
      continue;
    }
    const prefix = `${entry.branch_id}|${entry.kind}|`;
    const key = prefix + entry.shape;
    // 同端同种类换了形态就断开：把同前缀的其他积累组关掉。
    for (const existingKey of openGroups.keys()) {
      if (existingKey !== key && existingKey.startsWith(prefix)) openGroups.delete(existingKey);
    }
    const group = openGroups.get(key);
    if (group) group.entries.push(entry);
    else {
      const created: InteractionRow = { key: entry.id, entries: [entry] };
      openGroups.set(key, created);
      rows.push(created);
    }
  }
  return rows;
}

/** 拉取上下文折叠行里“稳定背景”情况的文字，按形态给；带在场人物的形态不可折叠，不在这里出现。 */
const PULL_BRIEF_TEXT: Record<string, string> = {
  plain: "稳定背景没变",
  updated: "稳定背景已更新",
  first: "带回稳定背景",
};

/** 折叠行的合计文字：“{最早} 到 {最晚} · 共 N 次”；拉取上下文再写出各场合各几次和稳定背景的情况。 */
export function groupSummaryText(entries: InteractionEntry[]): string {
  const newest = entries[0];
  const oldest = entries[entries.length - 1];
  if (!newest || !oldest) return "";
  const parts = [
    `${formatHHMMSS(oldest.occurred_ms)} 到 ${formatHHMMSS(newest.occurred_ms)}`,
    `共 ${entries.length} 次`,
  ];
  if (newest.kind === "pull") {
    // 组按端、种类、形态折成，场合（scope）仍可能混着（比如群聊私聊轮流拉），按场合数一数。
    const byScope = new Map<string, number>();
    for (const entry of entries) {
      if (!entry.scope) continue;
      byScope.set(entry.scope, (byScope.get(entry.scope) ?? 0) + 1);
    }
    // 按固定顺序写：公开、群聊、私聊；表里没有的场合排在后面。数据里谁先出现不影响顺序。
    const scopes = [...byScope.keys()].sort((a, b) => scopeRank(a) - scopeRank(b) || (a < b ? -1 : 1));
    for (const scope of scopes) parts.push(`${visibilityLabel(scope)} ${byScope.get(scope)} 次`);
    const briefText = PULL_BRIEF_TEXT[newest.shape];
    if (briefText) parts.push(briefText);
  }
  return parts.join(" · ");
}

/** 场合在合计文字里的出场顺序。 */
const SCOPE_ORDER: string[] = ["public", "group", "private"];

/** 场合的出场序号：表里的按表的顺序，不在表里的排最后。 */
function scopeRank(scope: string): number {
  const index = SCOPE_ORDER.indexOf(scope);
  return index === -1 ? SCOPE_ORDER.length : index;
}
