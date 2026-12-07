<template>
  <div class="cal-layout">
    <div class="cal-main">
      <div class="panel cal-box">
        <div class="cal-head">
          <div class="row">
            <button class="btn btn-quiet" type="button" @click="shiftMonth(-1)">‹ 上个月</button>
            <SpringSwap axis="x" :direction="monthDir" :distance="18" inline>
              <b :key="monthKey" class="cal-title">{{ monthTitle }}</b>
            </SpringSwap>
            <button class="btn btn-quiet" type="button" @click="shiftMonth(1)">下个月 ›</button>
            <button v-if="!isCurrentMonth" class="btn btn-quiet" type="button" @click="goCurrentMonth">回到本月</button>
          </div>
          <div class="cal-toggles">
            <label class="toggle-cancelled">
              <input v-model="showSightings" type="checkbox" />
              <span>显示外界节点</span>
            </label>
            <label class="toggle-cancelled">
              <input v-model="showCancelled" type="checkbox" />
              <span>显示已取消</span>
            </label>
          </div>
        </div>

        <div class="cal-weekdays">
          <span v-for="w in WEEK_HEADERS" :key="w" class="cal-wh">{{ w }}</span>
        </div>

        <!-- 翻月时用无阻塞弹簧横向推进，连续狂点上个月/下个月可直接打断。
             点击任意一天直接进入那一天的按日视图；悬停时右侧同步预览当日安排。 -->
        <SpringSwap axis="x" :direction="monthDir" :distance="32">
          <div :key="monthKey" class="cal-grid" @pointerleave="hoverDay = ''">
            <div
              v-for="cell in calendarCells"
              :key="cell.dayKey"
              class="cal-cell"
              :class="{
                'is-other': !cell.inMonth,
                'is-today': cell.dayKey === currentDay,
                'is-selected': cell.dayKey === previewDay,
              }"
              :title="`点击进入 ${formatDayLabel(cell.dayKey)} 的按日视图`"
              @pointerenter="hoverDay = cell.dayKey"
              @click="emit('open-day-view', cell.dayKey)"
            >
              <div class="cell-head">
                <span class="cell-num">{{ cell.dayNum }}</span>
                <span class="cell-go" aria-hidden="true">›</span>
              </div>

              <div class="cell-items">
                <div
                  v-for="occ in cell.visibleItems"
                  :key="`${occ.item_id}-${occ.original_date}-${occ.date_key}`"
                  class="cal-chip"
                  :class="{
                    'is-live': occ.category === 'live' && occ.status === 'planned',
                    'is-tentative': occ.certainty === 'tentative' && occ.status === 'planned',
                    'is-done': occ.status === 'done',
                    'is-cancelled': occ.status === 'cancelled',
                  }"
                  :title="`${occ.time_label} ${occ.title}`"
                >
                  <span class="chip-time">{{ shortTime(occ) }}</span>
                  <span class="chip-text">{{ occ.is_recurring ? "↻ " : "" }}{{ occ.title }}</span>
                </div>
                <div
                  v-for="s in cell.visibleSightings"
                  :key="`s-${s.id}`"
                  class="cal-chip is-sighting"
                  :class="{ 'is-rumor': s.epistemic === 'rumor' }"
                  :title="`[${sightingScopeLabel(s.scope_type)} · 非本人排期] ${s.title}`"
                >
                  <span class="chip-time">{{ s.scope_type === "peer" ? "群友" : "外界" }}</span>
                  <span class="chip-text">{{ s.title }}</span>
                </div>
                <div v-if="cell.extraCount > 0" class="chip-more">+{{ cell.extraCount }} 项</div>
              </div>
            </div>
          </div>
        </SpringSwap>
      </div>

      <!-- 底部：全部定期与远期规划母规则列表，便于统一查看、启停或编辑 -->
      <div class="panel rules-panel">
        <div class="rules-head">
          <div>
            <h3 class="panel-title">定期规划与重要预告规则 <span class="cnt">{{ recurringOrPinned.length }}</span></h3>
            <p class="hint">修改这里的规则会影响所有未单独覆写的未来日期；如需只改某一天，请在日历里点那一天选“仅调这一次”。</p>
          </div>
          <button class="btn" type="button" @click="emit('create', selectedDay)">+ 新建规律</button>
        </div>

        <p v-if="recurringOrPinned.length === 0" class="muted empty-rule">
          还没有定期重复或勾选远期预告的规划。点击“+ 新增规划”并在重复规律中选择每天 / 每周 / 每月即可。
        </p>

        <TransitionGroup v-else name="list" tag="ul" class="rule-list">
          <li v-for="item in recurringOrPinned" :key="item.id" class="rule-row">
            <div class="rule-info">
              <div class="rule-title">
                <b>{{ item.title }}</b>
                <span class="pill">{{ scheduleCategoryLabel(item.category) }}</span>
                <span class="pill">{{ scheduleRecurrenceSummary(item) }}</span>
                <span class="pill">{{ item.time_label }}</span>
                <span v-if="item.pin_preview" class="pill pill-amber">远期预告</span>
                <span v-if="item.visibility !== 'public'" class="pill">{{ visibilityLabel(item.visibility) }}</span>
                <span v-if="item.status !== 'planned'" class="pill">{{ scheduleStatusLabel(item.status) }}</span>
              </div>
              <div class="hint">自 {{ item.start_date }} 起{{ item.notes ? ` · ${item.notes}` : "" }}</div>
            </div>
            <button class="btn btn-quiet" type="button" @click="emit('edit-item', item.id)">编辑</button>
          </li>
        </TransitionGroup>
      </div>
    </div>

    <aside class="cal-aside">
      <ScheduleDayPanel
        :day-key="previewDay"
        :heading="selectedDayHeading"
        :subtitle="selectedDaySubtitle"
        :occurrences="selectedDayOccurrences"
        :sightings="selectedDaySightings"
        :busy="busy"
        @create="(d) => emit('create', d)"
        @edit-item="(id) => emit('edit-item', id)"
        @adjust-once="(occ) => emit('adjust-once', occ)"
        @mark-done="(occ) => emit('mark-done', occ)"
        @cancel-once="(occ) => emit('cancel-once', occ)"
      />
      <div class="panel aside-jump">
        <button class="btn" type="button" @click="emit('open-day-view', previewDay)">
          进入 {{ formatDayLabel(previewDay) }} 的按日视图
        </button>
      </div>
    </aside>
  </div>
