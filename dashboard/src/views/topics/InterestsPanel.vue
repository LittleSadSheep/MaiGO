<template>
  <section class="panel interests-panel">
    <div class="sec-head">
      <div>
        <h3 class="panel-title">兴趣热度与偏好培养 <span class="muted">{{ countText }}</span></h3>
        <p class="muted sub">
          刷到的非传闻见闻与麦麦正向聊起会渐进积累热度；高阈值达标后自动进入稳定背景，也可由运营一键置顶固定或屏蔽。
        </p>
      </div>
      <button class="btn" type="button" @click="showAddForm = !showAddForm">
        {{ showAddForm ? "收起" : "+ 新增关注 / 屏蔽" }}
      </button>
    </div>

    <form v-if="showAddForm" class="add-bar" @submit.prevent="submitCreate">
      <input
        v-model="draft.displayName"
        required
        maxlength="64"
        placeholder="主题或领域名（如 二次元乐队 / 机械动力）"
      />
      <UiSelect v-model="draft.category" :options="CATEGORY_OPTIONS" aria-label="兴趣分类" />
      <UiSelect v-model="draft.status" :options="MANUAL_STATUS_OPTIONS" aria-label="初始状态" />
      <input v-model="draft.notes" maxlength="300" placeholder="备注（可选）" />
      <button class="btn btn-ink" type="submit" :disabled="running">保存</button>
    </form>

    <p v-if="loadError" class="load-error">
      没能取到兴趣画像：{{ loadError }}
      <button class="btn btn-quiet" type="button" @click="loadInterests">重试</button>
    </p>

    <div v-else-if="items.length === 0" class="muted empty-hint">
      暂无兴趣记录。随着刷到见闻并在群聊或直播里聊起来，这里会自动浮现麦麦逐渐上头的方向；也可手动置顶想重点关注的话题。
    </div>

    <div v-else class="interest-grid">
      <div
        v-for="item in items"
        :key="item.id"
        class="interest-card"
        :class="{
          'is-pinned': item.status === 'pinned',
          'is-promoted': item.status === 'promoted',
          'is-muted': item.status === 'muted',
        }"
      >
        <div class="ic-head">
          <b class="ic-name">{{ item.display_name }}</b>
          <span class="pill" :class="statusPillClass(item.status)">{{ interestStatusLabel(item.status) }}</span>
          <span class="pill">{{ interestCategoryLabel(item.category) }}</span>
        </div>

        <div class="ic-meter">
          <div class="ic-bar-track">
            <div class="ic-bar-fill" :style="{ width: `${Math.min(100, Math.round(item.heat_score * 10))}%` }"></div>
          </div>
          <span class="ic-heat">{{ item.heat_score.toFixed(1) }}</span>
        </div>

        <div class="ic-stats muted">
          <span>接触 {{ item.exposure_count }} 次</span>
          <span>正向聊过 {{ item.positive_chat_count }} 次</span>
          <span v-if="item.negative_count > 0">无感 {{ item.negative_count }} 次</span>
        </div>
        <p v-if="item.notes" class="ic-notes muted">{{ item.notes }}</p>

        <div class="ic-actions">
          <button
            v-if="item.status !== 'pinned'"
            class="btn btn-quiet"
            type="button"
            :disabled="running"
            @click="setStatus(item, 'pinned')"
          >
            置顶固定
          </button>
          <button
            v-else
            class="btn btn-quiet"
            type="button"
            :disabled="running"
            @click="setStatus(item, 'active')"
          >
            取消置顶
          </button>
          <button
            v-if="item.status !== 'muted'"
            class="btn btn-quiet"
            type="button"
            :disabled="running"
            @click="setStatus(item, 'muted')"
          >
            屏蔽
          </button>
          <button
            v-else
            class="btn btn-quiet"
            type="button"
            :disabled="running"
            @click="setStatus(item, 'active')"
          >
            解除屏蔽
          </button>
          <button
            class="btn btn-quiet btn-danger-text"
            type="button"
            :disabled="running"
            @click="removeItem(item)"
          >
            删除
          </button>
        </div>
      </div>
    </div>
  </section>
</template>

<script setup lang="ts">
/** 兴趣热度与偏好培养面板：展示自动演化出的兴趣方向，支持运营一键置顶、屏蔽或手动新增。 */
import { computed, onMounted, onUnmounted, reactive, ref } from "vue";
import { createInterest, deleteInterest, listInterests, patchInterest } from "../../api/endpoints";
import type { InterestCategory, InterestProfile, InterestStatus } from "../../api/types";
import { interestCategoryLabel, interestStatusLabel } from "../../constants/labels";
import { useAction } from "../../composables/useAction";
import { useServerEvents } from "../../composables/useServerEvents";
import UiSelect from "../../components/UiSelect.vue";

const CATEGORY_OPTIONS = [
  { value: "music", label: "音乐/演出" },
  { value: "game", label: "游戏/模组" },
  { value: "anime", label: "番剧/二次元" },
  { value: "tech", label: "技术/AI" },
  { value: "vtuber", label: "虚拟主播" },
  { value: "life", label: "生活日常" },
  { value: "general", label: "综合" },
];

const MANUAL_STATUS_OPTIONS = [
  { value: "pinned", label: "置顶固定（进稳定背景）" },
  { value: "active", label: "活跃关注（加权选材）" },
  { value: "muted", label: "直接屏蔽（不聊不反哺）" },
];

const items = ref<InterestProfile[]>([]);
const loadError = ref("");
const showAddForm = ref(false);

