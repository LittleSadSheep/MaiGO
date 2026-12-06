<template>
  <div class="page">
    <div class="page-head">
      <div>
        <h1>日程</h1>
        <p>过去看各端经历回顾，今天看实时动态与当日安排，未来可随时规划单次或定期日程（未排定的档期麦麦不会乱定档）。</p>
      </div>
      <div class="page-head-right">
        <div class="seg" role="group" aria-label="视图模式">
          <button type="button" :class="{ on: displayMode === 'day' }" @click="setDisplayMode('day')">按日</button>
          <button type="button" :class="{ on: displayMode === 'calendar' }" @click="setDisplayMode('calendar')">月历</button>
        </div>

        <template v-if="displayMode === 'day'">
          <div class="days">
            <!-- 日期文字按点击方向换：点了后一天，旧的往左走、新的从右边来。 -->
            <button class="btn btn-quiet" type="button" @click="shiftDay(-1)">
              <Transition :name="daySwap" mode="out-in">
                <span :key="formatDayLabel(shiftDayKey(selectedDay, -1))" class="day-label">{{
                  formatDayLabel(shiftDayKey(selectedDay, -1))
                }}</span>
              </Transition>
            </button>
            <Transition :name="daySwap" mode="out-in">
              <b :key="selectedDay" class="day-now">{{ formatDayLabel(selectedDay) }}</b>
            </Transition>
            <button class="btn btn-quiet" type="button" @click="shiftDay(1)">
              <Transition :name="daySwap" mode="out-in">
                <span :key="formatDayLabel(shiftDayKey(selectedDay, 1))" class="day-label">{{
                  formatDayLabel(shiftDayKey(selectedDay, 1))
                }}</span>
              </Transition>
            </button>
            <button v-if="!isViewingToday" class="btn btn-quiet" type="button" @click="goToday">回到今天</button>
          </div>
          <div v-if="isViewingToday" class="seg">
            <button type="button" :class="{ on: viewMode === 'day' }" @click="viewMode = 'day'">全天</button>
            <button type="button" :class="{ on: viewMode === 'hour' }" @click="viewMode = 'hour'">最近 1 小时</button>
          </div>
        </template>

        <button class="btn btn-ink" type="button" @click="openCreateDialog(selectedDay)">+ 新增规划</button>
        <button v-if="displayMode === 'day' && !isViewingFuture" class="btn" type="button" @click="exportVisible = true">
          导出记录
        </button>
      </div>
    </div>

    <!-- 页面自己的状态条（不归顶栏）：排在标题下面，日期加星期；查看今天时补封存倒计时和各端在线灯 -->
    <div v-if="timeline && displayMode === 'day'" class="status-bar">
      <span class="status-title">{{ formatDayLabel(selectedDay) }} {{ formatWeekday(selectedDay) }}</span>
      <template v-if="isViewingToday">
        <span>{{ statusCountdownText }}</span>
        <span class="status-lights">
          <span v-for="light in statusBranches" :key="light.branchId" class="status-light-item">
            <i class="light" :class="{ off: !light.online }"></i>{{ light.name }}
          </span>
        </span>
      </template>
      <template v-else-if="isViewingFuture">
        <span>未来日程 · 录入后会按可见范围自动同步给麦麦，未排定的时间麦麦会如实说还没定好</span>
      </template>
    </div>

    <div v-if="loadError" class="load-error">
      <span>没能取到日程数据：{{ loadError }}</span>
      <button class="btn" type="button" @click="reloadAll">重试</button>
    </div>

    <!-- 月历模式：标准 7 列日历 + 右侧选中日详情 + 定期规律一览 -->
    <ScheduleCalendarView
      v-else-if="displayMode === 'calendar' && scheduleData"
      :month-key="calendarMonth"
      :current-day="scheduleData.current_day"
      :selected-day="selectedDay || scheduleData.current_day"
      :items="scheduleData.items"
      :occurrences="scheduleData.occurrences"
      :busy="schedBusy"
      @change-month="onCalendarMonthChange"
      @select-day="onCalendarSelectDay"
      @open-day-view="openDayFromCalendar"
      @create="openCreateDialog"
      @edit-item="openEditDialog"
      @adjust-once="openExceptionDialog"
      @mark-done="markOccurrenceDone"
      @cancel-once="cancelOccurrence"
    />

    <!-- 读取中先摆和内容同形的灰块，数据回来时整块淡入替换掉。 -->
    <Transition v-else name="fade">
      <div v-if="!timeline" key="loading" class="loading" aria-hidden="true">
        <div class="skeleton sk-status"></div>
        <div class="body-grid">
          <div class="main-col">
            <div class="skeleton sk-chart"></div>
            <div class="skeleton sk-digest"></div>
          </div>
          <div class="aside-col">
            <div class="skeleton sk-panel"></div>
            <div class="skeleton sk-panel"></div>
          </div>
        </div>
      </div>
      <div v-else key="body" class="loaded">
        <p v-if="!isViewingFuture && hiddenEventCount > 0" class="hint total-note">
          这一天共 {{ timeline.events_total }} 条记录，图上只画了最新的 {{ timeline.events.length }} 条。
        </p>

        <div class="body-grid">
          <div class="main-col">
            <!-- 查看未来日期时：不再画空时间图，直接展开当日规划工作区 -->
            <template v-if="isViewingFuture">
              <ScheduleDayPanel
                :day-key="selectedDay"
                :heading="`${formatDayLabel(selectedDay)} 未来规划`"
                subtitle="这里展示这一天的一次性安排与命中的定期规律；可随时新增、改期或单次跳过。"
                :occurrences="dayScheduleOccurrences"
                :busy="schedBusy"
                @create="openCreateDialog"
                @edit-item="openEditDialog"
                @adjust-once="openExceptionDialog"
                @mark-done="markOccurrenceDone"
                @cancel-once="cancelOccurrence"
              />
              <div class="future-cal-bar">
                <button class="btn" type="button" @click="setDisplayMode('calendar')">打开月历查看整月排期</button>
              </div>
            </template>

            <template v-else>
              <BranchChart
                :lanes="lanes"
                :slots="slotBlocks"
                :view-start-ms="viewWindow.startMs"
                :view-end-ms="viewWindow.endMs"
                :is-full-day="viewMode === 'day'"
                :now-ms="chartNowMs"
                :selected-slot-key="selectedSlot"
                :axis-corner-label="axisCornerLabel"
                :is-today="isViewingToday"
                @select-slot="onSelectSlot"
              />
              <section>
                <!-- 换时段时整块纪要换一次，方向跟着点击走：点了右边的时段，新内容从右边进来。 -->
                <Transition :name="digestSwap" mode="out-in">
                  <SlotDigest
                    :key="selectedSlot"
                    :slot-key="selectedSlot"
                    :chronicle="selectedChronicle"
                    :events="selectedEventsAsc"
                    :matched-events="matchedEvents"
                    :missing-count="missingCount"
                    :in-progress="selectedInProgress"
                    :is-today="isViewingToday"
                    :acting="synthRunning"
                    @synthesize="doSynthesize"
                  />
                </Transition>
              </section>
            </template>
          </div>
          <aside class="aside-col">
            <ScheduleDayPanel
              v-if="!isViewingFuture"
              :day-key="selectedDay"
              :heading="isViewingToday ? '今日安排' : `${formatDayLabel(selectedDay)} 安排`"
              :subtitle="isViewingToday ? '已录入排期会同步进麦麦的近期背景' : undefined"
              :occurrences="dayScheduleOccurrences"
              :busy="schedBusy"
              @create="openCreateDialog"
              @edit-item="openEditDialog"
              @adjust-once="openExceptionDialog"
              @mark-done="markOccurrenceDone"
              @cancel-once="cancelOccurrence"
            />
            <PendingPanel />
            <ArcsSummary :arcs="timeline.arcs" />
          </aside>
        </div>
      </div>
    </Transition>

    <ExportDialog :visible="exportVisible" :day-key="selectedDay" @close="exportVisible = false" />
    <ScheduleFormDialog
      :visible="formVisible"
      :item="editingItem"
      :default-date="formDefaultDate"
      :busy="schedBusy"
      @close="formVisible = false"
      @submit="submitScheduleForm"
      @delete="confirmDeleteEditingItem"
    />
    <ScheduleExceptionDialog
      :visible="exceptionVisible"
      :occurrence="adjustingOccurrence"
      :busy="schedBusy"
      @close="exceptionVisible = false"
      @submit="submitExceptionForm"
      @restore="restoreException"
    />
  </div>