</template>

<script setup lang="ts">
/** 月历规划视图：标准 7 列日历格（周一至周日）+ 右侧选中日详情面板 + 底部定期规律列表。 */
import { computed, ref } from "vue";
import type { ScheduleItem, ScheduleOccurrence, TopicSeed } from "../../api/types";
import {
  scheduleCategoryLabel,
  scheduleRecurrenceSummary,
  scheduleStatusLabel,
  sightingScopeLabel,
  visibilityLabel,
} from "../../constants/labels";
import { formatDayLabel, formatWeekday, shiftDayKey } from "./format";
import ScheduleDayPanel from "./ScheduleDayPanel.vue";
import SpringSwap from "../../components/SpringSwap.vue";

const WEEK_HEADERS = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"];

const props = defineProps<{
  /** 当前展示月份（YYYY-MM）。 */
  monthKey: string;
  currentDay: string;
  selectedDay: string;
  items: ScheduleItem[];
  occurrences: ScheduleOccurrence[];
  sightings?: TopicSeed[];
  busy?: boolean;
}>();

const emit = defineEmits<{
  "change-month": [monthKey: string];
  "select-day": [dayKey: string];
  "open-day-view": [dayKey: string];
  create: [dayKey: string];
  "edit-item": [itemId: number];
  "adjust-once": [occurrence: ScheduleOccurrence];
  "mark-done": [occurrence: ScheduleOccurrence];
  "cancel-once": [occurrence: ScheduleOccurrence];
}>();

const showCancelled = ref(false);
const showSightings = ref(true);
/** 翻月滑动方向：下个月为 1，上个月为 -1。 */
const monthDir = ref<1 | -1>(1);
/** 鼠标悬停在月历格子上时右侧联动预览那一天；离开月历网格回到当前选中日。 */
const hoverDay = ref("");
const previewDay = computed(() => hoverDay.value || props.selectedDay);

const monthParts = computed(() => {
  const m = /^(\d{4})-(\d{2})$/.exec(props.monthKey);
  if (!m) {
    const now = new Date();
    return { year: now.getFullYear(), month: now.getMonth() + 1 };
  }
  return { year: Number(m[1]), month: Number(m[2]) };
});

const monthTitle = computed(() => `${monthParts.value.year} 年 ${monthParts.value.month} 月`);

const isCurrentMonth = computed(() => props.currentDay.slice(0, 7) === props.monthKey);

function shiftMonth(delta: number): void {
  monthDir.value = delta > 0 ? 1 : -1;
  const { year, month } = monthParts.value;
  const d = new Date(Date.UTC(year, month - 1 + delta, 1));
  const nextKey = `${d.getUTCFullYear()}-${String(d.getUTCMonth() + 1).padStart(2, "0")}`;
  emit("change-month", nextKey);
}

function goCurrentMonth(): void {
  if (!props.currentDay) return;
  const targetMonth = props.currentDay.slice(0, 7);
  monthDir.value = targetMonth >= props.monthKey ? 1 : -1;
  emit("change-month", targetMonth);
  emit("select-day", props.currentDay);
}

