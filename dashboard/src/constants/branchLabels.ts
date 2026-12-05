/** 接入端中文名的登记表：名字来自后端（`/dashboard/branches` 的 `known_branches` 与
 * `branches[].label`），前端不再复制后端的映射表，避免两边漂移。
 * 本模块不依赖 Vue；组件用 `subscribeBranchLabels` 在登记变化时刷新显示。
 */

type BranchLabelListener = () => void;

/** 分支标识 → 中文名。后端登记的条目写入这里。 */
const branchLabelMap = new Map<string, string>();

const listeners = new Set<BranchLabelListener>();

/**
 * 登记一批分支的中文名（整体覆盖）。
 * 登记后通知所有订阅方（例如来源小方标的悬停文字）刷新。
 */
export function registerBranchLabels(entries: Array<{ branch_id: string; label: string }>): void {
  branchLabelMap.clear();
  for (const entry of entries) {
    const id = entry.branch_id.trim().toLowerCase();
    const label = entry.label.trim();
    if (id && label) branchLabelMap.set(id, label);
  }
  for (const listener of listeners) listener();
}

/** 订阅登记表变化，返回取消订阅函数。 */
export function subscribeBranchLabels(listener: BranchLabelListener): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

/** 当前是否已有登记（未登记时界面需要先拉一次分支列表）。 */
export function hasBranchLabels(): boolean {
  return branchLabelMap.size > 0;
}

/** 前端兜底表：只放后端给不出中文名的分支。`operator` 是手动录入时用的分支标识。 */
const FALLBACK_LABELS: Record<string, string> = {
  operator: "手动",
};

/** 按分支标识取中文名：先查后端登记表，再查前端兜底表，都没有时原样返回标识。 */
export function lookupBranchLabel(branchId: string): string {
  const clean = branchId.trim().toLowerCase();
  const registered = branchLabelMap.get(clean);
  if (registered) return registered;
  const fallback = FALLBACK_LABELS[clean];
  if (fallback) return fallback;
  return branchId;
}