</template>

<script setup lang="ts">
/** “日程”页：按日视图（各端时间图、时段纪要、当日安排、未来日期规划）与月历规划视图（单次/定期日程管理）。
 * 数据来自 getTimeline、getSchedule 与 listBranches；更新靠实时通知流（brief_updated / events_ingested）。 */
import { computed, onActivated, onDeactivated, onMounted, onUnmounted, ref } from "vue";
import {
  createScheduleItem,
  deleteScheduleException,
  deleteScheduleItem,
  getSchedule,
  getTimeline,
  listBranches,
  patchScheduleItem,
  triggerSynthesize,
  upsertScheduleException,
} from "../api/endpoints";
import type {
  BranchesResponse,
  ChronicleSlot,
  ExperienceEvent,
  ScheduleExceptionPutRequest,
  ScheduleItem,
  ScheduleItemCreateRequest,
  ScheduleOccurrence,
  ScheduleResponse,
  TimelineResponse,
} from "../api/types";
import { branchModeLabel, branchName } from "../constants/labels";
import { useAction } from "../composables/useAction";
import { useServerEvents } from "../composables/useServerEvents";
import BranchChart from "./timeline/BranchChart.vue";
import SlotDigest from "./timeline/SlotDigest.vue";
import PendingPanel from "./timeline/PendingPanel.vue";
import ArcsSummary from "./timeline/ArcsSummary.vue";
import ExportDialog from "./timeline/ExportDialog.vue";
import ScheduleDayPanel from "./timeline/ScheduleDayPanel.vue";
import ScheduleCalendarView from "./timeline/ScheduleCalendarView.vue";
import ScheduleFormDialog from "./timeline/ScheduleFormDialog.vue";
import ScheduleExceptionDialog from "./timeline/ScheduleExceptionDialog.vue";
import type { LaneInfo, LaneSessionBlock, SlotBlock } from "./timeline/types";
import { formatDayLabel, formatHHMM, formatWeekday, shiftDayKey } from "./timeline/format";

