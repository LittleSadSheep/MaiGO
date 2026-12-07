<template>
  <div class="page">
    <div class="page-head">
      <div>
        <h1 v-scramble>话题与主线</h1>
        <p>左栏承接外界资讯、群友近况与跨端谈资（带事件日期的会同步显示在日程页「外界节点」），右栏记录跨多日推进的主线；底部可查看和调控麦麦逐渐形成的兴趣偏好。</p>
      </div>
    </div>

    <div class="cols">
      <!-- 左栏：见闻与待聊话题 -->
      <section class="panel">
        <div class="sec-head">
          <h3 class="panel-title">见闻与待聊话题 <span class="muted">{{ topicCountText }}</span></h3>
          <button class="btn" type="button" @click="topicDialogVisible = true">添加见闻</button>
        </div>

        <div class="filter-bar">
          <button
            v-for="tab in TOPIC_FILTER_TABS"
            :key="tab.key"
            type="button"
            class="filter-pill"
            :class="{ on: topicFilter === tab.key }"
            @click="topicFilter = tab.key"
          >
            {{ tab.label }}
          </button>
        </div>

        <p v-if="topicsError" class="load-error">
          没能取到待聊话题：{{ topicsError }}
          <button class="btn btn-quiet" type="button" @click="loadTopics">重试</button>
        </p>

        <TransitionGroup name="list" tag="div" class="entries">
          <div v-for="t in filteredTopics" :key="t.id" class="entry" :class="{ dim: t.status !== 'active' }">
            <p class="entry-title">
              {{ t.title }}
              <span class="tag" :class="{ 'tag-amber': t.scope_type === 'world' }">
                {{ sightingScopeLabel(t.scope_type) }}
              </span>
              <span v-if="t.epistemic !== 'confirmed'" class="tag" :class="{ 'tag-red': t.epistemic === 'rumor', 'tag-amber': t.epistemic === 'tentative' }">
                {{ sightingEpistemicLabel(t.epistemic) }}
              </span>
              <span v-if="t.event_date" class="tag tag-teal">
                事件日 {{ t.event_date }}{{ t.event_time_label ? ` ${t.event_time_label}` : "" }}
              </span>
              <span v-if="!t.cross_branch_allowed" class="tag">不跨端</span>
              <span v-if="expiryHint(t)" class="tag tag-amber">{{ expiryHint(t) }}</span>
            </p>
            <div class="entry-meta">
              <span v-if="t.summary && t.summary !== t.title" class="muted entry-summary">{{ t.summary }}</span>
              <span class="muted trail-line">
                来自{{ t.source_platform ? platformLabel(t.source_platform) : branchName(t.source_branch) }}
                <template v-if="t.source_author"> · {{ t.source_author }}</template>
              </span>
              <span v-if="t.reaction" class="muted">{{ t.reaction }}</span>
              <span v-if="t.tags && t.tags.length" class="muted">#{{ t.tags.join(" #") }}</span>
              <span class="muted trail-line">聊过的端
                <span class="trail">
                  <span v-for="b in trailBranches(t)" :key="b" class="trail-name" :class="{ off: !t.consumed_branches.includes(b) }">{{ branchName(b) }}</span>
                </span>
              </span>
            </div>
            <div class="entry-actions">
              <button v-if="t.status === 'active'" class="btn btn-quiet" type="button" :disabled="running"
                @click="setTopicStatus(t, 'archived')">归档</button>
              <button v-else class="btn btn-quiet" type="button" :disabled="running"
                @click="setTopicStatus(t, 'active')">恢复</button>
              <MoreActionsMenu :actions="[{ key: 'delete', label: '删除', danger: true }]"
                @pick="() => askDeleteTopic(t)" />
            </div>
          </div>
        </TransitionGroup>
        <p v-if="!filteredTopics.length && !topicsError" class="muted">当前筛选下暂无见闻与话题。</p>

        <!-- “聊过的端”的颜色说明，放在左栏底部。 -->
        <p class="muted legend">“聊过的端”一栏：颜色深的是那个端聊过，浅色是没聊过；标注“不跨端”的群友近况或传闻只限原端/原群。</p>
      </section>

      <!-- 右栏：持续主线 -->
      <section class="panel">
        <div class="sec-head">
          <h3 class="panel-title">持续主线 <span class="muted">{{ arcCountText }}</span></h3>
          <button class="btn" type="button" @click="openCreateArc">添加主线</button>
        </div>

        <p v-if="arcsError" class="load-error">
          没能取到持续主线：{{ arcsError }}
          <button class="btn btn-quiet" type="button" @click="loadArcs">重试</button>
        </p>

        <TransitionGroup name="list" tag="div" class="entries">
          <div v-for="arc in sortedArcs" :key="arc.id" class="entry" :class="{ dim: isArcSettled(arc) }">
            <p class="entry-title">{{ arc.title }}
              <span v-if="arc.mood_hint" class="tag">{{ arc.mood_hint }}</span>
            </p>
            <div class="entry-meta">
              <span class="muted">{{ arc.summary }}</span>
              <span v-if="arc.save_id" class="muted">存档 {{ arc.save_id }}</span>
            </div>
            <div class="entry-actions">
              <template v-if="arc.status === 'active'">
                <button class="btn btn-quiet" type="button" :disabled="running" @click="openUpdateArc(arc)">更新进展</button>
                <button class="btn btn-quiet" type="button" :disabled="running" @click="setArcStatus(arc, 'paused')">暂停</button>
              </template>
              <template v-else-if="arc.status === 'paused'">
                <button class="btn btn-quiet" type="button" :disabled="running" @click="setArcStatus(arc, 'active')">恢复</button>
                <button class="btn btn-quiet" type="button" :disabled="running" @click="setArcStatus(arc, 'completed')">完结</button>
              </template>
              <template v-else>
                <button class="btn btn-quiet" type="button" :disabled="running" @click="setArcStatus(arc, 'active')">恢复</button>
              </template>
              <MoreActionsMenu :actions="[{ key: 'delete', label: '删除', danger: true }]"
                @pick="() => askDeleteArc(arc)" />
            </div>
          </div>
        </TransitionGroup>
        <p v-if="!sortedArcs.length && !arcsError" class="muted">暂无持续主线。</p>
      </section>
    </div>

    <InterestsPanel />

    <TopicFormDialog :visible="topicDialogVisible" :branch-options="branchOptions" :busy="running"
      @submit="submitCreateTopic" @close="topicDialogVisible = false" />

    <ArcFormDialog :visible="arcDialogVisible" :arc="arcEditing" :busy="running" @submit="submitArcForm"
      @close="arcDialogVisible = false" />

    <ConfirmDialog :visible="confirmDelete !== null" :title="confirmDeleteTitle"
      :message="confirmDelete ? `确定删除「${confirmDelete.title}」吗？此操作不可撤销。` : ''" confirm-label="删除"
      @confirm="runConfirmDelete" @cancel="confirmDelete = null" />
  </div>
