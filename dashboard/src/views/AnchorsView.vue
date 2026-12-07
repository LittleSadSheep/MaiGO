<template>
  <div class="page">
    <div class="page-head">
      <div>
        <h1 v-scramble>言行</h1>
        <p>只收她本人说过的话。别人的发言不会进到这里。约定在任何一个端兑现，所有端一起销账。</p>
      </div>
      <div class="page-head-right">
        <button class="btn" type="button" @click="createVisible = true">手动添加一条</button>
      </div>
    </div>

    <p v-if="loadError" class="load-error">
      没能取到言行记录：{{ loadError }}
      <button class="btn btn-quiet" type="button" @click="load">重试</button>
    </p>

    <div class="filters" v-slide-indicator="{ variant: 'pill', selector: '.filter-active', radius: 4 }">
      <button v-for="f in filterDefs" :key="f.key" type="button" class="tag filter-tag"
        :class="{ 'filter-active': activeFilter === f.key, 'filter-new': f.key === 'new' }"
        @click="activeFilter = f.key">{{ f.label }} {{ f.count }}</button>
    </div>

    <div class="cards">
      <!-- 换筛选时卡片不凭空消失：新进筛选的从上面落进来，筛掉的淡出，其余平滑补位。 -->
      <TransitionGroup name="list" tag="div" class="card-list">
        <article v-for="a in visibleAnchors" :key="a.id" class="anchor-card" :class="{ done: isEnded(a) }">
          <p class="speech quote">「{{ a.verbatim }}」</p>
          <div class="meta">
            <span v-if="isNew(a)" class="tag tag-amber">新记下</span>
            <span class="tag">{{ anchorTypeLabel(a.anchor_type) }}　{{ anchorStatusLabel(a.status) }}</span>
            <span class="muted">概括：{{ a.content }}</span>
            <span class="muted source-line">
              {{ formatDayTime(a.created_at_ms) }} 在{{ branchName(a.branch_id) }}说的
            </span>
            <span class="tag">{{ visibilityLabel(a.visibility) }}</span>
          </div>
          <div class="actions">
            <!-- 待兑现的约定问“兑现了没有”；生效中的观点问“还是不是她的想法”；已结束的只留恢复。 -->
            <template v-if="a.anchor_type === 'promise' && a.status === 'open'">
              <button class="btn" type="button" :disabled="running" @click="setStatus(a, 'closed')">已兑现</button>
              <button class="btn btn-quiet btn-danger" type="button" :disabled="running" @click="askVoid(a)">作废</button>
            </template>
            <template v-else-if="a.anchor_type === 'stance' && a.status === 'active'">
              <button class="btn btn-quiet" type="button" :disabled="running" @click="setStatus(a, 'superseded')">已取代</button>
              <button class="btn btn-quiet btn-danger" type="button" :disabled="running" @click="askVoid(a)">作废</button>
            </template>
            <template v-else-if="isEnded(a)">
              <button class="btn btn-quiet" type="button" :disabled="running" @click="restore(a)">恢复</button>
            </template>
            <MoreActionsMenu :actions="[{ key: 'delete', label: '删除', danger: true }]" @pick="() => askDelete(a)" />
          </div>
        </article>
      </TransitionGroup>
      <p v-if="!visibleAnchors.length && !loadError" class="muted">没有符合当前筛选的记录。</p>
    </div>

    <AnchorFormDialog :visible="createVisible" :branch-options="branchOptions" :busy="running" @submit="submitCreate"
      @close="createVisible = false" />

    <ConfirmDialog :visible="confirmState !== null" :title="confirmTitle" :message="confirmMessage"
      :confirm-label="confirmState?.kind === 'delete' ? '删除' : '作废'" @confirm="runConfirm"
      @cancel="confirmState = null" />
  </div>
</template>

<script setup lang="ts">
/** “言行”页：她的观点与约定。数据取全部后在本页筛选与分组；
 * 更新靠订阅 brief_updated 实时通知，不做轮询也不放刷新按钮。 */
import { computed, onMounted, onUnmounted, ref } from "vue";
import {
  createAnchor,
  deleteAnchor,
  listAnchors,
  listBranches,
  patchAnchor,
} from "../api/endpoints";
import type { PersonaAnchor } from "../api/types";
import { anchorStatusLabel, anchorTypeLabel, branchName, visibilityLabel } from "../constants/labels";
import { useAction } from "../composables/useAction";
import { useServerEvents } from "../composables/useServerEvents";
import ConfirmDialog from "../components/ConfirmDialog.vue";
import AnchorFormDialog from "./anchors/AnchorFormDialog.vue";
import type { AnchorFormPayload, BranchOption } from "./anchors/AnchorFormDialog.vue";
import MoreActionsMenu from "./anchors/MoreActionsMenu.vue";
import { readLastVisitedMs, writeLastVisitedMs } from "./anchors/seenSince";