/** 一天最多画的原始事件条数（与后端 events_for_day 的按日过滤配套）。 */
const TIMELINE_EVENT_LIMIT = 300;

/** 时段顺序与在作息日 24 小时窗口内的小时边界，与后端 compute_day_and_slot 的划分一致
 * （上午 04–12、下午 12–18、晚上 18–23、深夜 23–04，自 04:00 起算 0/8/14/19/24 小时）。 */
const SLOT_KEYS = ["morning", "afternoon", "evening", "late_night"] as const;
const SLOT_BOUNDARY_HOURS = [0, 8, 14, 19, 24];
const SLOT_SHORT_NAMES: Record<(typeof SLOT_KEYS)[number], string> = {
  morning: "上午",
  afternoon: "下午",
  evening: "晚上",
  late_night: "深夜",
};

const timeline = ref<TimelineResponse | null>(null);
const scheduleData = ref<ScheduleResponse | null>(null);
const branches = ref<BranchesResponse | null>(null);
const loadError = ref<string>("");

const displayMode = ref<"day" | "calendar">("day");
const selectedDay = ref<string>("");
const calendarMonth = ref<string>("");
const viewMode = ref<"day" | "hour">("day");
const selectedSlot = ref<string>("afternoon");
/** 用户是否手动点过时段块；没点过时每次取数后自动选默认时段。 */
const slotTouched = ref<boolean>(false);
const exportVisible = ref<boolean>(false);
const formVisible = ref<boolean>(false);
const formDefaultDate = ref<string>("");
const editingItem = ref<ScheduleItem | null>(null);
const exceptionVisible = ref<boolean>(false);
const adjustingOccurrence = ref<ScheduleOccurrence | null>(null);
/** 日期文字的换向：点了后一天就往右换（swap-next），点了前一天往左换。 */
const daySwap = ref<"swap-next" | "swap-prev">("swap-next");
/** 纪要的换向：点的时段在当前时段的右边就往右换，在左边就往左换。 */
const digestSwap = ref<"swap-next" | "swap-prev">("swap-next");
/** 当前时刻的时间戳，取数时刷新；当前时刻线只在取数或事件到达时挪动。 */
const nowMs = ref<number>(Date.now());

// ---- 取数 ----

function monthRangeForCalendar(monthKey: string): { startDate: string; endDate: string } {
  const m = /^(\d{4})-(\d{2})$/.exec(monthKey);
  if (!m) {
    const today = selectedDay.value || new Date().toISOString().slice(0, 10);
    return { startDate: shiftDayKey(today, -7), endDate: shiftDayKey(today, 35) };
  }
  const firstOfMonth = `${m[1]}-${m[2]}-01`;
  // 覆盖 6 周 42 格（前后留余量处理首尾补位日）
  return {
    startDate: shiftDayKey(firstOfMonth, -7),
    endDate: shiftDayKey(firstOfMonth, 42),
  };
}

async function loadTimeline(): Promise<void> {
  loadError.value = "";
  nowMs.value = Date.now();
  try {
    const params: { day_key?: string; limit_events: number; events_for_day: boolean } = {
      limit_events: TIMELINE_EVENT_LIMIT,
      events_for_day: true,
    };
    if (selectedDay.value) params.day_key = selectedDay.value;
    const data = await getTimeline(params);
    timeline.value = data;
    if (!selectedDay.value) selectedDay.value = data.day_key;
    if (!calendarMonth.value) calendarMonth.value = (selectedDay.value || data.current_day).slice(0, 7);
    if (!slotTouched.value) selectedSlot.value = defaultSlotKey(data);
  } catch (error) {
    console.error("[日程] 读取时间线失败", error);
    loadError.value = error instanceof Error ? error.message : String(error);
  }
}

async function loadSchedule(): Promise<void> {
  const monthKey = calendarMonth.value || (selectedDay.value || timeline.value?.current_day || "").slice(0, 7);
  const { startDate, endDate } = monthRangeForCalendar(monthKey);
  try {
    const data = await getSchedule({ start_date: startDate, end_date: endDate, include_cancelled: true });
    scheduleData.value = data;
    if (!selectedDay.value) selectedDay.value = data.current_day;
    if (!calendarMonth.value) calendarMonth.value = data.current_day.slice(0, 7);
  } catch (error) {
    console.error("[日程] 读取月历规划失败", error);
    if (displayMode.value === "calendar") {
      loadError.value = error instanceof Error ? error.message : String(error);
    }
  }
}