</template>

<script setup lang="ts">
/** “话题与主线”页：左栏待聊话题（带各端消费轨迹），右栏持续主线。
 * 两栏各自取全部数据后在本页分组；更新靠订阅 brief_updated 实时通知。 */
import { computed, onMounted, onUnmounted, ref } from "vue";
import {
  createArc,
  createTopic,
  deleteArc,
  deleteTopic,
  listArcs,
  listBranches,
  listTopics,
  patchArc,
  patchTopic,
} from "../api/endpoints";
import type { LifeArc, TopicSeed } from "../api/types";
import {
  arcStatusLabel,
  branchName,
  platformLabel,
  sightingEpistemicLabel,
  sightingScopeLabel,
  topicStatusLabel,
} from "../constants/labels";
import { useAction } from "../composables/useAction";
import { useServerEvents } from "../composables/useServerEvents";
import ConfirmDialog from "../components/ConfirmDialog.vue";
import MoreActionsMenu from "./anchors/MoreActionsMenu.vue";
import ArcFormDialog from "./topics/ArcFormDialog.vue";
import type { ArcFormPayload } from "./topics/ArcFormDialog.vue";
import InterestsPanel from "./topics/InterestsPanel.vue";
import TopicFormDialog from "./topics/TopicFormDialog.vue";
import type { TopicFormPayload } from "./topics/TopicFormDialog.vue";

const TOPIC_FILTER_TABS = [
  { key: "all", label: "全部" },
  { key: "world", label: "外界资讯" },
  { key: "peer", label: "群友近况" },
  { key: "dated", label: "有事件日" },
  { key: "rumor", label: "传闻" },
] as const;

