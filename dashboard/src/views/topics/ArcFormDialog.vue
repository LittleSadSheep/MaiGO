<template>
  <DialogTransition>
    <div v-if="visible" class="dialog-mask" @click.self="emit('close')">
      <div class="dialog" role="dialog" aria-modal="true" :aria-label="isUpdate ? '更新主线进展' : '添加持续主线'">
        <h3>{{ isUpdate ? "更新进展" : "添加主线" }}</h3>
        <form class="stack" @submit.prevent="submit">
          <template v-if="!isUpdate">
            <label class="field">
              <span class="field-label">标题</span>
              <input v-model="form.title" required maxlength="120" placeholder="主线标题" />
            </label>
            <label class="field">
              <span class="field-label">对外公开时的概要（可选）</span>
              <textarea v-model="form.publicSummary" maxlength="1000" rows="2"
                placeholder="公开场合用的概要，留空则用内部概要"></textarea>
            </label>
            <label class="field">
              <span class="field-label">存档标识（可选）</span>
              <input v-model="form.saveId" maxlength="128" placeholder="游戏存档标识，例如 save-lighthouse-01" />
            </label>
            <label class="field">
              <span class="field-label">可见范围</span>
              <UiSelect v-model="form.visibility" :options="VISIBILITY_OPTIONS" aria-label="可见范围" />
            </label>
          </template>
          <label class="field">
            <span class="field-label">概要</span>
            <textarea v-model="form.summary" required maxlength="1000" rows="3" placeholder="目前进展到哪一步"></textarea>
          </label>
          <label class="field">
            <span class="field-label">状态标注（可选）</span>
            <input v-model="form.moodHint" maxlength="80" placeholder="例如：顺利、等材料" />
          </label>
          <div class="row row-end">
            <button class="btn btn-quiet" type="button" @click="emit('close')">取消</button>
            <button class="btn btn-ink" type="submit" :disabled="busy">{{ isUpdate ? "保存" : "添加" }}</button>
          </div>
        </form>
      </div>
    </div>
  </DialogTransition>
</template>

<script setup lang="ts">
/** 添加与更新持续主线共用的对话框。字段与长度限制照后端 LifeArcCreateIn /
 * LifeArcPatchIn；更新模式只开放概要和状态标注（后端可改的字段里这两项最常用），
 * 标题、公开概要暂不做就地编辑。 */
import { computed, reactive, watch } from "vue";
import type { LifeArc } from "../../api/types";
import { useEscapeClose } from "../../composables/useEscapeClose";
import DialogTransition from "../../components/DialogTransition.vue";
import UiSelect from "../../components/UiSelect.vue";

const VISIBILITY_OPTIONS = [
  { value: "public", label: "公开" },
  { value: "group", label: "群聊" },
  { value: "private", label: "私聊" },
];

export interface ArcFormPayload {
  title: string;
  summary: string;
  publicSummary: string;
  visibility: "public" | "group" | "private";
  saveId: string | null;
  moodHint: string;
}

const props = defineProps<{
  visible: boolean;
  /** 传入即更新模式：只显示概要与状态标注两个字段。 */
  arc?: LifeArc | null;
  busy?: boolean;
}>();

const emit = defineEmits<{
  close: [];
  submit: [payload: ArcFormPayload];
}>();

useEscapeClose(() => props.visible, () => emit("close"));

const isUpdate = computed(() => props.arc !== null && props.arc !== undefined);

const form = reactive({
  title: "",
  summary: "",
  publicSummary: "",
  visibility: "public" as "public" | "group" | "private",
  saveId: "",
  moodHint: "",
});

// 打开时按模式填初值：更新模式带出该主线现状，创建模式清空。
watch(
  () => props.visible,
  (visible) => {
    if (!visible) return;
    if (props.arc) {
      form.title = props.arc.title;
      form.summary = props.arc.summary;
      form.publicSummary = props.arc.public_summary;
      form.saveId = props.arc.save_id ?? "";
      form.moodHint = props.arc.mood_hint;
    } else {
      form.title = "";
      form.summary = "";
      form.publicSummary = "";
      form.visibility = "public";
      form.saveId = "";
      form.moodHint = "";
    }
  },
);

function submit(): void {
  const saveId = form.saveId.trim();
  emit("submit", {
    title: form.title.trim(),
    summary: form.summary.trim(),
    publicSummary: form.publicSummary.trim(),
    visibility: form.visibility,
    saveId: saveId ? saveId : null,
    moodHint: form.moodHint.trim(),
  });
}
</script>

<style scoped>
.field {
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.field-label {
  font-size: var(--font-size-sm);
  color: var(--ink2);
}
</style>
