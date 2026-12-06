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

    <ul v-else class="occ-list">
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
    </ul>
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
  gap: 12px;
}

.sub {
  margin: 2px 0 0;
  font-size: var(--font-size-xs);
}

.cnt {
  margin-left: 6px;
  color: var(--ink2);
  font-weight: 500;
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
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.occ-card {
  padding: 10px 12px;
  border-radius: var(--radius);
  border: 1px solid var(--rule);
  background: var(--paper);
  display: flex;
  flex-direction: column;
  gap: 6px;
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
  font-weight: 600;
  color: var(--ink);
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