async function loadBranches(): Promise<void> {
  try {
    branches.value = await listBranches();
  } catch (error) {
    // 分支列表失败不拖垮主图：行还能按事件和已知端画，只是在线状态点用不上。
    console.error("[日程] 读取分支列表失败", error);
  }
}

async function reloadAll(): Promise<void> {
  await Promise.all([loadTimeline(), loadSchedule(), loadBranches()]);
}

// ---- 实时更新：连续多条通知合并成一次取数 ----

const { onServerEvent } = useServerEvents();
let reloadTimer: number | null = null;
let offTimelineEvents: (() => void) | null = null;
let offPresenceEvents: (() => void) | null = null;

function scheduleTimelineReload(): void {
  if (reloadTimer !== null) return;
  reloadTimer = window.setTimeout(() => {
    reloadTimer = null;
    void Promise.all([loadTimeline(), loadSchedule()]);
  }, 300);
}

// ---- 本地时刻：页面激活期间每 60 秒刷新一次，只改显示（倒计时、当前时刻线），不发请求。
// 页面被 keep-alive 保活，切走不卸载，所以启停要配合 onActivated / onDeactivated。

let clockTimer: number | null = null;

function startClock(): void {
  if (clockTimer !== null) return;
  nowMs.value = Date.now();
  clockTimer = window.setInterval(() => {
    nowMs.value = Date.now();
  }, 60_000);
}

function stopClock(): void {
  if (clockTimer !== null) {
    window.clearInterval(clockTimer);
    clockTimer = null;
  }
}

onActivated(startClock);
onDeactivated(stopClock);

onMounted(() => {
  startClock();
  void reloadAll();
  const offBrief = onServerEvent("brief_updated", scheduleTimelineReload);
  const offIngested = onServerEvent("events_ingested", scheduleTimelineReload);
  offTimelineEvents = () => {
    offBrief();
    offIngested();
  };
  offPresenceEvents = onServerEvent("presence_updated", () => void loadBranches());
});

onUnmounted(() => {
  stopClock();
  offTimelineEvents?.();
  offPresenceEvents?.();
  if (reloadTimer !== null) window.clearTimeout(reloadTimer);
});

// ---- 日期与查看窗口 ----

const isViewingToday = computed<boolean>(() => {
  const data = timeline.value;
  return data !== null && selectedDay.value === data.current_day;
});

const isViewingFuture = computed<boolean>(() => {
  const current = timeline.value?.current_day ?? scheduleData.value?.current_day ?? "";
  return Boolean(current && selectedDay.value && selectedDay.value > current);
});

const dayScheduleOccurrences = computed<ScheduleOccurrence[]>(() => {
  if (timeline.value?.schedule_occurrences) return timeline.value.schedule_occurrences;
  return (scheduleData.value?.occurrences ?? []).filter((o) => o.date_key === selectedDay.value);
});

function setDisplayMode(mode: "day" | "calendar"): void {
  displayMode.value = mode;
  if (mode === "calendar") {
    const targetMonth = (selectedDay.value || timeline.value?.current_day || "").slice(0, 7);
    if (targetMonth && targetMonth !== calendarMonth.value) calendarMonth.value = targetMonth;
    void loadSchedule();
  } else {
    void loadTimeline();
  }
}

function shiftDay(delta: number): void {
  const next = shiftDayKey(selectedDay.value, delta);
  if (next === selectedDay.value) return;
  daySwap.value = delta > 0 ? "swap-next" : "swap-prev";
  selectedDay.value = next;
  calendarMonth.value = next.slice(0, 7);
  slotTouched.value = false;
  // “最近 1 小时”只在查看今天时可用，切走时收回全天。
  if (next !== (timeline.value?.current_day ?? "")) viewMode.value = "day";
  void loadTimeline();
}

function goToday(): void {
  const current = timeline.value?.current_day ?? scheduleData.value?.current_day ?? "";
  if (!current || selectedDay.value === current) return;
  daySwap.value = selectedDay.value < current ? "swap-next" : "swap-prev";
  selectedDay.value = current;
  calendarMonth.value = current.slice(0, 7);
  slotTouched.value = false;
  void loadTimeline();
}

function onCalendarMonthChange(nextMonth: string): void {
  calendarMonth.value = nextMonth;
  void loadSchedule();
}

function onCalendarSelectDay(dayKey: string): void {
  selectedDay.value = dayKey;
  if (dayKey.slice(0, 7) !== calendarMonth.value) {
    calendarMonth.value = dayKey.slice(0, 7);
    void loadSchedule();
  }
}

function openDayFromCalendar(dayKey: string): void {
  selectedDay.value = dayKey;
  displayMode.value = "day";
  slotTouched.value = false;
  void loadTimeline();
}

