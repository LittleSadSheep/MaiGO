/** 接入端中文名的登记表：名字来自后端（`/dashboard/branches` 的 `known_branches` 与
 * `branches[].label`），前端不再复制后端的映射表，避免两边漂移。
 * 名字是启动后才从后端取到的，所以登记表带一个响应式的版本号：
 * 在计算属性或模板里取名字的地方，会在登记更新后自动重新取。
 */

import { shallowRef } from "vue";

/** 分支标识 → 中文名。后端登记的条目写入这里。 */
const branchLabelMap = new Map<string, string>();

/** 登记表的版本号，每次登记加一。`lookupBranchLabel` 读它，让用到名字的计算属性跟着更新。 */
const labelVersion = shallowRef(0);

/**
 * 登记一批分支的中文名（整体覆盖）。
 * 名字与标识相同的条目表示后端给不出中文名（原样返回了标识），不登记，留给前端兜底表。
 * 登记后版本号加一，依赖名字的计算属性与模板会重新渲染。
 */
export function registerBranchLabels(entries: Array<{ branch_id: string; label: string }>): void {
  branchLabelMap.clear();
  for (const entry of entries) {
    const id = entry.branch_id.trim().toLowerCase();
    const label = entry.label.trim();
    if (id && label && label.toLowerCase() !== id) branchLabelMap.set(id, label);
  }
  labelVersion.value += 1;
}

/** 前端兜底表：只放后端给不出中文名的分支。`operator` 是手动录入时用的分支标识。 */
const FALLBACK_LABELS: Record<string, string> = {
  operator: "手动",
};

/**
 * 按分支标识取中文名：先查后端登记表，再查前端兜底表，都没有时原样返回标识。
 * 读取版本号只为建立依赖：名字登记后，调用它的计算属性会重新求值。
 */
export function lookupBranchLabel(branchId: string): string {
  void labelVersion.value;
  const clean = branchId.trim().toLowerCase();
  const registered = branchLabelMap.get(clean);
  if (registered) return registered;
  const fallback = FALLBACK_LABELS[clean];
  if (fallback) return fallback;
  return branchId;
}