const occsByDate = computed(() => {
  const map = new Map<string, ScheduleOccurrence[]>();
  for (const occ of props.occurrences) {
    if (!showCancelled.value && occ.status === "cancelled") continue;
    const arr = map.get(occ.date_key) ?? [];
    arr.push(occ);
    map.set(occ.date_key, arr);
  }
  return map;
});

const sightingsByDate = computed(() => {
  const map = new Map<string, TopicSeed[]>();
  if (!showSightings.value) return map;
  for (const s of props.sightings ?? []) {
    if (!s.event_date) continue;
    const start = s.event_date;
    const end = s.event_end_date && s.event_end_date >= start ? s.event_end_date : start;
    // 多日活动最多展开 14 天到月历格内，避免跨季条目刷屏整页
    let cur = start;
    for (let step = 0; step < 14 && cur <= end; step += 1) {
      const arr = map.get(cur) ?? [];
      arr.push(s);
      map.set(cur, arr);
      cur = shiftDayKey(cur, 1);
    }
  }
  return map;
});

interface CalendarCell {
  dayKey: string;
  dayNum: number;
  inMonth: boolean;
  visibleItems: ScheduleOccurrence[];
  visibleSightings: TopicSeed[];
  extraCount: number;
}

const calendarCells = computed<CalendarCell[]>(() => {
  const { year, month } = monthParts.value;
  const firstOfMonth = `${year}-${String(month).padStart(2, "0")}-01`;
  const firstDate = new Date(Date.UTC(year, month - 1, 1));
  // ISO 周一=0 .. 周日=6 的前置补位天数
  const leadDays = (firstDate.getUTCDay() + 6) % 7;
  const gridStart = shiftDayKey(firstOfMonth, -leadDays);

  const cells: CalendarCell[] = [];
  for (let i = 0; i < 42; i += 1) {
    const dayKey = shiftDayKey(gridStart, i);
    const items = occsByDate.value.get(dayKey) ?? [];
    const sItems = sightingsByDate.value.get(dayKey) ?? [];
    const visOcc = items.slice(0, 3);
    const remainSlots = Math.max(0, 3 - visOcc.length);
    const visSightings = sItems.slice(0, Math.max(remainSlots, visOcc.length < 3 ? 2 : 1));
    const totalCount = items.length + sItems.length;
    cells.push({
      dayKey,
      dayNum: Number(dayKey.slice(8, 10)),
      inMonth: dayKey.slice(0, 7) === props.monthKey,
      visibleItems: visOcc,
      visibleSightings: visSightings,
      extraCount: Math.max(0, totalCount - visOcc.length - visSightings.length),
    });
  }
  return cells;
});

const selectedDayOccurrences = computed(() => {
  const all = props.occurrences.filter((o) => o.date_key === previewDay.value);
  return showCancelled.value ? all : all.filter((o) => o.status !== "cancelled");
});

const selectedDaySightings = computed(() => {
  const day = previewDay.value;
  if (!day) return [];
  return (props.sightings ?? []).filter((s) => {
    if (!s.event_date) return false;
    const end = s.event_end_date && s.event_end_date >= s.event_date ? s.event_end_date : s.event_date;
    return s.event_date <= day && day <= end;
  });
});

const selectedDayHeading = computed(() => `${formatDayLabel(previewDay.value)} ${formatWeekday(previewDay.value)}`);
const selectedDaySubtitle = computed(() => {
  if (previewDay.value === props.currentDay) return "今天 · 点击日历任意一天进入按日视图";
  if (previewDay.value > props.currentDay) return "未来日期 · 点击日历格子可直接进入按日划时段";
  return "过去日期 · 点击日历格子可回顾当日时间线";
});

const recurringOrPinned = computed(() =>
  props.items.filter((it) => it.recurrence !== "none" || it.pin_preview),
);

function shortTime(occ: ScheduleOccurrence): string {
  if (occ.time_mode === "exact" && occ.start_time) return occ.start_time;
  return occ.time_label;
}
</script>

<style scoped>
.cal-layout {
  display: grid;
  grid-template-columns: minmax(0, 1fr) 340px;
  gap: 16px;
  align-items: start;
}

.cal-main {
  display: flex;
  flex-direction: column;
  gap: 16px;
  min-width: 0;
}

.cal-aside {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.cal-box {
  padding: 16px;
}

.cal-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 12px;
  flex-wrap: wrap;
}

.cal-title {
  font-size: 17px;
  min-width: 112px;
  text-align: center;
}

.cal-toggles {
  display: inline-flex;
  align-items: center;
  gap: 14px;
  flex-wrap: wrap;
}

.toggle-cancelled {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: var(--font-size-sm);
  color: var(--ink2);
  cursor: pointer;
}

.cal-weekdays {
  display: grid;
  grid-template-columns: repeat(7, minmax(0, 1fr));
  border-bottom: 1px solid var(--rule);
  padding-bottom: 6px;
  margin-bottom: 6px;
}