/** 已结束的状态集合：已兑现、已取代、已过期、已作废。 */
const ENDED_STATUSES = ["closed", "superseded", "stale", "void"];

type FilterKey = "all" | "new" | "promise" | "stance" | "ended";

const anchors = ref<PersonaAnchor[]>([]);
const loadError = ref("");
const activeFilter = ref<FilterKey>("all");
const createVisible = ref(false);
const branchOptions = ref<BranchOption[]>([]);

const { running, run } = useAction();
const { onServerEvent } = useServerEvents();

// “新记下”的分界线在打开页面时取一次并立即写回：本次会话里它保持不变，
// 下次再打开时才把分界线推进到新的时刻。
const seenSinceMs = readLastVisitedMs();

// 端下拉：以后端登记的各端为主，保证“手动”（operator）一定在列表里。
async function loadBranchOptions(): Promise<void> {
  try {
    const res = await listBranches();
    // 名字直接用接口返回的，不去查登记表：登记表由顶栏另外一次请求填写，先后不保证。
    const options: BranchOption[] = res.known_branches.map((b) => ({
      branchId: b.branch_id,
      label: b.label,
    }));
    if (!options.some((opt) => opt.branchId === "operator")) {
      options.push({ branchId: "operator", label: branchName("operator") });
    }
    branchOptions.value = options;
  } catch (error) {
    // 端列表取不到时下拉退回只剩“手动”，不阻塞页面主数据。
    console.error("[言行] 端列表取失败", error);
    branchOptions.value = [{ branchId: "operator", label: branchName("operator") }];
  }
}

async function load(): Promise<void> {
  loadError.value = "";
  try {
    const res = await listAnchors();
    anchors.value = res.items;
    // 取数成功后把分界线推进到当前时刻；失败时保留旧值，下次打开照常判定。
    writeLastVisitedMs(Date.now());
  } catch (error) {
    loadError.value = error instanceof Error ? error.message : String(error);
  }
}

const newIds = computed(() => {
  const ids = new Set<number>();
  for (const a of anchors.value) {
    if (a.created_at_ms > seenSinceMs) ids.add(a.id);
  }
  return ids;
});

function isNew(a: PersonaAnchor): boolean {
  return newIds.value.has(a.id);
}

function isEnded(a: PersonaAnchor): boolean {
  return ENDED_STATUSES.includes(a.status);
}

const counts = computed(() => {
  let promise = 0;
  let stance = 0;
  let ended = 0;
  for (const a of anchors.value) {
    if (a.anchor_type === "promise") promise += 1;
    else stance += 1;
    if (isEnded(a)) ended += 1;
  }
  return { promise, stance, ended };
});

const filterDefs = computed(() => {
  const defs: Array<{ key: FilterKey; label: string; count: number }> = [
    { key: "all", label: "全部", count: anchors.value.length },
    { key: "new", label: "新记下", count: newIds.value.size },
    { key: "promise", label: "约定", count: counts.value.promise },
    { key: "stance", label: "观点", count: counts.value.stance },
    { key: "ended", label: "已结束", count: counts.value.ended },
  ];
  return defs;
});

// 已结束的条目整体变淡并排在后面；各组内按记录时间从新到旧。
const visibleAnchors = computed(() => {
  const filtered = anchors.value.filter((a) => {
    if (activeFilter.value === "all") return true;
    if (activeFilter.value === "new") return isNew(a);
    if (activeFilter.value === "promise") return a.anchor_type === "promise";
    if (activeFilter.value === "stance") return a.anchor_type === "stance";
    return isEnded(a);
  });
  return [...filtered].sort((left, right) => {
    const leftEnded = isEnded(left) ? 1 : 0;
    const rightEnded = isEnded(right) ? 1 : 0;
    if (leftEnded !== rightEnded) return leftEnded - rightEnded;
    return right.created_at_ms - left.created_at_ms;
  });
});

/** “M月D日 HH:MM”格式：卡片来源行不用秒，也避开相对时间词。 */
function formatDayTime(ts: number): string {
  const d = new Date(ts);
  const hh = String(d.getHours()).padStart(2, "0");
  const mm = String(d.getMinutes()).padStart(2, "0");
  return `${d.getMonth() + 1}月${d.getDate()}日 ${hh}:${mm}`;
}

function submitCreate(payload: AnchorFormPayload): void {
  void run(
    () =>
      createAnchor({
        anchor_type: payload.anchorType,
        content: payload.content,
        verbatim: payload.verbatim,
        branch_id: payload.branchId,
        visibility: payload.visibility,
        save_id: payload.saveId,
        note: "",
      }),
    { actionName: "手动添加言行", successMessage: "已添加" },
  ).then((res) => {
    if (!res) return;
    createVisible.value = false;
    void load();
  });
}

// ---- 状态变更与删除 ----

function setStatus(a: PersonaAnchor, status: "closed" | "superseded" | "void" | "open" | "active"): void {
  void run(() => patchAnchor(a.id, { status }), { actionName: "更新言行状态" }).then((res) => {
    if (!res) return;
    void load();
  });
}

