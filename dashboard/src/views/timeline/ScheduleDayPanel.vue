<template>
  <section class="panel sched-panel">
    <div class="sched-head">
      <div>
        <h3 class="panel-title">
          {{ heading }}
          <span v-if="activeCount > 0" class="cnt">{{ activeCount }}</span>
        </h3>
        <p v-if="subtitle" class="muted sub">{{ subtitle }}</p>
      </div>
      <button class="btn btn-ink" type="button" :disabled="busy" @click="emit('create', dayKey)">
        + 新增规划
      </button>
    </div>

    <div v-if="occurrences.length === 0" class="empty-box">
      <p class="muted">这一天暂未排定具体日程或任务。</p>
      <p class="hint">未录入日程时，麦麦会明确知道这段时间尚未定档，不会自行许诺开播时间或活动。</p>
    </div>

    <TransitionGroup v-else name="list" tag="ul" class="occ-list">
      <li
        v-for="occ in occurrences"
        :key="`${occ.item_id}-${occ.original_date}-${occ.date_key}`"
        class="occ-card"
        :class="{
          'is-done': occ.status === 'done',
          'is-cancelled': occ.status === 'cancelled',
          'is-tentative': occ.certainty === 'tentative' && occ.status === 'planned',
        }"
      >
        <div class="occ-top">
          <span class="occ-time">{{ occ.time_label }}</span>
          <span class="pill">{{ scheduleCategoryLabel(occ.category) }}</span>
          <span class="pill" :class="{ 'pill-amber': occ.certainty === 'tentative' }">
            {{ scheduleCertaintyLabel(occ.certainty) }}
          </span>
          <span v-if="occ.visibility !== 'public'" class="pill pill-priv">
            {{ visibilityLabel(occ.visibility) }}
          </span>
          <span v-if="occ.is_recurring" class="pill">↻ {{ scheduleRecurrenceLabel(occ.recurrence) }}</span>
          <span v-if="occ.has_exception" class="pill pill-amber">单次已调</span>
          <span v-if="occ.pin_preview" class="pill">远期预告</span>
          <span v-if="occ.status !== 'planned'" class="pill" :class="{ 'pill-red': occ.status === 'cancelled' }">
            {{ scheduleStatusLabel(occ.status) }}
          </span>
        </div>

        <div class="occ-title">{{ occ.title }}</div>
        <p v-if="occ.notes" class="occ-notes">{{ occ.notes }}</p>
        <p v-if="occ.original_date !== occ.date_key" class="hint occ-moved">
          由 {{ occ.original_date }} 临时改期至此日
        </p>

        <div class="occ-actions">
          <button
            v-if="occ.status === 'planned'"
            class="btn btn-quiet"
            type="button"
            :disabled="busy"
            @click="emit('mark-done', occ)"
          >
            标为完成
          </button>
          <button
            v-if="occ.is_recurring"
            class="btn btn-quiet"
            type="button"
            :disabled="busy"
            @click="emit('adjust-once', occ)"
          >
            仅调这一次
          </button>
          <button class="btn btn-quiet" type="button" :disabled="busy" @click="emit('edit-item', occ.item_id)">
            {{ occ.is_recurring ? "改整条规律" : "编辑" }}
          </button>
          <button
            v-if="occ.status === 'planned' && !occ.is_recurring"
            class="btn btn-quiet"
            type="button"
            :disabled="busy"
            @click="emit('cancel-once', occ)"
          >
            取消
          </button>
          <button
            v-else-if="occ.status === 'planned' && occ.is_recurring"
            class="btn btn-quiet"
            type="button"
            :disabled="busy"
            @click="emit('cancel-once', occ)"
          >
            跳过这次
          </button>
        </div>
      </li>
    </TransitionGroup>
  </section>
</template>

<script setup lang="ts">
/** 单日日程规划面板：用于日视图（今天/过去侧栏、未来日期主区）与月历选中日详情。 */
import { computed } from "vue";
import type { ScheduleOccurrence } from "../../api/types";
import {
  scheduleCategoryLabel,
  scheduleCertaintyLabel,
  scheduleRecurrenceLabel,
  scheduleStatusLabel,
  visibilityLabel,
} from "../../constants/labels";