.cal-wh {
  text-align: center;
  font-size: var(--font-size-xs);
  color: var(--ink2);
  font-weight: 500;
}

.cal-grid {
  display: grid;
  grid-template-columns: repeat(7, minmax(0, 1fr));
  gap: 6px;
}

.cal-cell {
  min-height: 98px;
  padding: 6px;
  border-radius: var(--radius);
  border: 1px solid var(--rule);
  background: var(--white);
  display: flex;
  flex-direction: column;
  gap: 4px;
  cursor: pointer;
  transition:
    border-color var(--dur-1) var(--ease-std),
    background-color var(--dur-1) var(--ease-std),
    box-shadow var(--dur-2) var(--ease-std),
    transform var(--dur-2) var(--ease-spring);
}

.cal-cell:hover {
  background: var(--row-hover);
  border-color: var(--ink2);
  transform: translateY(-2px);
  box-shadow: var(--shadow-1);
}

.cal-cell:active {
  transform: translateY(0);
}

.cal-cell.is-other {
  background: var(--paper);
  opacity: 0.62;
}

.cal-cell.is-selected {
  border-color: var(--ink);
  box-shadow: inset 0 0 0 1px var(--ink);
}

.cell-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
}

.cell-num {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  min-width: 22px;
  height: 22px;
  padding: 0 5px;
  border-radius: 999px;
  font-size: var(--font-size-xs);
  font-weight: 600;
  color: var(--ink);
}

.cal-cell.is-today .cell-num {
  background: var(--red);
  color: var(--white);
}

.cell-go {
  font-size: 14px;
  line-height: 1;
  color: var(--ink2);
  opacity: 0;
  transform: translateX(-4px);
  transition:
    opacity var(--dur-1) var(--ease-std),
    transform var(--dur-2) var(--ease-out),
    color var(--dur-1) var(--ease-std);
}

.cal-cell:hover .cell-go,
.cal-cell.is-selected .cell-go {
  opacity: 1;
  transform: translateX(0);
  color: var(--red);
}

.cell-add:hover {
  background: var(--soft);
  color: var(--ink);
}

.cell-items {
  display: flex;
  flex-direction: column;
  gap: 3px;
  min-width: 0;
}

.cal-chip {
  display: flex;
  align-items: baseline;
  gap: 4px;
  padding: 1px 5px;
  border-radius: 4px;
  border: 1px solid var(--rule);
  background: var(--paper);
  font-size: 11.5px;
  line-height: 1.45;
  color: var(--ink);
  overflow: hidden;
  white-space: nowrap;
}

.cal-chip.is-live {
  background: var(--ink);
  border-color: var(--ink);
  color: var(--on-ink);
}

.cal-chip.is-live .chip-time {
  color: var(--on-ink-muted);
}

.cal-chip.is-tentative {
  border-style: dashed;
  background: var(--amber-soft);
  border-color: var(--amber-rule);
  color: var(--amber);
}

.cal-chip.is-done {
  opacity: 0.6;
}

.cal-chip.is-cancelled {
  opacity: 0.5;
  text-decoration: line-through;
}

.cal-chip.is-sighting {
  background: var(--amber-soft);
  border-color: var(--amber-rule);
  color: var(--amber);
}

.cal-chip.is-sighting .chip-time {
  color: var(--amber);
  font-weight: 600;
}

.cal-chip.is-sighting.is-rumor {
  border-style: dashed;
}

.chip-time {
  flex: none;
  font-size: 10.5px;
  color: var(--ink2);
}

.chip-text {
  overflow: hidden;
  text-overflow: ellipsis;
}

.chip-more {
  font-size: 11px;
  color: var(--ink2);
  padding-left: 4px;
}

.rules-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 10px;
}

.rules-head > div {
  min-width: 0;
  flex: 1;
}

.rules-head .hint {
  margin: 4px 0 0;
}

.cnt {
  margin-left: 6px;
  color: var(--ink2);
  font-weight: 500;
}

.empty-rule {
  margin: 0;
}

.rule-list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.rule-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 10px 12px;
  border-radius: var(--radius);
  border: 1px solid var(--rule);
  background: var(--paper);
}

.rule-row > div {
  min-width: 0;
  flex: 1;
}

.rule-title {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
}

.pill {
  padding: 1px 7px;
  border-radius: 999px;
  border: 1px solid var(--rule);
  background: var(--white);
  color: var(--ink2);
  font-size: 12px;
}

.pill-amber {
  background: var(--amber-soft);
  border-color: var(--amber-rule);
  color: var(--amber);
}

.aside-jump {
  display: flex;
  justify-content: center;
}

@media (max-width: 1020px) {
  .cal-layout {
    grid-template-columns: 1fr;
  }
}
</style>