const draft = reactive({
  displayName: "",
  category: "general" as InterestCategory,
  status: "pinned" as InterestStatus,
  notes: "",
});

const { running, run } = useAction();
const { onServerEvent } = useServerEvents();

const countText = computed(() => {
  if (!items.value.length) return "";
  const pinned = items.value.filter((i) => i.status === "pinned").length;
  const promoted = items.value.filter((i) => i.status === "promoted").length;
  const muted = items.value.filter((i) => i.status === "muted").length;
  const parts: string[] = [`共 ${items.value.length} 项`];
  if (pinned > 0) parts.push(`置顶 ${pinned}`);
  if (promoted > 0) parts.push(`已升格 ${promoted}`);
  if (muted > 0) parts.push(`已屏蔽 ${muted}`);
  return parts.join(" · ");
});

function statusPillClass(status: InterestStatus): string {
  if (status === "pinned") return "pill-teal";
  if (status === "promoted") return "pill-amber";
  if (status === "muted") return "pill-muted";
  return "";
}

async function loadInterests(): Promise<void> {
  loadError.value = "";
  try {
    const res = await listInterests();
    items.value = res.items;
  } catch (error) {
    loadError.value = error instanceof Error ? error.message : String(error);
  }
}

function submitCreate(): void {
  const name = draft.displayName.trim();
  if (!name) return;
  void run(
    () =>
      createInterest({
        display_name: name,
        category: draft.category,
        status: draft.status,
        notes: draft.notes.trim(),
      }),
    { actionName: "保存兴趣方向", successMessage: "已保存" },
  ).then((res) => {
    if (!res) return;
    draft.displayName = "";
    draft.notes = "";
    showAddForm.value = false;
    void loadInterests();
  });
}

function setStatus(item: InterestProfile, status: InterestStatus): void {
  void run(() => patchInterest(item.id, { status }), { actionName: "更新兴趣状态" }).then((res) => {
    if (!res) return;
    void loadInterests();
  });
}

function removeItem(item: InterestProfile): void {
  void run(() => deleteInterest(item.id), { actionName: "删除兴趣方向", successMessage: "已删除" }).then((res) => {
    if (!res) return;
    void loadInterests();
  });
}

onMounted(() => {
  void loadInterests();
});

const offBrief = onServerEvent("brief_updated", () => {
  void loadInterests();
});
onUnmounted(offBrief);
</script>

<style scoped>
.interests-panel {
  margin-top: 20px;
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.sec-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
}

.sub {
  margin: 4px 0 0;
  font-size: var(--font-size-sm);
}

.add-bar {
  display: grid;
  grid-template-columns: minmax(160px, 1.4fr) minmax(110px, 0.9fr) minmax(150px, 1.1fr) minmax(140px, 1.2fr) auto;
  gap: 8px;
  padding: 10px;
  border-radius: var(--radius);
  border: 1px dashed var(--rule);
  background: var(--paper);
}

@media (max-width: 900px) {
  .add-bar {
    grid-template-columns: minmax(0, 1fr);
  }
}

.empty-hint {
  margin: 0;
}

.interest-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(260px, 1fr));
  gap: 10px;
}

.interest-card {
  padding: 10px 12px;
  border-radius: var(--radius);
  border: 1px solid var(--rule);
  background: var(--paper);
  display: flex;
  flex-direction: column;
  gap: 7px;
}

.interest-card.is-pinned {
  border-left: 3px solid var(--teal);
}

.interest-card.is-promoted {
  border-left: 3px solid var(--amber);
}

.interest-card.is-muted {
  opacity: 0.62;
  border-style: dashed;
}

.ic-head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
}

.ic-name {
  font-size: 14.5px;
  color: var(--ink);
}

.ic-meter {
  display: flex;
  align-items: center;
  gap: 8px;
}

.ic-bar-track {
  flex: 1;
  height: 5px;
  border-radius: 999px;
  background: var(--rule);
  overflow: hidden;
}

.ic-bar-fill {
  height: 100%;
  background: var(--teal);
  border-radius: 999px;
  transition: width 240ms var(--ease-out);
}

.interest-card.is-promoted .ic-bar-fill {
  background: var(--amber);
}

.interest-card.is-muted .ic-bar-fill {
  background: var(--ink2);
}

.ic-heat {
  font-family: var(--font-mono);
  font-size: var(--font-size-xs);
  color: var(--ink2);
  min-width: 24px;
  text-align: right;
}

.ic-stats {
  display: flex;
  flex-wrap: wrap;
  gap: 4px 10px;
  font-size: var(--font-size-xs);
}

.ic-notes {
  margin: 0;
  font-size: var(--font-size-xs);
}

.ic-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
  margin-top: 2px;
}

.ic-actions .btn {
  padding: 2px 8px;
  font-size: var(--font-size-xs);
}

.btn-danger-text {
  color: var(--red);
}

.pill {
  padding: 1px 7px;
  border-radius: 999px;
  border: 1px solid var(--rule);
  background: var(--white);
  color: var(--ink2);
  font-size: 11.5px;
}

.pill-teal {
  background: var(--teal-soft, var(--paper));
  border-color: var(--teal);
  color: var(--teal);
}

.pill-amber {
  background: var(--amber-soft);
  border-color: var(--amber-rule);
  color: var(--amber);
}

.pill-muted {
  background: var(--red-soft);
  border-color: var(--red-rule);
  color: var(--red);
}
</style>