type TopicFilterKey = (typeof TOPIC_FILTER_TABS)[number]["key"];

/** 24 小时过期提醒的窗口。 */
const EXPIRY_SOON_MS = 24 * 60 * 60 * 1000;

const topics = ref<TopicSeed[]>([]);
const arcs = ref<LifeArc[]>([]);
const topicsError = ref("");
const arcsError = ref("");
const branchOptions = ref<Array<{ branchId: string; label: string }>>([]);
/** 后端登记的各端（known_branches），仅供消费轨迹画方标用，不含“手动”。 */
const knownBranchIds = ref<string[]>([]);

const topicDialogVisible = ref(false);
const topicFilter = ref<TopicFilterKey>("all");
const arcDialogVisible = ref(false);
/** 正在就地更新的主线；null 表示添加模式。 */
const arcEditing = ref<LifeArc | null>(null);

const { running, run } = useAction();
const { onServerEvent } = useServerEvents();

async function loadTopics(): Promise<void> {
  topicsError.value = "";
  try {
    const res = await listTopics();
    topics.value = res.items;
  } catch (error) {
    topicsError.value = error instanceof Error ? error.message : String(error);
  }
}

async function loadArcs(): Promise<void> {
  arcsError.value = "";
  try {
    const res = await listArcs();
    arcs.value = res.items;
  } catch (error) {
    arcsError.value = error instanceof Error ? error.message : String(error);
  }
}

async function loadBranchOptions(): Promise<void> {
  try {
    const res = await listBranches();
    // 轨迹只画后端登记的各端，不含“手动”；下拉选项在此基础上保证有“手动”。
    knownBranchIds.value = res.known_branches.map((b) => b.branch_id);
    // 名字直接用接口返回的，不去查登记表：登记表由顶栏另外一次请求填写，先后不保证。
    const options = res.known_branches.map((b) => ({ branchId: b.branch_id, label: b.label }));
    if (!options.some((opt) => opt.branchId === "operator")) {
      options.push({ branchId: "operator", label: branchName("operator") });
    }
    branchOptions.value = options;
  } catch (error) {
    console.error("[话题与主线] 端列表取失败", error);
    knownBranchIds.value = [];
    branchOptions.value = [{ branchId: "operator", label: branchName("operator") }];
  }
}

// ---- 左栏：待聊话题 ----

/** 标题计数：按真实状态分别数，只列条数大于 0 的那几档，叫法用 labels 的中文名。
 * 顺序固定（进行中 → 已归档 → 已过期），不随数据顺序跳。 */
const topicCountText = computed(() => {
  const order = ["active", "archived", "expired"];
  const tally = new Map<string, number>();
  for (const t of topics.value) {
    tally.set(t.status, (tally.get(t.status) ?? 0) + 1);
  }
  return order
    .filter((status) => (tally.get(status) ?? 0) > 0)
    .map((status) => `${topicStatusLabel(status)} ${tally.get(status)}`)
    .join("，");
});

// 进行中的在前（从新到旧），已归档 / 已过期的变淡排在后面。
const sortedTopics = computed(() => {
  return [...topics.value].sort((left, right) => {
    const leftActive = left.status === "active" ? 1 : 0;
    const rightActive = right.status === "active" ? 1 : 0;
    if (leftActive !== rightActive) return rightActive - leftActive;
    return right.created_at_ms - left.created_at_ms;
  });
});

const filteredTopics = computed(() => {
  if (topicFilter.value === "all") return sortedTopics.value;
  if (topicFilter.value === "world") return sortedTopics.value.filter((t) => t.scope_type === "world");
  if (topicFilter.value === "peer") return sortedTopics.value.filter((t) => t.scope_type === "peer");
  if (topicFilter.value === "dated") return sortedTopics.value.filter((t) => Boolean(t.event_date));
  if (topicFilter.value === "rumor") return sortedTopics.value.filter((t) => t.epistemic === "rumor");
  return sortedTopics.value;
});

/** 24 小时内过期的进行中话题给出还剩几小时的黄标；不足一小时写“不足 1 小时”。 */
function expiryHint(t: TopicSeed): string | null {
  if (t.status !== "active") return null;
  const remaining = t.expires_at_ms - Date.now();
  if (remaining <= 0 || remaining > EXPIRY_SOON_MS) return null;
  const hours = Math.floor(remaining / (60 * 60 * 1000));
  return hours >= 1 ? `还有 ${hours} 小时过期` : "不足 1 小时过期";
}

