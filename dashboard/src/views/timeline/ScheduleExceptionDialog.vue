<template>
  <DialogTransition>
    <div v-if="visible && occurrence" class="dialog-mask" @click.self="emit('close')">
      <div class="dialog exc-dialog" role="dialog" aria-modal="true" aria-label="仅调整这一次安排">
        <h3>仅调整这一次（{{ occurrence.original_date }}）</h3>
        <p class="hint">
          这项修改只影响定期规划「{{ occurrence.title }}」的原定这一天，不会改动其他日期的重复规律。
        </p>

        <form class="stack" @submit.prevent="submit">
          <label class="field">
            <span class="field-label">调整方式</span>
            <UiSelect v-model="form.action" :options="ACTION_OPTIONS" aria-label="调整方式" />
          </label>

          <template v-if="form.action === 'override'">
            <div class="grid-2">
              <label class="field">
                <span class="field-label">调整后的日期</span>
                <input v-model="form.overrideDate" type="date" required />
              </label>

              <label class="field">
                <span class="field-label">确认程度</span>
                <UiSelect v-model="form.certainty" :options="CERTAINTY_OPTIONS" aria-label="确认程度" />
              </label>
            </div>

            <label class="field">
              <span class="field-label">这一次的标题</span>
              <input v-model="form.title" required maxlength="120" />
            </label>

            <label class="field">
              <span class="field-label">这一次的补充说明</span>
              <textarea v-model="form.notes" maxlength="600" rows="2"></textarea>
            </label>

            <label class="field">
              <span class="field-label">时间粒度</span>
              <UiSelect v-model="form.timeMode" :options="TIME_MODE_OPTIONS" aria-label="时间粒度" />
            </label>

            <label v-if="form.timeMode === 'slot'" class="field">
              <span class="field-label">时段</span>
              <div class="seg" v-slide-indicator="{ variant: 'pill' }">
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
          </template>

          <div class="row row-between">
            <button
              v-if="occurrence.has_exception"
              class="btn"
              type="button"
              :disabled="busy"
              @click="emit('restore')"
            >
              恢复为原规律
            </button>
            <span v-else></span>
            <div class="row">
              <button class="btn btn-quiet" type="button" @click="emit('close')">取消</button>
              <button class="btn btn-ink" type="submit" :disabled="busy">保存调整</button>
            </div>
          </div>
        </form>
      </div>
    </div>
  </DialogTransition>
</template>

<script setup lang="ts">
/** 定期日程单次例外覆写对话框：改期、改时间/文案、单次完成、单次跳过或恢复原规律。 */
import { reactive, watch } from "vue";
import type {
  ScheduleCertainty,
  ScheduleExceptionPutRequest,
  ScheduleOccurrence,
  ScheduleSlotKey,
  ScheduleTimeMode,
} from "../../api/types";
import { useEscapeClose } from "../../composables/useEscapeClose";
import DialogTransition from "../../components/DialogTransition.vue";
import UiSelect from "../../components/UiSelect.vue";

const ACTION_OPTIONS = [
  { value: "override", label: "临时修改（改期 / 改时间 / 改内容）" },
  { value: "done", label: "仅标记这一次已完成" },
  { value: "cancelled", label: "仅取消这一次（跳过当天）" },
];

const CERTAINTY_OPTIONS = [
  { value: "confirmed", label: "已敲定" },
  { value: "tentative", label: "暂定" },
];

const TIME_MODE_OPTIONS = [
  { value: "slot", label: "作息时段" },
  { value: "exact", label: "具体时刻" },
  { value: "all_day", label: "全天" },
];

const SLOT_OPTIONS: Array<{ key: Exclude<ScheduleSlotKey, "">; label: string }> = [
  { key: "morning", label: "上午" },
  { key: "afternoon", label: "下午" },
  { key: "evening", label: "晚上" },
  { key: "late_night", label: "深夜" },
];

const props = defineProps<{
  visible: boolean;
  occurrence: ScheduleOccurrence | null;
  busy?: boolean;
}>();

const emit = defineEmits<{
  close: [];
  submit: [payload: ScheduleExceptionPutRequest];
  restore: [];
}>();

useEscapeClose(() => props.visible, () => emit("close"));

const form = reactive({
  action: "override" as "override" | "cancelled" | "done",
  overrideDate: "",
  title: "",
  notes: "",
  timeMode: "slot" as ScheduleTimeMode,
  slotKey: "evening" as ScheduleSlotKey,
  startTime: "20:00",
  endTime: "",
  certainty: "confirmed" as ScheduleCertainty,
});

watch(
  () => props.visible,
  (visible) => {
    if (!visible || !props.occurrence) return;
    const occ = props.occurrence;
    form.action = occ.status === "cancelled" ? "cancelled" : occ.status === "done" ? "done" : "override";
    form.overrideDate = occ.date_key;
    form.title = occ.title;
    form.notes = occ.notes;
    form.timeMode = occ.time_mode;
    form.slotKey = occ.slot_key || "evening";
    form.startTime = occ.start_time || "20:00";
    form.endTime = occ.end_time || "";
    form.certainty = occ.certainty;
  },
);

function submit(): void {
  if (!props.occurrence) return;
  if (form.action !== "override") {
    emit("submit", { action: form.action });
    return;
  }
  emit("submit", {
    action: "override",
    override_date: form.overrideDate !== props.occurrence.original_date ? form.overrideDate : null,
    override_title: form.title.trim(),
    override_notes: form.notes.trim(),
    override_time_mode: form.timeMode,
    override_slot_key: form.timeMode === "slot" ? form.slotKey || "evening" : "",
    override_start_time: form.timeMode === "exact" ? form.startTime.trim() : "",
    override_end_time: form.timeMode === "exact" ? form.endTime.trim() : "",
    override_certainty: form.certainty,
  });
}
</script>

<style scoped>
.exc-dialog {
  width: min(500px, 94vw);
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

.row-between {
  justify-content: space-between;
}
</style>
