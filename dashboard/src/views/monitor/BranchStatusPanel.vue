<template>
  <div class="panel">
    <h3 class="panel-title">各端的在线状态</h3>
    <div v-if="loadError" class="error-line">
      <span class="muted">{{ loadError }}</span>
      <button class="btn btn-quiet" type="button" @click="reload">重试</button>
    </div>
    <p v-else-if="!orderedBranches.length" class="muted">还没有任何端上报过心跳。</p>

    <ul v-else class="branch-list">
      <li v-for="branch in orderedBranches" :key="branch.branch_id" class="branch-row">
        <span :class="[dotClass(branch.status), { 'is-live': branch.status === 'live' }]" :title="branchStatusLabel(branch.status)"></span>
        <b>{{ branchName(branch.branch_id) }}</b>
        <span class="tag">{{ branchModeLabel(branch.mode) }}</span>
        <span>{{ branchStatusLabel(branch.status) }}</span>
        <span class="muted">最近心跳 {{ formatMs(branch.last_seen_ms) }}</span>
      </li>
    </ul>

    <template v-if="recentSessions.length">
      <h4 class="sub-title">近期场次</h4>
      <ul class="session-list">
        <li v-for="session in recentSessions" :key="session.checkout_id" class="session-row">
          <b>{{ branchName(session.branch_id) }}</b>
          <span class="tag">{{ sessionKindLabel(session.kind) }}</span>
          <span>{{ session.title || "未命名场次" }}</span>
          <span class="muted">{{ formatMs(session.started_at_ms) }} 起<span v-if="session.ended_at_ms">，{{ formatMs(session.ended_at_ms) }} 结束</span></span>
          <span v-if="isOngoing(session)" class="tag tag-red">进行中</span>
        </li>
      </ul>
    </template>
  </div>
</template>

<script setup lang="ts">
/** 各端的在线状态：每个端一行（名字、常驻还是按场次、在线状态、最近心跳），
 * 下面附最近场次列表。端按后端 known_branches 的顺序排，branches 里多出来的端追加在后；
 * presence_updated 通知到达时重新拉取，不做接口轮询。
 */
import { computed, onMounted, onUnmounted, ref } from "vue";
import { formatMs } from "../../api/client";
import { listBranches } from "../../api/endpoints";
import type { BranchPresence, CheckoutSession } from "../../api/types";
import { branchModeLabel, branchName, branchStatusLabel, sessionKindLabel } from "../../constants/labels";
import { useServerEvents } from "../../composables/useServerEvents";

const { onServerEvent } = useServerEvents();

type BranchRow = BranchPresence & { label: string };

const branches = ref<BranchRow[]>([]);
const knownBranchIds = ref<string[]>([]);
const recentSessions = ref<CheckoutSession[]>([]);
const loadError = ref("");

const orderedBranches = computed<BranchRow[]>(() => {
  // 端的展示顺序：先按 known_branches 的登记顺序，再补 branches 里出现过的其他端。
  const byId = new Map<string, BranchRow>(branches.value.map((b) => [b.branch_id, b]));
  const ordered: BranchRow[] = [];
  for (const id of knownBranchIds.value) {
    const found = byId.get(id);
    if (found) {
      ordered.push(found);
      byId.delete(id);
    }
  }
  ordered.push(...byId.values());
  return ordered;
});

/** 正在运行的场次端心跳写 live，空闲写 idle；只有 live 算“正在进行”用红点。 */
function dotClass(status: string): string {
  if (status === "live") return "dot dot-live";
  if (status === "online") return "dot dot-online";
  return "dot dot-off";
}

function isOngoing(session: CheckoutSession): boolean {
  return session.active && session.ended_at_ms === null;
}

async function reload(): Promise<void> {
  try {
    const res = await listBranches();
    // “手动”不是接入端，只是看板自己写入时用的分支标识，它的心跳没有排障意义，不列。
    branches.value = res.branches.filter((branch) => branch.branch_id !== "operator");
    knownBranchIds.value = res.known_branches.map((entry) => entry.branch_id);
    recentSessions.value = res.recent_sessions;
    loadError.value = "";
  } catch (error) {
    loadError.value = `取不到各端的在线状态：${error instanceof Error ? error.message : String(error)}`;
  }
}

onMounted(() => {
  void reload();
});

const offPresence = onServerEvent("presence_updated", () => {
  void reload();
});
onUnmounted(offPresence);
</script>

<style scoped>
.branch-list,
.session-list {
  list-style: none;
  margin: 0;
  padding: 0;
}

.branch-row {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 6px 12px;
  padding: 7px 0;
  border-top: 1px solid var(--rule);
  font-size: var(--font-size-base);
  transition: background-color var(--dur-1) var(--ease-std);
}

/* 鼠标落在哪一行，哪一行底色变浅。 */
.branch-row:hover,
.session-row:hover {
  background: var(--row-hover);
}

.branch-row:first-child {
  border-top: 0;
}

/* 在线状态的点：正在运行红实心、在线墨实心、离线/空闲空心，符合三色语义 */
.dot {
  display: inline-block;
  width: 8px;
  height: 8px;
  border-radius: 50%;
  align-self: center;
}

.dot-live {
  background: var(--red);
}

.dot-online {
  background: var(--ink);
}

.dot-off {
  background: none;
  border: 1.5px solid var(--ink2);
}

.sub-title {
  margin: 14px 0 0;
  font-size: var(--font-size-sm);
  font-weight: 650;
  color: var(--ink2);
}

.session-row {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 6px 12px;
  padding: 7px 0;
  border-top: 1px solid var(--rule);
  font-size: var(--font-size-base);
  transition: background-color var(--dur-1) var(--ease-std);
}

.session-row:first-child {
  border-top: 0;
}

.error-line {
  display: flex;
  align-items: baseline;
  gap: 8px;
  padding: 6px 0;
}
</style>