const props = defineProps<{
  dayKey: string;
  heading: string;
  subtitle?: string;
  occurrences: ScheduleOccurrence[];
  busy?: boolean;
}>();

const emit = defineEmits<{
  create: [dayKey: string];
  "edit-item": [itemId: number];
  "adjust-once": [occurrence: ScheduleOccurrence];
  "mark-done": [occurrence: ScheduleOccurrence];
  "cancel-once": [occurrence: ScheduleOccurrence];
}>();

const activeCount = computed(() => props.occurrences.filter((o) => o.status === "planned").length);
</script>

<style scoped>
.sched-panel {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.sched-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 10px;
}

/* 标题与副标题列可换行收缩，绝不把右侧的“+ 新增规划”按钮压扁。 */
.sched-head > div {
  min-width: 0;
  flex: 1;
}

.sub {
  margin: 2px 0 0;
  font-size: var(--font-size-xs);
}

.cnt {
  margin-left: 6px;
  color: var(--teal);
  font-family: var(--font-display);
  font-size: 18px;
  font-weight: 600;
}

.empty-box {
  padding: 12px 14px;
  border-radius: var(--radius);
  border: 1px dashed var(--rule);
  background: var(--paper);
}

.empty-box p {
  margin: 0;
}

.empty-box .hint {
  margin-top: 4px;
}

.occ-list {
  position: relative;
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.occ-card {
  position: relative;
  padding: 10px 12px 10px 14px;
  border-radius: var(--radius);
  border: 1px solid var(--rule);
  border-left: 3px solid var(--teal);
  background: var(--paper);
  display: flex;
  flex-direction: column;
  gap: 6px;
  /* 逐张浮上来；悬停时往右挪一点、左边青线发光，和时间图上的规划块对应起来。 */
  animation: rise-in 420ms var(--ease-out) backwards;
  transition:
    transform var(--dur-2) var(--ease-out),
    box-shadow var(--dur-2) var(--ease-std);
}

.occ-card:nth-child(2) {
  animation-delay: 50ms;
}

.occ-card:nth-child(3) {
  animation-delay: 100ms;
}

.occ-card:nth-child(n + 4) {
  animation-delay: 150ms;
}

.occ-card:hover {
  transform: translateX(2px);
  box-shadow: -3px 0 12px -4px var(--teal-glow);
}

.occ-card.is-tentative {
  border-style: dashed;
}

.occ-card.is-done {
  opacity: 0.68;
}

.occ-card.is-cancelled {
  opacity: 0.56;
}

.occ-card.is-cancelled .occ-title {
  text-decoration: line-through;
}

.occ-top {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
  font-size: var(--font-size-xs);
}

.occ-time {
  font-weight: 500;
  color: var(--teal);
  font-family: var(--font-mono);
  font-variant-numeric: tabular-nums;
}

.pill {
  padding: 1px 7px;
  border-radius: 999px;
  border: 1px solid var(--rule);
  background: var(--white);
  color: var(--ink2);
  font-size: 12px;
  line-height: 1.5;
}

.pill-amber {
  background: var(--amber-soft);
  border-color: var(--amber-rule);
  color: var(--amber);
}

.pill-red {
  background: var(--red-soft);
  border-color: var(--red-rule);
  color: var(--red);
}

.pill-priv {
  background: var(--ink);
  border-color: var(--ink);
  color: var(--on-ink);
}

.occ-title {
  font-weight: 600;
  color: var(--ink);
  line-height: 1.45;
}

.occ-notes {
  margin: 0;
  font-size: var(--font-size-sm);
  color: var(--ink2);
  white-space: pre-wrap;
}

.occ-moved {
  margin: 0;
}

.occ-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
  margin-top: 2px;
}

.occ-actions .btn {
  padding: 2px 8px;
  font-size: var(--font-size-xs);
}
</style>
