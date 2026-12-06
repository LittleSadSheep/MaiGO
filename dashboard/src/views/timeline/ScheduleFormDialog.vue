<template>
  <DialogTransition>
    <div v-if="visible" class="dialog-mask" @click.self="emit('close')">
      <div class="dialog sched-dialog" role="dialog" aria-modal="true" :aria-label="isEdit ? '编辑日程规划' : '新增日程规划'">
        <h3>{{ isEdit ? "编辑日程规划" : "新增日程规划" }}</h3>
        <form class="stack" @submit.prevent="submit">
          <label class="field">
            <span class="field-label">标题</span>
            <input v-model="form.title" required maxlength="120" placeholder="例如：MC 科技线直播、周常杂谈、休息日" />
          </label>

          <label class="field">
            <span class="field-label">补充说明（可选）</span>
            <textarea
              v-model="form.notes"
              maxlength="600"
              rows="2"
              placeholder="给麦麦看的具体内容或备注，不填也可以"
            ></textarea>
          </label>

          <div class="grid-3">
            <label class="field">
              <span class="field-label">类型</span>
              <select v-model="form.category">
                <option value="live">直播</option>
                <option value="event">活动</option>
                <option value="task">任务</option>
                <option value="rest">休息</option>
              </select>
            </label>

            <label class="field">
              <span class="field-label">确认程度</span>
              <select v-model="form.certainty">
                <option value="confirmed">已敲定</option>
                <option value="tentative">暂定</option>
              </select>
            </label>

            <label class="field">
              <span class="field-label">可见范围</span>
              <select v-model="form.visibility">
                <option value="public">公开</option>
                <option value="group">仅群聊</option>
                <option value="private">仅私聊</option>
              </select>
            </label>
          </div>

          <div class="grid-2">
            <label class="field">
              <span class="field-label">{{ form.recurrence === "none" ? "日期" : "起始日期" }}</span>
              <input v-model="form.startDate" type="date" required />
            </label>

            <label class="field">
              <span class="field-label">时间粒度</span>
              <select v-model="form.timeMode">
                <option value="slot">作息时段</option>
                <option value="exact">具体时刻</option>
                <option value="all_day">全天</option>
              </select>
            </label>
          </div>

          <label v-if="form.timeMode === 'slot'" class="field">
            <span class="field-label">时段</span>
            <div class="seg">
              <button
                v-for="s in SLOT_OPTIONS"
                :key="s.key"
                type="button"
                :class="{ on: form.slotKey === s.key }"
                @click="form.slotKey = s.key"
              >
                {{ s.label }}
              </button>
            </div>
          </label>

          <div v-if="form.timeMode === 'exact'" class="grid-2">
            <label class="field">
              <span class="field-label">开始时刻</span>
              <input v-model="form.startTime" type="time" required />
            </label>
            <label class="field">
              <span class="field-label">结束时刻（可选）</span>
              <input v-model="form.endTime" type="time" />
            </label>
          </div>

          <div class="grid-2">
            <label class="field">
              <span class="field-label">重复规律</span>
              <select v-model="form.recurrence">
                <option value="none">不重复（一次性）</option>
                <option value="daily">每天</option>
                <option value="weekly">每周（按星期）</option>
                <option value="monthly">每月（按日期）</option>
              </select>
            </label>

            <label v-if="form.recurrence !== 'none'" class="field">
              <span class="field-label">截止日期（可选，留空长期生效）</span>
              <input v-model="form.untilDate" type="date" :min="form.startDate || undefined" />
            </label>

            <label v-else-if="isEdit" class="field">
              <span class="field-label">状态</span>
              <select v-model="form.status">
                <option value="planned">计划中</option>
                <option value="done">已完成</option>
                <option value="cancelled">已取消</option>
              </select>
            </label>
          </div>

          <div v-if="form.recurrence === 'weekly'" class="field">
            <span class="field-label">每周几重复</span>
            <div class="weekdays">
              <button
                v-for="w in WEEKDAYS"
                :key="w.iso"
                type="button"
                class="wd-btn"
                :class="{ on: form.weekdays.includes(w.iso) }"
                @click="toggleWeekday(w.iso)"
              >
                {{ w.label }}
              </button>
            </div>
          </div>

          <label v-if="form.recurrence === 'monthly'" class="field">
            <span class="field-label">每月几号（遇小月自动落到月末）</span>
            <input v-model.number="form.monthDay" type="number" min="1" max="31" required />
          </label>

          <label v-if="isEdit && form.recurrence !== 'none'" class="field">
            <span class="field-label">整条规律状态</span>
            <select v-model="form.status">
              <option value="planned">计划中（生效）</option>
              <option value="done">已结束</option>
              <option value="cancelled">已停用</option>
            </select>
          </label>

          <label class="check-row">
            <input v-model="form.pinPreview" type="checkbox" />
            <span>远期提前预告（超过 7 天仍把下一次日期带进麦麦背景，适合重要活动）</span>
          </label>

          <p v-if="errorMsg" class="err-line">{{ errorMsg }}</p>

          <div class="row row-between">
            <button v-if="isEdit" class="btn btn-danger" type="button" :disabled="busy" @click="emit('delete')">
              删除这条规划
            </button>
            <span v-else></span>
            <div class="row">
              <button class="btn btn-quiet" type="button" @click="emit('close')">取消</button>
              <button class="btn btn-ink" type="submit" :disabled="busy">{{ isEdit ? "保存修改" : "保存规划" }}</button>
            </div>
          </div>
        </form>
      </div>
    </div>
  </DialogTransition>