const viewWindow = computed<{ startMs: number; endMs: number }>(() => {
  const data = timeline.value;
  if (data && isViewingToday.value && viewMode.value === "hour") {
    // 最近 1 小时：横轴缩到现在往前一小时；用本地时钟的“现在”，它每分钟走一次。
    const now = nowMs.value;
    return { startMs: now - 3600_000, endMs: now };
  }
  return { startMs: data?.day_window.start_ms ?? 0, endMs: data?.day_window.end_ms ?? 0 };
});

/** 查看今天的全天模式才有当前时刻线；最近 1 小时模式下“现在”就是右边缘，不画。 */
const chartNowMs = computed<number | null>(() =>
  isViewingToday.value && viewMode.value === "day" ? nowMs.value : null,
);

const axisCornerLabel = computed<string>(() => (viewMode.value === "day" ? "04:00 起算" : "最近 1 小时"));

// ---- 页面状态条 ----

/** 各端在线灯：只列 known_branches 里的端（不含手动），在线/正在运行为实心。 */
const statusBranches = computed<Array<{ branchId: string; name: string; online: boolean }>>(() => {
  const known = branches.value?.known_branches ?? [];
  const presenceByBranch = new Map<string, BranchesResponse["branches"][number]>();
  for (const presence of branches.value?.branches ?? []) presenceByBranch.set(presence.branch_id, presence);
  // 分支列表还没回来时退回时间线响应里带的在线端，避免一排灯全空。
  if (known.length === 0) {
    for (const presence of timeline.value?.branches ?? []) presenceByBranch.set(presence.branch_id, presence);
    return [...presenceByBranch.values()]
      .filter((presence) => presence.branch_id !== "operator")
      .map((presence) => ({
        branchId: presence.branch_id,
        name: branchName(presence.branch_id),
        online: presence.status === "online" || presence.status === "live",
      }));
  }
  return known
    .filter((entry) => entry.branch_id !== "operator")
    .map((entry) => {
      const presence = presenceByBranch.get(entry.branch_id);
      return {
        branchId: entry.branch_id,
        name: branchName(entry.branch_id),
        online: presence?.status === "online" || presence?.status === "live",
      };
    });
});

/** 封存倒计时：当前时段的结束时刻就是封存时刻（上午 12:00 / 下午 18:00 / 晚上 23:00 / 深夜到窗口终点）。 */
const statusCountdownText = computed<string>(() => {
  const data = timeline.value;
  if (!data) return "";
  const index = (SLOT_KEYS as readonly string[]).indexOf(data.current_slot);
  if (index < 0) return "";
  const slotKey = SLOT_KEYS[index] ?? "afternoon";
  const sealMs = slotRange(data, index).endMs;
  const sealLabel = formatHHMM(sealMs);
  const remainMs = sealMs - nowMs.value;
  if (remainMs <= 0) return `${SLOT_SHORT_NAMES[slotKey]}，${sealLabel} 封存，已到封存时刻`;
  const hours = Math.floor(remainMs / 3600_000);
  const minutes = Math.floor((remainMs % 3600_000) / 60_000);
  const parts: string[] = [];
  if (hours > 0) parts.push(`${hours} 小时`);
  parts.push(`${minutes} 分`);
  return `${SLOT_SHORT_NAMES[slotKey]}，${sealLabel} 封存，还有 ${parts.join(" ")}`;
});

// ---- 时段块 ----

function slotRange(data: TimelineResponse, index: number): { startMs: number; endMs: number } {
  const start = data.day_window.start_ms;
  return {
    startMs: start + (SLOT_BOUNDARY_HOURS[index] ?? 0) * 3600_000,
    endMs: start + (SLOT_BOUNDARY_HOURS[index + 1] ?? 24) * 3600_000,
  };
}

function eventsInRange(data: TimelineResponse, startMs: number, endMs: number): ExperienceEvent[] {
  return data.events.filter((ev) => ev.occurred_at_ms >= startMs && ev.occurred_at_ms < endMs);
}

function countByBranch(events: ExperienceEvent[]): Array<{ branchId: string; count: number }> {
  const counts = new Map<string, number>();
  for (const ev of events) counts.set(ev.branch_id, (counts.get(ev.branch_id) ?? 0) + 1);
  return [...counts.entries()]
    .map(([branchId, count]) => ({ branchId, count }))
    .sort((a, b) => b.count - a.count);
}

const slotBlocks = computed<SlotBlock[]>(() => {
  const data = timeline.value;
  if (!data) return [];
  const blocks: SlotBlock[] = [];
  for (let i = 0; i < SLOT_KEYS.length; i += 1) {
    const slotKey = SLOT_KEYS[i] ?? "morning";
    const { startMs, endMs } = slotRange(data, i);
    const chronicle = data.slots.find((slot) => slot.slot_key === slotKey) ?? null;
    const rangeEvents = eventsInRange(data, startMs, endMs);
    let state: SlotBlock["state"] = "later";
    if (chronicle?.status === "sealed") state = "sealed";
    else if (chronicle?.status === "open" || (isViewingToday.value && data.current_slot === slotKey)) {
      state = "open";
    }
    blocks.push({
      slotKey,
      shortName: SLOT_SHORT_NAMES[slotKey],
      startMs,
      endMs,
      state,
      eventCount: rangeEvents.length,
      sourceCounts: countByBranch(rangeEvents),
    });
  }
  return blocks;
});

