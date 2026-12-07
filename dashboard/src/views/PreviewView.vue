<template>
  <div class="page">
    <div class="page-head">
      <div>
        <h1 v-scramble>各端读到的</h1>
        <p>
          查某个端、在某种场合下实际拿到的文字，比如用来确认私聊的内容没有出现在直播间的公开场合。它是只读的查看工具，不改任何设置。
          “场合”说的是被查看的那个端当时处在什么场合：公开直播是公开场合，群聊是群聊场合，私聊是私聊场合；换个场合，同一个端拿到的不一样，这和这个面板给谁看无关。
        </p>
      </div>
    </div>

    <!-- 端与场合放在同一行：左侧选端、右侧选场合，两组分段开关均由阻尼弹簧驱动平滑滑动。 -->
    <div class="pickers">
      <div class="picker">
        <span class="picker-label">端</span>
        <div class="seg" v-slide-indicator="{ variant: 'pill' }">
          <button
            v-for="b in branchChoices"
            :key="b.id"
            type="button"
            :class="{ on: b.id === branchId }"
            @click="handleBranchClick(b.id)"
          >
            {{ b.label }}
          </button>
        </div>
      </div>
      <div class="picker">
        <span class="picker-label">它当时的场合</span>
        <div class="seg" v-slide-indicator="{ variant: 'pill' }">
          <button
            v-for="v in VISIBILITY_CHOICES"
            :key="v.value"
            type="button"
            :class="{ on: v.value === visibility }"
            @click="handleVisibilityClick(v.value)"
          >
            {{ v.label }}
          </button>
        </div>
      </div>
    </div>

    <div v-if="loadError" class="load-error">
      <span>没能取到各端读到的内容：{{ loadError }}</span>
      <button class="btn" type="button" @click="loadAll">重试</button>
    </div>

    <div v-else class="two">
      <!-- 左：稳定背景（逐字节稳定的系统提示词固定段） -->
      <div class="prompt-card">
        <div class="prompt-head">
          <b>稳定背景</b>
          <span class="meta">{{ currentBranchLabel }}，{{ visibilityLabel(visibility) }} · 版本 {{ etagShort }}</span>
          <button class="btn btn-quiet copy-btn" type="button" :disabled="!preview" @click="copyBrief">复制</button>
        </div>
        <!-- 取回新数据时由无阻塞弹簧切换文字，连续切换端或场合不排队。 -->
        <SpringSwap axis="y" :direction="1" :distance="10">
          <pre :key="`brief-${previewVersion}`" :class="{ 'is-busy': previewLoading }">{{ preview?.stable_brief || "（空）" }}</pre>
        </SpringSwap>
        <div class="prompt-foot">
          <span class="meta">
            稳定背景在各端读的时候一字不变，为了让模型的前缀缓存一直能用；它只收已经封存的时段，还在进行的时段在实时动态里。
          </span>
        </div>
      </div>

      <div class="aside">
        <!-- 右上：实时动态（每次请求现算的请求尾段） -->
        <div class="prompt-card">
          <div class="prompt-head">
            <b>实时动态</b>
            <span class="meta">每次请求时现算，跟着当下变</span>
          </div>
          <SpringSwap axis="y" :direction="1" :distance="10">
            <pre :key="`live-${previewVersion}`" :class="{ 'is-busy': previewLoading }">{{ preview?.live_context || "（空）" }}</pre>
          </SpringSwap>
          <div class="prompt-foot">
            <span class="meta">
              别的端有场次在运行时，这一段的最前面会写明“你此刻正在××开直播……”并带上那场的实时事项；
              查看的就是正在运行的那个端时，写的是本端还没结案的实时事项。场次刚结束时，开头是这场直播的回顾；
              其余时候只有还在进行的时段或近期事件。
            </span>
          </div>
        </div>

          <!-- 场合差异说明：条数从当前作息日的原始事件按可见范围数出来。
               哪一档能读什么照后端 allowed_visibilities 的规则写：公开与私聊场合都不是只读本档。 -->
          <div class="panel plain-panel">
            <h3 class="panel-title">换一个场合，会多什么、少什么</h3>
            <ul class="plain-list">
              <li><b>公开的内容，今天 {{ counts.publicCount }} 条</b>三种场合都读得到。</li>
              <li>
                <b>群聊的内容，今天 {{ counts.groupCount }} 条</b>群聊和私聊场合原样读得到；公开场合也读得到，
                只是用大模型整理日记时会改写成公开口吻。
              </li>
              <li><b>私聊的内容，今天 {{ counts.privateCount }} 条</b>只有私聊场合读得到，公开和群聊场合都读不到。</li>
            </ul>
          <p v-if="countsTruncated" class="hint count-note">这一天的事件超过 300 条，以上条数按这一天最新的 300 条计。</p>
        </div>

        <!-- 在场人物摘要：填来访账号，看这个账号在场时各端模型会拿到的脱敏卡片 -->
        <div class="panel plain-panel">
          <h3 class="panel-title">在场人物摘要<span class="title-note">调试用：填在场账号看脱敏卡片</span></h3>
          <div class="row actor-row">
            <input v-model="activeActors" class="actor-input" placeholder="平台:账号，例如 qq:placeholder-user-a；多个用逗号隔开" @keydown.enter="applyActors" />
            <button class="btn" type="button" :disabled="previewLoading" @click="applyActors">查看</button>
          </div>
          <Transition name="fade">
            <pre v-if="actorHints" class="actor-box">{{ actorHints }}</pre>
            <p v-else class="hint">没有命中。填了在场账号并命中已绑定的档案时，这里显示各端模型会拿到的人物摘要。</p>
          </Transition>
        </div>
      </div>
    </div>

    <!-- 待聊话题在各端聊过的轨迹：只记有没有聊过，不记时间 -->
    <div class="panel topics-panel">
      <h3 class="panel-title">
        待聊话题在各端聊过的轨迹
        <span class="title-note">深色是那个端聊过，浅色是没聊过</span>
      </h3>
      <table v-if="topicRows.length" class="mx">
        <thead>
          <tr>
            <th class="topic-col">话题</th>
            <th v-for="b in topicBranches" :key="b" :class="{ cur: b === branchId }">{{ branchName(b) }}</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="t in topicRows" :key="t.id">
            <td class="topic-col">{{ t.title }}</td>
            <td v-for="b in topicBranches" :key="b" :class="{ cur: b === branchId }">
              <i :class="{ no: !t.consumed_branches.includes(b) }" :title="t.consumed_branches.includes(b) ? `${branchName(b)}聊过` : `${branchName(b)}没聊过`"></i>
            </td>
          </tr>
        </tbody>
      </table>
      <p v-else class="hint">当前没有进行中的待聊话题。</p>
    </div>
  </div>