</template>

<script setup lang="ts">
/** 新建与编辑日程规划母规则的对话框。
 * 字段与约束严格对应后端 ScheduleItemCreateIn / ScheduleItemPatchIn，
 * 支持单次与每天/每周/每月定期规划、时间粒度切换和远期预告开关。 */
import { computed, reactive, ref, watch } from "vue";
import type {
  ScheduleCategory,
  ScheduleCertainty,
  ScheduleItem,
  ScheduleItemCreateRequest,
  ScheduleRecurrence,
  ScheduleSlotKey,
  ScheduleStatus,
  ScheduleTimeMode,
} from "../../api/types";
import { useEscapeClose } from "../../composables/useEscapeClose";
import DialogTransition from "../../components/DialogTransition.vue";

const SLOT_OPTIONS: Array<{ key: Exclude<ScheduleSlotKey, "">; label: string }> = [
  { key: "morning", label: "上午" },
  { key: "afternoon", label: "下午" },
  { key: "evening", label: "晚上" },
  { key: "late_night", label: "深夜" },
];

const WEEKDAYS = [
  { iso: 1, label: "一" },
  { iso: 2, label: "二" },
  { iso: 3, label: "三" },
  { iso: 4, label: "四" },
  { iso: 5, label: "五" },
  { iso: 6, label: "六" },
  { iso: 7, label: "日" },
];

const props = defineProps<{
  visible: boolean;
  /** 传入即编辑已有母规则；缺省为新建模式。 */
  item?: ScheduleItem | null;
  /** 新建时的默认起始日期（YYYY-MM-DD）。 */
  defaultDate: string;
  busy?: boolean;
}>();

const emit = defineEmits<{
  close: [];
  submit: [payload: ScheduleItemCreateRequest];
  delete: [];
}>();

useEscapeClose(() => props.visible, () => emit("close"));

const isEdit = computed(() => props.item !== null && props.item !== undefined);
const errorMsg = ref("");

const form = reactive({
  title: "",
  notes: "",
  category: "live" as ScheduleCategory,
  certainty: "confirmed" as ScheduleCertainty,
  status: "planned" as ScheduleStatus,
  visibility: "public" as "public" | "group" | "private",
  startDate: "",
  timeMode: "slot" as ScheduleTimeMode,
  slotKey: "evening" as ScheduleSlotKey,
  startTime: "20:00",
  endTime: "",
  recurrence: "none" as ScheduleRecurrence,
  weekdays: [] as number[],
  monthDay: 1,
  untilDate: "",
  pinPreview: false,
});

function isoWeekdayOf(dayKey: string): number {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(dayKey);
  if (!m) return 1;
  const d = new Date(Date.UTC(Number(m[1]), Number(m[2]) - 1, Number(m[3])));
  const wd = d.getUTCDay();
  return wd === 0 ? 7 : wd;
}

function dayOfMonthOf(dayKey: string): number {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(dayKey);
  return m ? Number(m[3]) : 1;
}

