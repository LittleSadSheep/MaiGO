<template>
  <DialogTransition>
    <div v-if="visible" class="dialog-mask" @click.self="close">
      <div class="dialog" role="dialog" aria-modal="true" aria-label="快捷录入">
        <h3>快捷录入</h3>
        <p class="muted dialog-lede">补记单条日常浏览、笔记、发言或游戏高光。</p>
        <form class="stack" @submit.prevent="submit">
          <div class="row">
            <UiSelect v-model="form.kind" :options="KIND_OPTIONS" aria-label="录入种类" />
            <UiSelect v-model="form.visibility" :options="VISIBILITY_OPTIONS" aria-label="可见范围" />
          </div>
          <!-- 算在哪个端：缺省是手动录入；选了某个端，这条记录就画在那个端的行上 -->
          <label class="field">
            <span class="field-label">算在哪个端</span>
            <UiSelect v-model="form.branch_id" :options="branchSelectOptions" aria-label="算在哪个端" />
          </label>
          <input v-model="form.save_id" placeholder="存档标识（可选）" aria-label="存档标识" />
          <input v-model="form.content" placeholder="事件内容或浏览摘要" required aria-label="内容" />
          <input v-model="form.reaction" placeholder="主观评价或备注（可选）" aria-label="主观评价" />
          <div class="row row-between">
            <label class="row muted clickable-label">
              <input v-model="form.synthesize_now" type="checkbox" />
              录入后立即整理进时间线
            </label>
            <div class="row">
              <button class="btn btn-quiet" type="button" @click="close">取消</button>
              <button class="btn btn-ink" type="submit" :disabled="running">{{ running ? "写入中…" : "保存记录" }}</button>
            </div>
          </div>
        </form>
      </div>
    </div>
  </DialogTransition>
</template>

<script setup lang="ts">
/** 快捷录入对话框：补记一条没被各端自动记下的日常，提交到 /dashboard/quick-note；由顶栏按钮打开。
 * 端的下拉选项由顶栏传入（登记过的各端加“手动”），不用手敲分支标识。
 * 保存失败时不清空表单也不关闭，保留已填的内容以便重试。 */
import { computed, reactive } from "vue";
import { submitQuickNote } from "../api/endpoints";
import type { QuickNoteRequest } from "../api/types";
import { useAction } from "../composables/useAction";
import { useEscapeClose } from "../composables/useEscapeClose";
import DialogTransition from "./DialogTransition.vue";
import UiSelect from "./UiSelect.vue";

const KIND_OPTIONS = [
  { value: "browsed", label: "浏览见闻" },
  { value: "note", label: "日常笔记" },
  { value: "speech", label: "本人发言" },
  { value: "game_moment", label: "游戏高光" },
];

const VISIBILITY_OPTIONS = [
  { value: "public", label: "公开" },
  { value: "group", label: "群聊" },
  { value: "private", label: "私聊" },
];

const props = defineProps<{
  visible: boolean;
  /** “算在哪个端”的选项：id 是分支标识，label 是界面上的中文名。 */
  branchOptions: Array<{ id: string; label: string }>;
}>();

const emit = defineEmits<{
  close: [];
  /** 保存成功后通知父级（例如刷新时间线）。 */
  saved: [];
}>();

useEscapeClose(() => props.visible, close);

const branchSelectOptions = computed(() => props.branchOptions.map((opt) => ({ value: opt.id, label: opt.label })));

const form = reactive({
  kind: "browsed" as QuickNoteRequest["kind"],
  visibility: "public" as QuickNoteRequest["visibility"],
  // 留空的分支标识由后端记为手动录入（operator）
  branch_id: "operator",
  save_id: "",
  content: "",
  reaction: "",
  synthesize_now: true,
});

const { running, run } = useAction();

function close(): void {
  emit("close");
}

async function submit(): Promise<void> {
  // run 失败时返回 undefined 且不抛错，此时不清空表单、不发 saved、不关对话框。
  const result = await run(
    () =>
      submitQuickNote({
        kind: form.kind,
        visibility: form.visibility,
        branch_id: form.branch_id.trim() || "operator",
        save_id: form.save_id.trim() || null,
        content: form.content,
        reaction: form.reaction,
        synthesize_now: form.synthesize_now,
      }),
    { actionName: "快捷录入", successMessage: "已录入" },
  );
  if (!result) return;
  form.content = "";
  form.reaction = "";
  emit("saved");
  close();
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