</template>

<script setup lang="ts">
/** “各端读到的”页：只读查看某个端在某种场合下实际拿到的上下文文字。
 * 数据全部来自后端现算（/preview-view、/timeline、/topics），本地不做任何改写；
 * 实时更新靠订阅后端通知流，页面不做定时轮询、不设刷新按钮。
 */
import { computed, onMounted, onUnmounted, ref } from "vue";
import {
  getTimeline,
  listBranches,
  listTopics,
  previewView,
} from "../api/endpoints";
import type { PreviewViewResponse, TopicSeed } from "../api/types";
import { branchName, visibilityLabel } from "../constants/labels";
import { useMessages } from "../composables/useMessages";
import { useServerEvents } from "../composables/useServerEvents";
import SpringSwap from "../components/SpringSwap.vue";

/** 场合选择器的固定三档，顺序与说明文字一致。 */
const VISIBILITY_CHOICES = [
  { value: "public", label: "公开" },
  { value: "group", label: "群聊" },
  { value: "private", label: "私聊" },
] as const;

const { showSuccess } = useMessages();
const { onServerEvent } = useServerEvents();

const branchesLoading = ref(false);
const branchChoices = ref<Array<{ id: string; label: string }>>([]);
const branchId = ref("");
const visibility = ref<string>("group");

