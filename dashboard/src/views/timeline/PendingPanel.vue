<template>
  <div ref="panelEl" class="panel" :class="{ 'is-pinged': pinged }">
    <h3 class="panel-title">待处理 <span v-if="total > 0" class="cnt">{{ total }}</span></h3>
    <p v-if="total === 0" class="muted empty-line">现在没有要你处理的事。</p>

    <!-- 待兑现约定：点“去言行页核对”时先把这一组标记为已看过，再跳到言行页 -->
    <div v-if="promises && promises.items.length > 0" class="todo">
      <div class="t">有 {{ promises.items.length }} 条待兑现的约定，还没有人看过</div>
      <div class="s">{{ promiseTexts }}</div>
      <div class="a">
        <button class="btn" type="button" @click="goAnchors">去“言行”核对</button>
      </div>
    </div>

    <!-- 疑似同人待审候选：系统只提示，不自动合并 -->
    <div v-for="candidate in candidates" :key="candidate.id" class="todo">
      <div class="t">「{{ candidate.external_name }}」和其他端的一个人昵称相同</div>
      <div class="s">是不是同一个人？系统不会自动合并，等你确认。</div>
      <div class="a">
        <button class="btn" type="button" @click="goPersons">去“人物”确认</button>
      </div>
    </div>

    <!-- 临期待聊话题 -->
    <div v-for="topic in topics" :key="topic.id" class="todo">
      <div class="t">待聊话题「{{ topic.title }}」还有 {{ hoursLeft(topic.expires_at_ms) }} 小时过期</div>
      <div class="s">{{ topic.summary }}</div>
      <div class="a">
        <button class="btn" type="button" @click="goTopics">去“话题与主线”处理</button>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
/** “待处理”面板：三类要运营决定的事，各一张卡片。
 * 数据与顶栏共享 usePendingItems 的同一份模块级单例，这里不做取数。 */
import { computed, nextTick, onActivated, onDeactivated, onUnmounted, ref, watch } from "vue";
import {
  usePendingItems,
  type PendingCandidates,
  type PendingGroup,
  type PendingPromises,
  type PendingTopics,
} from "../../composables/usePendingItems";

const { total, groups, markPromisesSeen, ping } = usePendingItems();

// ---- 顶栏点了“待处理”：把自己滚进视野并亮一下 ----

const panelEl = ref<HTMLElement | null>(null);
const pinged = ref(false);
/** 页面是否在前台：keep-alive 切走时为假，这时来的请求等回到前台再播。 */
const active = ref(true);
/** 已经播过的请求序号。 */
let playedPing = ping.value;
let pingTimer: number | null = null;

function playPing(): void {
  playedPing = ping.value;
  // 先摘掉再挂上，保证连点两次也重播。
  pinged.value = false;
  void nextTick(() => {
    pinged.value = true;
    const reduced = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    panelEl.value?.scrollIntoView({ behavior: reduced ? "auto" : "smooth", block: "center" });
    if (pingTimer !== null) window.clearTimeout(pingTimer);
    pingTimer = window.setTimeout(() => {
      pinged.value = false;
      pingTimer = null;
    }, 1500);
  });
}

watch(ping, () => {
  if (active.value) playPing();
});

onActivated(() => {
  active.value = true;
  // 切走期间点的“待处理”：回到前台时补播。
  if (playedPing !== ping.value) playPing();
});
onDeactivated(() => {
  active.value = false;
});
onUnmounted(() => {
  if (pingTimer !== null) window.clearTimeout(pingTimer);
});

function findGroup<T extends PendingGroup>(kind: PendingGroup["kind"]): T | undefined {
  return groups.value.find((group): group is T => group.kind === kind);
}

const promises = computed<PendingPromises | undefined>(() => findGroup<PendingPromises>("promises"));
const candidates = computed<PendingCandidates["items"]>(() => findGroup<PendingCandidates>("candidates")?.items ?? []);
const topics = computed<PendingTopics["items"]>(() => findGroup<PendingTopics>("topics")?.items ?? []);

const promiseTexts = computed<string>(() =>
  (promises.value?.items ?? []).map((anchor) => `“${anchor.content}”`).join("；"),
);

/** 距过期还有的整小时数，不足 1 小时按 1 计，避免显示“还有 0 小时”。 */
function hoursLeft(expiresAtMs: number): number {
  return Math.max(1, Math.ceil((expiresAtMs - Date.now()) / 3600_000));
}

function goAnchors(): void {
  const items = promises.value?.items ?? [];
  if (items.length > 0) markPromisesSeen(items.map((anchor) => anchor.id));
  window.location.hash = "#/anchors";
}

function goPersons(): void {
  window.location.hash = "#/persons";
}

function goTopics(): void {
  window.location.hash = "#/topics";
}
</script>

<style scoped>
/* 顶栏点了“待处理”时亮一下：一圈黄晕从面板边缘扩开再消失。 */
.panel.is-pinged {
  animation: panel-ping 1.5s var(--ease-out);
}

.cnt {
  color: var(--amber);
  margin-left: 6px;
}

.empty-line {
  margin: 8px 0 4px;
}

.todo {
  padding: 10px 0 10px 11px;
  border-top: 1px solid var(--rule);
  border-left: 3px solid var(--amber-dot);
  margin-top: 6px;
}

.todo .t {
  font-size: 14px;
  line-height: 1.5;
}

.todo .s {
  font-size: 13px;
  color: var(--ink2);
  margin-top: 2px;
  overflow-wrap: anywhere;
}

.todo .a {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-top: 8px;
}
</style>