/** 轨迹一排小方标：按后端登记的各端顺序，每端一格，聊过的深色、没聊过的浅色；
 * 登记表还没到时退回只画聊过的端。 */
function trailBranches(t: TopicSeed): string[] {
  if (!knownBranchIds.value.length) return t.consumed_branches;
  return knownBranchIds.value;
}

// 图例用两个示例端：第一个深色（聊过）、第二个浅色（没聊过）。

function setTopicStatus(t: TopicSeed, status: "active" | "archived"): void {
  void run(() => patchTopic(t.id, { status }), { actionName: "更新话题状态" }).then((res) => {
    if (!res) return;
    void loadTopics();
  });
}

function submitCreateTopic(payload: TopicFormPayload): void {
  void run(
    () =>
      createTopic({
        title: payload.title,
        summary: payload.summary,
        reaction: payload.reaction,
        source_branch: payload.sourceBranch,
        visibility: payload.visibility,
        ttl_ms: null,
        scope_type: payload.scopeType,
        epistemic: payload.epistemic,
        event_date: payload.eventDate,
        event_time_label: payload.eventTimeLabel,
        source_platform: payload.sourcePlatform,
        source_author: payload.sourceAuthor,
        source_url: payload.sourceUrl,
        tags: payload.tags,
      }),
    { actionName: "添加见闻", successMessage: "已添加" },
  ).then((res) => {
    if (!res) return;
    topicDialogVisible.value = false;
    void loadTopics();
  });
}

// ---- 右栏：持续主线 ----

function isArcSettled(arc: LifeArc): boolean {
  return arc.status === "completed" || arc.status === "archived";
}

/** 标题计数：同话题一样按真实状态分别数，只列条数大于 0 的那几档。 */
const arcCountText = computed(() => {
  const order = ["active", "paused", "completed", "archived"];
  const tally = new Map<string, number>();
  for (const arc of arcs.value) {
    tally.set(arc.status, (tally.get(arc.status) ?? 0) + 1);
  }
  return order
    .filter((status) => (tally.get(status) ?? 0) > 0)
    .map((status) => `${arcStatusLabel(status)} ${tally.get(status)}`)
    .join("，");
});

// 进行中、已暂停在前（按最近活动从新到旧），已完结 / 已归档的变淡排在最后。
const sortedArcs = computed(() => {
  const order: Record<string, number> = { active: 0, paused: 1, completed: 2, archived: 2 };
  return [...arcs.value].sort((left, right) => {
    const leftOrder = order[left.status] ?? 3;
    const rightOrder = order[right.status] ?? 3;
    if (leftOrder !== rightOrder) return leftOrder - rightOrder;
    return right.last_event_at_ms - left.last_event_at_ms;
  });
});

function setArcStatus(arc: LifeArc, status: "active" | "paused" | "completed"): void {
  void run(() => patchArc(arc.id, { status }), { actionName: "更新主线状态" }).then((res) => {
    if (!res) return;
    void loadArcs();
  });
}

function openCreateArc(): void {
  arcEditing.value = null;
  arcDialogVisible.value = true;
}

function openUpdateArc(arc: LifeArc): void {
  arcEditing.value = arc;
  arcDialogVisible.value = true;
}

function submitArcForm(payload: ArcFormPayload): void {
  const editing = arcEditing.value;
  if (editing) {
    // 就地更新只提交概要与状态标注（LifeArcPatchIn 支持的字段）。
    void run(() => patchArc(editing.id, { summary: payload.summary, mood_hint: payload.moodHint }), {
      actionName: "更新主线进展",
      successMessage: "已更新",
    }).then((res) => {
      if (!res) return;
      arcDialogVisible.value = false;
      void loadArcs();
    });
    return;
  }
  void run(
    () =>
      createArc({
        title: payload.title,
        summary: payload.summary,
        public_summary: payload.publicSummary,
        visibility: payload.visibility,
        save_id: payload.saveId,
        mood_hint: payload.moodHint,
      }),
    { actionName: "添加主线", successMessage: "已添加" },
  ).then((res) => {
    if (!res) return;
    arcDialogVisible.value = false;
    void loadArcs();
  });
}