watch(
  () => props.visible,
  (visible) => {
    if (!visible) return;
    errorMsg.value = "";
    if (props.item) {
      form.title = props.item.title;
      form.notes = props.item.notes;
      form.category = props.item.category;
      form.certainty = props.item.certainty;
      form.status = props.item.status;
      form.visibility = props.item.visibility;
      form.startDate = props.item.start_date;
      form.timeMode = props.item.time_mode;
      form.slotKey = props.item.slot_key || "evening";
      form.startTime = props.item.start_time || "20:00";
      form.endTime = props.item.end_time || "";
      form.recurrence = props.item.recurrence;
      form.weekdays = [...props.item.weekdays];
      form.monthDay = props.item.month_day ?? dayOfMonthOf(props.item.start_date);
      form.untilDate = props.item.until_date ?? "";
      form.pinPreview = props.item.pin_preview;
    } else {
      const baseDate = props.defaultDate || new Date().toISOString().slice(0, 10);
      form.title = "";
      form.notes = "";
      form.category = "live";
      form.certainty = "confirmed";
      form.status = "planned";
      form.visibility = "public";
      form.startDate = baseDate;
      form.timeMode = "exact";
      form.slotKey = "evening";
      form.startTime = "20:00";
      form.endTime = "";
      form.recurrence = "none";
      form.weekdays = [isoWeekdayOf(baseDate)];
      form.monthDay = dayOfMonthOf(baseDate);
      form.untilDate = "";
      form.pinPreview = false;
    }
  },
);

watch(
  () => form.recurrence,
  (rec) => {
    if (rec === "weekly" && form.weekdays.length === 0 && form.startDate) {
      form.weekdays = [isoWeekdayOf(form.startDate)];
    }
    if (rec === "monthly" && form.startDate) {
      form.monthDay = dayOfMonthOf(form.startDate);
    }
  },
);

function toggleWeekday(iso: number): void {
  if (form.weekdays.includes(iso)) {
    if (form.weekdays.length > 1) {
      form.weekdays = form.weekdays.filter((d) => d !== iso);
    }
  } else {
    form.weekdays = [...form.weekdays, iso].sort((a, b) => a - b);
  }
}

function submit(): void {
  errorMsg.value = "";
  const title = form.title.trim();
  if (!title) {
    errorMsg.value = "请填写规划标题";
    return;
  }
  if (!form.startDate) {
    errorMsg.value = "请选择日期";
    return;
  }
  if (form.timeMode === "exact" && !form.startTime.trim()) {
    errorMsg.value = "选择具体时刻时请填写开始时刻";
    return;
  }
  if (form.recurrence === "weekly" && form.weekdays.length === 0) {
    errorMsg.value = "每周重复请至少勾选一天";
    return;
  }
  if (form.recurrence !== "none" && form.untilDate && form.untilDate < form.startDate) {
    errorMsg.value = "截止日期不能早于起始日期";
    return;
  }

  emit("submit", {
    title,
    notes: form.notes.trim(),
    category: form.category,
    certainty: form.certainty,
    status: form.status,
    visibility: form.visibility,
    start_date: form.startDate,
    time_mode: form.timeMode,
    slot_key: form.timeMode === "slot" ? form.slotKey || "evening" : "",
    start_time: form.timeMode === "exact" ? form.startTime.trim() : "",
    end_time: form.timeMode === "exact" ? form.endTime.trim() : "",
    recurrence: form.recurrence,
    weekdays: form.recurrence === "weekly" ? [...form.weekdays] : [],
    month_day: form.recurrence === "monthly" ? Math.min(31, Math.max(1, Number(form.monthDay) || 1)) : null,
    until_date: form.recurrence !== "none" && form.untilDate.trim() ? form.untilDate.trim() : null,
    pin_preview: form.pinPreview,
  });
}
</script>

<style scoped>
.sched-dialog {
  width: min(560px, 94vw);
  max-height: 90vh;
  overflow-y: auto;
}

.field {
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.field-label {
  font-size: var(--font-size-sm);
  color: var(--ink2);
}

.grid-2 {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 10px;
}

.grid-3 {
  display: grid;
  grid-template-columns: 1fr 1fr 1fr;
  gap: 10px;
}

.weekdays {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.wd-btn {
  width: 36px;
  height: 32px;
  border-radius: var(--radius);
  border: 1px solid var(--rule);
  background: var(--white);
  color: var(--ink);
  font: inherit;
  font-size: var(--font-size-sm);
  cursor: pointer;
}

.wd-btn.on {
  background: var(--ink);
  color: var(--on-ink);
  border-color: var(--ink);
}

.check-row {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: var(--font-size-sm);
  color: var(--ink);
  cursor: pointer;
}

.err-line {
  margin: 0;
  color: var(--red);
  font-size: var(--font-size-sm);
}

.row-between {
  justify-content: space-between;
}

@media (max-width: 560px) {
  .grid-2,
  .grid-3 {
    grid-template-columns: 1fr;
  }
}
</style>