const preview = ref<PreviewViewResponse | null>(null);
const previewLoading = ref(false);
/** 每取回一次上下文就加一：两段文字用它做 key，取回新数据时一起换一次。
 * 不用端和场合做 key，是因为点了切换以后数据还没回来，旧文字要留着（压淡）而不是先消失。 */
const previewVersion = ref(0);
const loadError = ref("");
const activeActors = ref("");
/** 点“查看”时实际交给后端的在场账号。收到通知自动重取时也用它，不把还没提交的输入带进去。 */
const appliedActors = ref("");

const topics = ref<TopicSeed[]>([]);

/** 端的显示名：优先用后端登记的中文名，没有时原样显示标识。 */
const currentBranchLabel = computed(() => (branchId.value ? branchName(branchId.value) : ""));
const etagShort = computed(() => preview.value?.brief_etag.slice(0, 8) ?? "");

/** 在场人物摘要卡片的一行一个提示，原样显示后端脱敏后的文字。 */
const actorHints = computed(() =>
  (preview.value?.actor_cards ?? []).map((card) => card.hint).filter((h) => h.trim()).join("\n"),
);

/** 当前作息日原始事件按可见范围的条数，用来解释换一个场合会多什么、少什么。 */
const counts = computed(() => {
  const result = { publicCount: 0, groupCount: 0, privateCount: 0 };
  for (const event of dayEvents.value) {
    if (event.visibility === "public") result.publicCount += 1;
    else if (event.visibility === "group") result.groupCount += 1;
    else if (event.visibility === "private") result.privateCount += 1;
  }
  return result;
});

const dayEvents = ref<Array<{ visibility: string }>>([]);
/** 当天事件总数（events_total）；取回条数被 300 截断时要在条数面板注明口径。 */
const dayEventsTotal = ref<number | null>(null);

/** 条数面板是否被截断：总数超过实际取回的条数时成立。 */
const countsTruncated = computed(
  () => dayEventsTotal.value !== null && dayEventsTotal.value > dayEvents.value.length,
);

/** 轨迹表的行：只取进行中的话题。 */
const topicRows = computed(() => topics.value.filter((t) => t.status === "active"));

/** 轨迹表的列：所有进行中话题出现过的端，再保证当前选中的端一定有一列。 */
const topicBranches = computed(() => {
  const ids = new Set<string>();
  if (branchId.value) ids.add(branchId.value);
  for (const t of topicRows.value) for (const b of t.consumed_branches) ids.add(b);
  return Array.from(ids);
});

/** 拉端列表：known_branches 为主，branches 里出现过的其他端补在后面。 */
async function loadBranches(): Promise<void> {
  branchesLoading.value = true;
  try {
    const data = await listBranches();
    const merged: Array<{ id: string; label: string }> = [];
    const seen = new Set<string>();
    for (const entry of data.known_branches) {
      if (!seen.has(entry.branch_id)) {
        seen.add(entry.branch_id);
        merged.push({ id: entry.branch_id, label: entry.label || branchName(entry.branch_id) });
      }
    }
    for (const b of data.branches) {
      // “手动”是看板自己写入时用的分支标识，不是会读上下文的接入端，不给选。
      if (seen.has(b.branch_id) || b.branch_id === "operator") continue;
      seen.add(b.branch_id);
      merged.push({ id: b.branch_id, label: b.label });
    }
    branchChoices.value = merged;
    // 默认选中第一个端；已选中的端还在列表里时保持不变。
    if (!branchId.value || !seen.has(branchId.value)) {
      branchId.value = merged[0]?.id ?? "";
    }
  } catch (error) {
    loadError.value = error instanceof Error ? error.message : String(error);
  } finally {
    branchesLoading.value = false;
  }
}