/** 默认选中的时段：查看今天选当前时段，否则选最后一个有记录的时段。 */
function defaultSlotKey(data: TimelineResponse): string {
  if (data.day_key === data.current_day && (SLOT_KEYS as readonly string[]).includes(data.current_slot)) {
    return data.current_slot;
  }
  for (let i = SLOT_KEYS.length - 1; i >= 0; i -= 1) {
    const { startMs, endMs } = slotRange(data, i);
    if (eventsInRange(data, startMs, endMs).length > 0) return SLOT_KEYS[i] ?? "afternoon";
  }
  return "afternoon";
}

function onSelectSlot(slotKey: string): void {
  // 点的时段在当前时段的哪一侧，纪要就往哪一侧换：右边来的从右边进，左边来的从左边进。
  const from = (SLOT_KEYS as readonly string[]).indexOf(selectedSlot.value);
  const to = (SLOT_KEYS as readonly string[]).indexOf(slotKey);
  digestSwap.value = to >= from ? "swap-next" : "swap-prev";
  slotTouched.value = true;
  selectedSlot.value = slotKey;
}

// ---- 选中时段的纪要数据 ----

const selectedChronicle = computed<ChronicleSlot | null>(
  () => timeline.value?.slots.find((slot) => slot.slot_key === selectedSlot.value) ?? null,
);

const selectedBlock = computed<SlotBlock | null>(
  () => slotBlocks.value.find((block) => block.slotKey === selectedSlot.value) ?? null,
);

const selectedInProgress = computed<boolean>(
  () => isViewingToday.value && timeline.value?.current_slot === selectedSlot.value,
);

const selectedEventsAsc = computed<ExperienceEvent[]>(() => {
  const data = timeline.value;
  const block = selectedBlock.value;
  if (!data || !block) return [];
  return eventsInRange(data, block.startMs, block.endMs).sort((a, b) => a.occurred_at_ms - b.occurred_at_ms);
});

/** 纪要 source_event_ids 与这一天原始事件对上的条目（对不上的在纪要里提示“没取到”）。 */
const matchedEvents = computed<ExperienceEvent[]>(() => {
  const chronicle = selectedChronicle.value;
  const data = timeline.value;
  if (!chronicle || !data) return [];
  const ids = new Set(chronicle.source_event_ids);
  return data.events.filter((ev) => ids.has(ev.id)).sort((a, b) => a.occurred_at_ms - b.occurred_at_ms);
});

const missingCount = computed<number>(() => {
  const chronicle = selectedChronicle.value;
  if (!chronicle) return 0;
  return Math.max(0, chronicle.source_event_ids.length - matchedEvents.value.length);
});

// ---- 各端时间图的行 ----