/** 恢复：观点回到生效中，约定回到待兑现（与旧页的重新激活逻辑一致）。 */
function restore(a: PersonaAnchor): void {
  setStatus(a, a.anchor_type === "promise" ? "open" : "active");
}

interface ConfirmRequest {
  kind: "void" | "delete";
  anchor: PersonaAnchor;
}

const confirmState = ref<ConfirmRequest | null>(null);

const confirmTitle = computed(() =>
  confirmState.value?.kind === "delete" ? "删除言行记录" : "作废这条言行",
);

const confirmMessage = computed(() => {
  const target = confirmState.value?.anchor;
  if (!target) return "";
  return confirmState.value?.kind === "delete"
    ? `确定删除「${target.content}」吗？此操作不可撤销。`
    : `确定作废「${target.content}」吗？`;
});

function askVoid(a: PersonaAnchor): void {
  confirmState.value = { kind: "void", anchor: a };
}

function askDelete(a: PersonaAnchor): void {
  confirmState.value = { kind: "delete", anchor: a };
}

function runConfirm(): void {
  const request = confirmState.value;
  if (!request) return;
  confirmState.value = null;
  if (request.kind === "void") {
    setStatus(request.anchor, "void");
    return;
  }
  void run(() => deleteAnchor(request.anchor.id), { actionName: "删除言行记录", successMessage: "已删除" }).then(
    (res) => {
      if (!res) return;
      void load();
    },
  );
}

onMounted(() => {
  void load();
  void loadBranchOptions();
});

// 稳定背景变了说明观点与约定可能增删改，重新取一遍。
const offBriefUpdated = onServerEvent("brief_updated", () => {
  void load();
});
onUnmounted(offBriefUpdated);
</script>

<style scoped>
/* 筛选标签排成一行，选中胶囊由阻尼弹簧驱动滑动；“新记下”未选中时保持浅黄提示。 */
.filters {
  position: relative;
  isolation: isolate;
  display: flex;
  flex-wrap: wrap;
  gap: 8px 12px;
  align-items: center;
  margin-bottom: 14px;
}

.filter-tag {
  position: relative;
  z-index: 1;
  cursor: pointer;
  font-size: var(--font-size-sm);
  transition:
    background-color var(--dur-1) var(--ease-std),
    border-color var(--dur-1) var(--ease-std),
    color 200ms var(--ease-std),
    transform var(--dur-1) var(--ease-std);
}

.filter-tag:hover {
  border-color: var(--rule-strong);
  color: var(--ink);
}

.filter-tag:active {
  transform: translateY(1px);
}

.filter-tag.filter-active {
  border-color: transparent;
  background: var(--ink);
  color: var(--on-ink);
  font-weight: 600;
}

.filters.has-ind .filter-tag.filter-active {
  background: transparent;
}

.filter-tag.filter-new {
  background: var(--amber-soft);
  border-color: var(--amber-rule);
  color: var(--amber);
}

.filter-tag.filter-new:hover {
  border-color: var(--amber);
  color: var(--amber);
}

.filter-tag.filter-new.filter-active {
  border-color: transparent;
  background: transparent;
  color: var(--on-ink);
}

.filter-tag.filter-new.filter-active {
  border-color: var(--amber);
}

/* 卡片列表：最宽 880px，原话楷体大字，元信息一行小字。 */
.cards {
  max-width: 880px;
}

/* 离开列表的卡片要脱离文档流（见 .list-leave-active），容器得是定位参考。 */
.card-list {
  position: relative;
}

.anchor-card {
  background: var(--white);
  border: 1px solid var(--rule);
  border-radius: var(--radius-lg);
  padding: 14px 18px 12px;
  margin-bottom: 10px;
  display: grid;
  grid-template-columns: minmax(0, 1fr) auto;
  gap: 2px 16px;
  transition:
    border-color var(--dur-1) var(--ease-std),
    box-shadow var(--dur-2) var(--ease-std),
    opacity var(--dur-2) var(--ease-std);
}

.anchor-card:hover {
  border-color: var(--rule-strong);
  box-shadow: var(--shadow-1);
}

.quote {
  grid-column: 1;
  margin: 0;
  font-size: 19px;
}

.meta {
  grid-column: 1;
  display: flex;
  flex-wrap: wrap;
  gap: 2px 10px;
  align-items: baseline;
  font-size: var(--font-size-sm);
  color: var(--ink2);
  margin-top: 4px;
}

.source-line {
  display: inline-flex;
  align-items: baseline;
  gap: 5px;
}

.actions {
  grid-column: 2;
  grid-row: 1 / span 2;
  align-self: center;
  display: flex;
  gap: 6px;
}

/* 已结束的条目整体变淡，排在列表后面。 */
.anchor-card.done {
  opacity: 0.7;
}

.anchor-card.done .quote {
  color: var(--ink2);
}
</style>
