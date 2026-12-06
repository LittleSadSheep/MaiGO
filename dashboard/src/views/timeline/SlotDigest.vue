<template>
  <section class="digest">
    <header class="digest-h">
      <h2>{{ headingText }}</h2>
      <span v-if="inProgress" class="tag tag-red">进行中</span>
      <span v-else-if="sealed" class="tag tag-ink">已封存</span>
      <template v-if="chronicle">
        <span v-if="chronicle.mood_tag" class="meta">情绪 <b>{{ chronicle.mood_tag }}</b></span>
        <span v-if="chronicle.unfinished_thread" class="meta">未完事项 <b>{{ chronicle.unfinished_thread }}</b></span>
      </template>
      <span v-if="showActions" class="hacts">
        <button class="btn btn-quiet" type="button" :disabled="acting" @click="emit('synthesize', false)">现在整理</button>
        <!-- 强制封存会把今天所有未封存的时段一起封存，通常就是当前这一个，所以只在当前时段给这个按钮 -->
        <button v-if="inProgress" class="btn btn-quiet" type="button" :disabled="acting" @click="emit('synthesize', true)">
          封存这一时段
        </button>
      </span>
    </header>

    <p v-if="hasDigestBody" class="srcs">
      由 {{ sourceTotal }} 条记录整理而来
      <span v-for="sc in matchedSourceCounts" :key="sc.branchId" class="srcpair">
        <SourceMark :branch-id="sc.branchId" />{{ sc.count }}
      </span>
      <span v-if="missingCount > 0" class="hint">另有 {{ missingCount }} 条没取到</span>
    </p>

    <p v-if="hasDigestBody" class="text">{{ chronicle?.body }}</p>
    <p v-else class="muted">还没有整理。这个时段里的原始记录如下。</p>

    <!-- 私聊内容单独一段：面板是运营自己看的，照常显示，但标出它只在私聊场合读得到 -->
    <div v-if="privateEvents.length > 0" class="priv">
      <span class="tag tag-ink">私聊</span>
      <span class="txt">{{ privateSummaryText }}</span>
      <span class="note">这一段只在私聊场合读得到。</span>
    </div>

    <!-- 原始记录：展开时新露出来的条目从上往下落进列表（过渡类在 styles.css 的 .list-*）。 -->
    <TransitionGroup v-if="events.length > 0" name="list" tag="ul" class="rec">
      <li v-for="ev in visibleEvents" :key="ev.id">
        <time>{{ formatHHMM(ev.occurred_at_ms) }}</time>
        <span class="src"><SourceMark :branch-id="ev.branch_id" /></span>
        <span class="meta">{{ eventKindLabel(ev.kind) }}</span>
        <span class="txt">
          <span v-if="ev.visibility === 'private'" class="tag tag-ink rec-priv">私聊</span>
          {{ ev.summary }}
          <span v-if="ev.verbatim" class="speech">「{{ ev.verbatim }}」</span>
        </span>
      </li>
      <li v-if="remainingCount > 0" key="more" class="fullrow">
        <button class="btn btn-quiet" type="button" @click="expanded = true">其余 {{ remainingCount }} 条，展开查看</button>
      </li>
    </TransitionGroup>
    <p v-else class="muted">这个时段还没有记录。</p>
  </section>
</template>

<script setup lang="ts">
/** 时段纪要：选中时段的整理正文、私聊段落与原始记录列表。
 * 纪要正文来自日内时间线（daily_chronicles）；还没有正文时直接列出该时段时间范围内的原始记录。 */
import { computed, ref, watch } from "vue";
import type { ChronicleSlot, ExperienceEvent } from "../../api/types";
import { eventKindLabel, slotLabel } from "../../constants/labels";
import { formatHHMM } from "./format";
import SourceMark from "../../components/SourceMark.vue";

/** 原始记录默认列出前面这几条，其余折叠。 */
const DEFAULT_VISIBLE_RECORDS = 8;

const props = defineProps<{
  /** 选中的时段 key（morning/afternoon/evening/late_night）。 */
  slotKey: string;
  /** 这个时段的纪要；还没有时为 null。 */
  chronicle: ChronicleSlot | null;
  /** 这个时段时间范围内的原始事件（按发生时间升序）。 */
  events: ExperienceEvent[];
  /** 纪要 source_event_ids 里对上了这一天原始事件的那些（用于按来源数条数）。 */
  matchedEvents: ExperienceEvent[];
  /** source_event_ids 里没取到原始事件条目的条数。 */
  missingCount: number;
  /** 这个时段是不是当前正在进行中的时段（查看今天且等于 current_slot）。 */
  inProgress: boolean;
  /** 查看的是不是今天；看别的日子时标题不写“今天”。 */
  isToday: boolean;
  /** 整理操作进行中，操作按钮禁用。 */
  acting: boolean;
}>();