const lanes = computed<LaneInfo[]>(() => {
  const data = timeline.value;
  if (!data) return [];
  const now = nowMs.value;
  const viewStart = viewWindow.value.startMs;
  const viewEnd = viewWindow.value.endMs;
  const viewSpan = Math.max(1, viewEnd - viewStart);

  const presenceByBranch = new Map<string, BranchesResponse["branches"][number]>();
  for (const presence of branches.value?.branches ?? []) presenceByBranch.set(presence.branch_id, presence);

  // 行序：已知端按 known_branches 顺序，再补这一天事件里出现过的其他端，“手动”固定最后。
  const branchListResponse = branches.value;
  const order: string[] = [];
  if (branchListResponse && branchListResponse.known_branches.length > 0) {
    for (const known of branchListResponse.known_branches) order.push(known.branch_id);
  } else {
    for (const presence of data.branches) {
      if (presence.branch_id !== "operator" && !order.includes(presence.branch_id)) {
        order.push(presence.branch_id);
      }
    }
  }
  for (const ev of data.events) {
    if (ev.branch_id === "operator") continue;
    if (!order.includes(ev.branch_id)) order.push(ev.branch_id);
  }
  if (!order.includes("operator")) order.push("operator");

  // 场次列表 = 活跃场次 + 最近十场，按 checkout_id 去重；只画与查看窗口有交集的。
  const sessionSources = [...data.active_sessions, ...(branchListResponse?.recent_sessions ?? [])];
  const seenCheckouts = new Set<string>();
  const sessionsByBranch = new Map<string, typeof sessionSources>();
  for (const session of sessionSources) {
    if (seenCheckouts.has(session.checkout_id)) continue;
    seenCheckouts.add(session.checkout_id);
    const list = sessionsByBranch.get(session.branch_id) ?? [];
    list.push(session);
    sessionsByBranch.set(session.branch_id, list);
  }

  return order.map((branchId): LaneInfo => {
    const presence = presenceByBranch.get(branchId);
    const mode = presence?.mode ?? "";
    const laneEvents = data.events.filter((ev) => ev.branch_id === branchId);
    const blocks: LaneSessionBlock[] = [];
    const endedSessions: typeof sessionSources = [];
    for (const session of sessionsByBranch.get(branchId) ?? []) {
      if (session.ended_at_ms != null) {
        endedSessions.push(session);
        // 已结束的场次：与查看窗口有交集就画一块普通浅色块（夹到窗口范围内）。
        const startMs = Math.max(session.started_at_ms, viewStart);
        const endMs = Math.min(session.ended_at_ms, viewEnd);
        if (endMs <= startMs) continue;
        blocks.push({
          checkoutId: session.checkout_id,
          title: session.title || branchName(branchId),
          leftPct: ((startMs - viewStart) / viewSpan) * 100,
          widthPct: ((endMs - startMs) / viewSpan) * 100,
          running: false,
          startMs,
          endMs,
        });
        continue;
      }
      // 正在运行的场次画到“现在”（或查看窗口终点）；没有交集时不画。
      const startMs = Math.max(session.started_at_ms, viewStart);
      const endMs = Math.min(now, viewEnd);
      if (endMs <= startMs) continue;
      blocks.push({
        checkoutId: session.checkout_id,
        title: session.title || branchName(branchId),
        leftPct: ((startMs - viewStart) / viewSpan) * 100,
        widthPct: ((endMs - startMs) / viewSpan) * 100,
        running: true,
        startMs,
        endMs,
      });
    }
    endedSessions.sort((a, b) => (b.ended_at_ms ?? 0) - (a.ended_at_ms ?? 0));
    // “上一场”指查看的那一天结束之前最近的一场；那一天之后才结束的场次不算。
    const lastEndedSession = endedSessions.find((session) => (session.ended_at_ms ?? 0) <= viewEnd) ?? null;

    return {
      branchId,
      name: branchName(branchId),
      // “手动”行不标运行方式；其余端有在线状态信息时标常驻/按场次。
      modeLabel: branchId === "operator" ? "" : mode ? branchModeLabel(mode) : "",
      hasPresence: presence !== undefined,
      online: presence?.status === "online" || presence?.status === "live",
      operator: branchId === "operator",
      session: mode === "session",
      events: laneEvents,
      sessions: blocks,
      lastEndedSession,
    };
  });
});

// ---- 记录总量提示 ----

const hiddenEventCount = computed<number>(() => {
  const data = timeline.value;
  if (!data || data.events_total === null) return 0;
  return Math.max(0, data.events_total - data.events.length);
});

// ---- 整理与封存 ----

const synth = useAction();
const synthRunning = computed<boolean>(() => synth.running.value);

async function doSynthesize(forceSeal: boolean): Promise<void> {
  // 整理结果不一定让页面看得出变化，所以成功后给一句话提示，失败则由 useAction 报错。
  await synth.run(() => triggerSynthesize(forceSeal), {
    actionName: forceSeal ? "封存时段" : "现在整理",
    successMessage: forceSeal ? "已封存今天未封存的时段" : "已整理",
  });
  await loadTimeline();
}

// ---- 日程规划增删改与单次例外 ----

const schedAction = useAction();
const schedBusy = computed<boolean>(() => schedAction.running.value);

async function refreshAfterScheduleChange(): Promise<void> {
  await Promise.all([loadTimeline(), loadSchedule()]);
}

function openCreateDialog(dayKey: string): void {
  editingItem.value = null;
  formDefaultDate.value = dayKey || selectedDay.value || timeline.value?.current_day || "";
  formVisible.value = true;
}

async function openEditDialog(itemId: number): Promise<void> {
  if (!scheduleData.value) {
    await loadSchedule();
  }
  const found = scheduleData.value?.items.find((it) => it.id === itemId) ?? null;
  if (!found) return;
  editingItem.value = found;
  formDefaultDate.value = found.start_date;
  formVisible.value = true;
}

function openExceptionDialog(occ: ScheduleOccurrence): void {
  adjustingOccurrence.value = occ;
  exceptionVisible.value = true;
}

async function submitScheduleForm(payload: ScheduleItemCreateRequest): Promise<void> {
  const target = editingItem.value;
  if (target) {
    const ok = await schedAction.run(() => patchScheduleItem(target.id, payload), {
      actionName: "修改日程规划",
      successMessage: "已更新日程规划",
    });
    if (ok !== undefined) {
      formVisible.value = false;
      await refreshAfterScheduleChange();
    }
    return;
  }
  const ok = await schedAction.run(() => createScheduleItem(payload), {
    actionName: "新增日程规划",
    successMessage: "已保存日程规划",
  });
  if (ok !== undefined) {
    formVisible.value = false;
    await refreshAfterScheduleChange();
  }
}

async function confirmDeleteEditingItem(): Promise<void> {
  const target = editingItem.value;
  if (!target) return;
  if (!window.confirm(`确定删除规划「${target.title}」吗？${target.recurrence !== "none" ? "（会一并移除它的所有重复日程与单次调整）" : ""}`)) {
    return;
  }
  const ok = await schedAction.run(() => deleteScheduleItem(target.id), {
    actionName: "删除日程规划",
    successMessage: "已删除日程规划",
  });
  if (ok !== undefined) {
    formVisible.value = false;
    await refreshAfterScheduleChange();
  }
}