// ---- 删除（先确认） ----

interface DeleteRequest {
  kind: "topic" | "arc";
  id: number;
  title: string;
}

const confirmDelete = ref<DeleteRequest | null>(null);

/** 确认框标题按删的对象区分，让运营看清删的是哪一种。 */
const confirmDeleteTitle = computed(() => (confirmDelete.value?.kind === "topic" ? "删除待聊话题" : "删除持续主线"));

function askDeleteTopic(t: TopicSeed): void {
  confirmDelete.value = { kind: "topic", id: t.id, title: t.title };
}

function askDeleteArc(arc: LifeArc): void {
  confirmDelete.value = { kind: "arc", id: arc.id, title: arc.title };
}

function runConfirmDelete(): void {
  const request = confirmDelete.value;
  if (!request) return;
  confirmDelete.value = null;
  if (request.kind === "topic") {
    void run(() => deleteTopic(request.id), { actionName: "删除话题", successMessage: "已删除" }).then((res) => {
      if (!res) return;
      void loadTopics();
    });
    return;
  }
  void run(() => deleteArc(request.id), { actionName: "删除主线", successMessage: "已删除" }).then((res) => {
    if (!res) return;
    void loadArcs();
  });
}

onMounted(() => {
  void loadTopics();
  void loadArcs();
  void loadBranchOptions();
});

// 稳定背景变了说明话题或主线可能增删改，两栏一起重新取。
const offBriefUpdated = onServerEvent("brief_updated", () => {
  void loadTopics();
  void loadArcs();
});
onUnmounted(offBriefUpdated);
</script>

<style scoped>
/* 两栏等宽，间距 20px；窄屏退成单列。 */
.cols {
  display: grid;
  grid-template-columns: minmax(0, 1fr) minmax(0, 1fr);
  gap: 20px;
  align-items: start;
}

@media (max-width: 900px) {
  .cols {
    grid-template-columns: minmax(0, 1fr);
  }
}

.sec-head {
  display: flex;
  align-items: baseline;
  gap: 8px;
  padding-bottom: 4px;
}

.sec-head .btn {
  margin-left: auto;
}

.filter-bar {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-bottom: 8px;
}

.filter-pill {
  padding: 2px 10px;
  border-radius: 999px;
  border: 1px solid var(--rule);
  background: var(--paper);
  color: var(--ink2);
  font-size: var(--font-size-xs);
  cursor: pointer;
}

.filter-pill.on {
  background: var(--ink);
  border-color: var(--ink);
  color: var(--on-ink);
}

.entry-summary {
  flex-basis: 100%;
}

.tag-teal {
  background: var(--paper);
  border-color: var(--teal);
  color: var(--teal);
}

.tag-red {
  background: var(--red-soft);
  border-color: var(--red-rule);
  color: var(--red);
}

/* 条目行：标题一行，元信息一行小字，操作钮靠右垂直居中。 */
.entries {
  /* 离开列表的条目要脱离文档流（见 .list-leave-active），容器得是定位参考。 */
  position: relative;
}

.entry {
  padding: 9px 0;
  border-top: 1px solid var(--rule);
  display: grid;
  grid-template-columns: minmax(0, 1fr) auto;
  gap: 0 12px;
  transition: opacity var(--dur-2) var(--ease-std);
}

.entry-title {
  margin: 0;
  font-size: 15px;
  line-height: 1.5;
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 6px;
}

.entry-meta {
  grid-column: 1;
  font-size: var(--font-size-sm);
  color: var(--ink2);
  line-height: 1.7;
  display: flex;
  flex-wrap: wrap;
  gap: 2px 10px;
  align-items: baseline;
}

.trail-line {
  display: inline-flex;
  align-items: baseline;
  gap: 5px;
}

.trail {
  display: inline-flex;
  gap: 3px;
  vertical-align: middle;
}

.trail-name.off {
  opacity: 0.4;
}

.entry-actions {
  grid-column: 2;
  grid-row: 1 / span 2;
  align-self: center;
  display: flex;
  gap: 6px;
}

/* 已归档 / 已完结的条目整体变淡。 */
.entry.dim {
  opacity: 0.7;
}

.legend {
  margin: 6px 0 4px;
  padding-top: 8px;
  border-top: 1px solid var(--rule);
}
</style>