const emit = defineEmits<{ synthesize: [forceSeal: boolean] }>();

const expanded = ref<boolean>(false);

// 换时段后回到折叠状态，避免上一时段的展开状态串到这里。
watch(
  () => props.slotKey,
  () => {
    expanded.value = false;
  },
);

const sealed = computed<boolean>(() => props.chronicle?.status === "sealed");

const hasDigestBody = computed<boolean>(() => (props.chronicle?.body ?? "").length > 0);

/** 标题：查看今天时是“今天下午”，看别的日子时去掉“今天”。 */
const headingText = computed<string>(() =>
  props.isToday ? slotLabel(props.slotKey) : slotLabel(props.slotKey).replace(/^今天/, ""),
);

/** 这个时段里有、但还没被整理进纪要的原始记录。 */
const hasUndigested = computed<boolean>(() => props.events.length > props.matchedEvents.length);

/** 操作按钮只在有事可做时出现：未封存且有记录时可以“现在整理”；
 * 已封存的时段后来又进了新记录时也再给一次“现在整理”，其余情况整理了也不会变。 */
const showActions = computed<boolean>(() => (!sealed.value && props.events.length > 0) || hasUndigested.value);

const sourceTotal = computed<number>(() => props.chronicle?.source_event_ids.length ?? 0);

/** 对上的记录按端分组数条数，条数多的排前面。 */
const matchedSourceCounts = computed<Array<{ branchId: string; count: number }>>(() => {
  const counts = new Map<string, number>();
  for (const ev of props.matchedEvents) {
    counts.set(ev.branch_id, (counts.get(ev.branch_id) ?? 0) + 1);
  }
  return [...counts.entries()]
    .map(([branchId, count]) => ({ branchId, count }))
    .sort((a, b) => b.count - a.count);
});

const privateEvents = computed<ExperienceEvent[]>(() => props.events.filter((ev) => ev.visibility === "private"));

const privateSummaryText = computed<string>(() => privateEvents.value.map((ev) => ev.summary).join("；"));

const visibleEvents = computed<ExperienceEvent[]>(() => {
  if (expanded.value) return props.events;
  return props.events.slice(0, DEFAULT_VISIBLE_RECORDS);
});

const remainingCount = computed<number>(() => {
  if (expanded.value) return 0;
  return Math.max(0, props.events.length - DEFAULT_VISIBLE_RECORDS);
});
</script>

<style scoped>
.digest {
  margin-top: 18px;
  background: var(--white);
  border: 1px solid var(--rule);
  border-radius: var(--radius-lg);
  padding: 16px 20px 8px;
}

.digest-h {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 2px 12px;
}

.digest-h h2 {
  font-size: 18px;
  font-weight: 650;
  margin: 0;
}

.meta {
  font-size: 13px;
  color: var(--ink2);
}

.meta b {
  font-weight: 400;
  color: var(--ink);
}

.hacts {
  margin-left: auto;
  display: flex;
  gap: 2px;
}

.srcs {
  margin: 4px 0 0;
  font-size: var(--font-size-sm);
  color: var(--ink2);
  display: flex;
  flex-wrap: wrap;
  gap: 2px 5px;
  align-items: center;
}

.srcpair {
  display: inline-flex;
  align-items: center;
  gap: 2px;
}

.text {
  margin: 10px 0 0;
  max-width: 680px;
}

.priv {
  margin-top: 12px;
  padding: 8px 14px;
  background: var(--white);
  border: 1px solid var(--rule);
  border-left: 5px solid var(--ink);
  border-radius: 0 8px 8px 0;
  display: flex;
  flex-wrap: wrap;
  gap: 4px 10px;
  align-items: baseline;
  max-width: 680px;
  font-size: 14px;
}

.priv .note {
  color: var(--ink2);
  font-size: 13px;
}

.rec {
  position: relative;
  margin: 14px 0 0;
  padding: 0;
  list-style: none;
  border-top: 1px solid var(--rule);
  max-width: 680px;
}

.rec li {
  display: grid;
  grid-template-columns: 44px 26px 68px minmax(0, 1fr);
  gap: 0 8px;
  /* 左右各多铺 6px 再用负外边距收回来：悬停底色比文字宽一点，文字位置不动。 */
  padding: 7px 6px;
  margin: 0 -6px;
  border-bottom: 1px solid var(--rule);
  border-radius: var(--radius);
  font-size: 14px;
  line-height: 1.6;
  align-items: baseline;
  transition: background-color var(--dur-1) var(--ease-std);
}

.rec li:hover {
  background: var(--soft);
}

.rec li.fullrow {
  display: block;
  border-bottom: 0;
}

.rec time {
  color: var(--ink2);
}

.rec .txt {
  min-width: 0;
  overflow-wrap: anywhere;
}

.rec .speech {
  display: block;
  font-size: 16.5px;
}

.rec-priv {
  margin-right: 6px;
}
</style>