async function submitExceptionForm(payload: ScheduleExceptionPutRequest): Promise<void> {
  const occ = adjustingOccurrence.value;
  if (!occ) return;
  const ok = await schedAction.run(() => upsertScheduleException(occ.item_id, occ.original_date, payload), {
    actionName: "调整单次安排",
    successMessage: "已保存这一次的临时调整",
  });
  if (ok !== undefined) {
    exceptionVisible.value = false;
    await refreshAfterScheduleChange();
  }
}

async function restoreException(): Promise<void> {
  const occ = adjustingOccurrence.value;
  if (!occ) return;
  const ok = await schedAction.run(() => deleteScheduleException(occ.item_id, occ.original_date), {
    actionName: "恢复原规律",
    successMessage: "已恢复这一天的原本安排",
  });
  if (ok !== undefined) {
    exceptionVisible.value = false;
    await refreshAfterScheduleChange();
  }
}

async function markOccurrenceDone(occ: ScheduleOccurrence): Promise<void> {
  const op = async (): Promise<unknown> =>
    occ.is_recurring
      ? upsertScheduleException(occ.item_id, occ.original_date, { action: "done" })
      : patchScheduleItem(occ.item_id, { status: "done" });
  const ok = await schedAction.run(op, {
    actionName: "标为完成",
    successMessage: `已标记「${occ.title}」完成`,
  });
  if (ok !== undefined) await refreshAfterScheduleChange();
}

async function cancelOccurrence(occ: ScheduleOccurrence): Promise<void> {
  const op = async (): Promise<unknown> =>
    occ.is_recurring
      ? upsertScheduleException(occ.item_id, occ.original_date, { action: "cancelled" })
      : patchScheduleItem(occ.item_id, { status: "cancelled" });
  const ok = await schedAction.run(op, {
    actionName: occ.is_recurring ? "跳过本次安排" : "取消日程规划",
    successMessage: occ.is_recurring ? `已跳过 ${occ.date_key} 的「${occ.title}」` : `已取消「${occ.title}」`,
  });
  if (ok !== undefined) await refreshAfterScheduleChange();
}
</script>

<style scoped>
/* 页面状态条：日期加星期，右侧各端在线灯。 */
.status-bar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px 16px;
  padding: 6px 16px;
  margin-bottom: 12px;
  background: var(--white);
  border: 1px solid var(--rule);
  border-radius: var(--radius);
  font-size: var(--font-size-sm);
  color: var(--ink2);
}

.status-title {
  font-weight: 650;
  color: var(--ink);
}

.status-lights {
  margin-left: auto;
  display: flex;
  flex-wrap: wrap;
  gap: 4px 16px;
  align-items: center;
}

.status-light-item {
  display: inline-flex;
  align-items: center;
}

.light {
  display: inline-block;
  width: 8px;
  height: 8px;
  border-radius: 50%;
  background: var(--ink);
  margin-right: 6px;
  /* 端上线、离线时灯的颜色跟着变，走中档过渡。 */
  transition:
    background-color var(--dur-2) var(--ease-std),
    box-shadow var(--dur-2) var(--ease-std),
    opacity var(--dur-2) var(--ease-std);
}

.light.off {
  background: transparent;
  box-shadow: inset 0 0 0 1.5px var(--ink2);
  opacity: 0.6;
}

/* 日期切换与“全天/最近 1 小时”切换。 */
.days {
  display: flex;
  align-items: center;
  gap: 2px;
  font-size: var(--font-size-sm);
  color: var(--ink);
}

.days b {
  padding: 0 8px;
}

/* 日期文字要能左右位移，得是块级盒子；行内盒子的 transform 不生效。 */
.days b,
.day-label {
  display: inline-block;
}

/* 读取中的占位：尺寸照真实内容估，状态条、时间图、纪要与右侧两块面板各一个灰块。 */
.sk-status {
  height: 36px;
  margin-bottom: 12px;
  border-radius: var(--radius);
}

.sk-chart {
  height: 430px;
}

.sk-digest {
  height: 190px;
  margin-top: 18px;
}

.sk-panel {
  height: 110px;
}

.total-note {
  margin: 0 0 10px;
}

/* 主体两栏：左边时间图加纪要，右边 300px 的待处理与持续主线。 */
.body-grid {
  display: grid;
  grid-template-columns: minmax(0, 1fr) 300px;
  gap: 22px;
  align-items: start;
}

.aside-col {
  display: grid;
  gap: 14px;
  align-content: start;
}

.future-cal-bar {
  margin-top: 12px;
  display: flex;
  justify-content: flex-start;
}

@media (max-width: 900px) {
  .body-grid {
    grid-template-columns: minmax(0, 1fr);
  }
}
</style>