/** 拉上下文视图：端、场合、在场账号都作为查询参数交给后端现算。 */
async function fetchPreview(): Promise<void> {
  if (!branchId.value) return;
  previewLoading.value = true;
  try {
    preview.value = await previewView({
      branch_id: branchId.value,
      target_visibility: visibility.value,
      active_actors: appliedActors.value,
    });
    previewVersion.value += 1;
    loadError.value = "";
  } catch (error) {
    loadError.value = error instanceof Error ? error.message : String(error);
  } finally {
    previewLoading.value = false;
  }
}

/** 拉当前作息日的原始事件（按可见范围数条数用），取响应里的 current_day。 */
async function fetchDayEvents(): Promise<void> {
  try {
    const data = await getTimeline({ limit_events: 300, events_for_day: true });
    dayEvents.value = data.events;
    dayEventsTotal.value = data.events_total;
  } catch (error) {
    // 条数说明是辅助信息，失败时不覆盖主数据的错误提示，仅在控制台留日志。
    console.error("[各端读到的] 读取当天事件失败", error);
  }
}

/** 拉待聊话题（轨迹表行数据）。 */
async function fetchTopics(): Promise<void> {
  try {
    const data = await listTopics();
    topics.value = data.items;
  } catch (error) {
    console.error("[各端读到的] 读取待聊话题失败", error);
  }
}

/** 首次与事件驱动时的整体取数：主数据失败显示错误与重试，辅助数据各自留日志。 */
async function loadAll(): Promise<void> {
  loadError.value = "";
  await Promise.all([loadBranches(), fetchTopics()]);
  await Promise.all([fetchPreview(), fetchDayEvents()]);
}

/** 复制稳定背景原文：逐字节复制后端返回的文本，不改写。 */
async function copyBrief(): Promise<void> {
  const text = preview.value?.stable_brief ?? "";
  if (!text) return;
  try {
    await navigator.clipboard.writeText(text);
    showSuccess("已复制稳定背景");
  } catch (error) {
    console.error("[各端读到的] 复制稳定背景失败", error);
  }
}

/** “查看”：把输入框里的在场账号记为已提交的值，再重新取上下文。 */
function applyActors(): void {
  appliedActors.value = activeActors.value.trim();
  void fetchPreview();
}

// 切换端或场合都重新取数：两段文字来自同一个接口，一起换。
function handleBranchClick(id: string): void {
  if (branchId.value === id) return;
  branchId.value = id;
  void fetchPreview();
}

function handleVisibilityClick(value: string): void {
  if (visibility.value === value) return;
  visibility.value = value;
  void fetchPreview();
}

let offEvents: Array<() => void> = [];

onMounted(() => {
  void loadAll();
  // 稳定背景变更、事件入库都影响这里显示的文字；端上下线影响端列表。
  offEvents = [
    onServerEvent("brief_updated", () => void fetchPreview()),
    onServerEvent("events_ingested", () => {
      void fetchPreview();
      void fetchDayEvents();
    }),
    onServerEvent("presence_updated", () => {
      void loadBranches();
      void fetchPreview();
    }),
  ];
});

onUnmounted(() => {
  for (const off of offEvents) off();
  offEvents = [];
});
</script>

<style scoped>
/* 选择器：端与场合排在同一行，左右两端对齐；窄屏才自然换行。 */
.pickers {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 10px 24px;
  margin-bottom: 16px;
}
.picker {
  display: flex;
  align-items: center;
  gap: 10px;
  font-size: 13px;
  color: var(--ink2);
  white-space: nowrap;
}

/* 读取失败的一行说明加重试入口 */
.load-error {
  display: flex;
  align-items: center;
  gap: 12px;
  padding: 10px 16px;
  margin-bottom: 16px;
  border: 1px solid var(--rule);
  border-radius: var(--radius);
  background: var(--white);
  color: var(--ink2);
  font-size: 13.5px;
}

/* 左右两栏：左稳定背景，右实时动态加说明面板 */
.two {
  display: grid;
  grid-template-columns: minmax(0, 1.1fr) minmax(0, 0.9fr);
  gap: 18px;
  align-items: start;
  margin-bottom: 18px;
}
.aside {
  display: grid;
  gap: 14px;
  align-content: start;
}

/* 提示词卡片：头部、保留换行的正文、底部说明 */
.prompt-card {
  background: var(--white);
  border: 1px solid var(--rule);
  border-radius: 10px;
}
.prompt-head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 4px 12px;
  padding: 10px 16px;
  border-bottom: 1px solid var(--rule);
  font-size: 13.5px;
}
.copy-btn {
  margin-left: auto;
}
.prompt-card pre {
  margin: 0;
  padding: 12px 16px 16px;
  white-space: pre-wrap;
  word-break: break-word;
  font-family: inherit;
  font-size: 14px;
  line-height: 1.85;
  color: var(--ink);
  transition: opacity var(--dur-2) var(--ease-std);
}
/* 正在重新取数：旧文字先压淡，取回来再换上新文字。 */
.prompt-card pre.is-busy {
  opacity: 0.5;
}
.prompt-foot {
  padding: 10px 16px 12px;
  border-top: 1px solid var(--rule);
}
.meta {
  font-size: 13px;
  color: var(--ink2);
}

/* 场合差异与在场人物摘要面板 */
.plain-panel {
  padding: 12px 16px 8px;
}
.plain-panel .panel-title {
  display: flex;
  align-items: baseline;
  gap: 8px;
  padding-bottom: 4px;
  font-size: 14.5px;
  font-weight: 650;
}
.title-note {
  margin-left: auto;
  font-size: 13px;
  font-weight: 400;
  color: var(--ink2);
}
.plain-list {
  margin: 0;
  padding: 0;
  list-style: none;
}
.plain-list li {
  padding: 7px 0;
  border-top: 1px solid var(--rule);
  font-size: 14px;
  line-height: 1.55;
}
.plain-list li:first-child {
  border-top: 0;
}
.plain-list b {
  font-weight: 650;
}
.count-note {
  margin: 0;
  padding: 4px 0 6px;
  border-top: 1px solid var(--rule);
  font-size: 13px;
}

/* 在场人物摘要的调试输入与结果 */
.actor-row {
  gap: 8px;
  padding: 6px 0 8px;
}
.actor-input {
  flex: 1 1 200px;
  font-size: 13.5px;
  padding: 5px 10px;
  border: 1px solid var(--rule);
  border-radius: 6px;
  background: var(--white);
  color: var(--ink);
}
.actor-box {
  margin: 0 0 8px;
  padding: 8px 12px;
  white-space: pre-wrap;
  font-family: inherit;
  font-size: 13.5px;
  line-height: 1.7;
  background: var(--soft);
  border-radius: 6px;
}

/* 话题轨迹表 */
.topics-panel {
  padding: 12px 16px 8px;
}
.topics-panel .panel-title {
  display: flex;
  align-items: baseline;
  gap: 8px;
  padding-bottom: 4px;
  font-size: 14.5px;
  font-weight: 650;
}
.mx {
  width: 100%;
  border-collapse: collapse;
  font-size: 14px;
  margin-top: 4px;
}
.mx th,
.mx td {
  border: 0;
  border-top: 1px solid var(--rule);
  padding: 7px 10px;
  text-align: center;
}
.mx tr:first-child th {
  border-top: 0;
}
.mx th {
  font-weight: 600;
  color: var(--ink2);
  font-size: 13px;
  /* 端名不折行：各端那一列收窄到名字的宽度，多余宽度都给话题列。 */
  white-space: nowrap;
}
.mx .topic-col {
  text-align: left;
  padding-left: 0;
  /* 话题列吃掉多余宽度，让各端那一列收窄到方标大小。 */
  width: 100%;
}
.mx .cur {
  background: var(--cur-col);
}
.mx i {
  display: inline-block;
  width: 10px;
  height: 10px;
  border-radius: 50%;
  background: var(--ink);
}
.mx i.no {
  background: transparent;
  box-shadow: inset 0 0 0 1.5px var(--cut);
}
</style>
