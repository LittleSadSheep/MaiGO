<template>
  <DialogTransition>
    <div v-if="visible" class="dialog-mask" @click.self="emit('close')">
      <div class="dialog" role="dialog" aria-modal="true" aria-label="添加待聊话题">
        <h3>添加话题</h3>
        <form class="stack" @submit.prevent="submit">
          <label class="field">
            <span class="field-label">标题</span>
            <input v-model="form.title" required maxlength="120" placeholder="话题标题" />
          </label>
          <label class="field">
            <span class="field-label">概要</span>
            <textarea v-model="form.summary" required maxlength="1000" rows="3" placeholder="见闻概要"></textarea>
          </label>
          <label class="field">
            <span class="field-label">想法或评价（可选）</span>
            <textarea v-model="form.reaction" maxlength="1000" rows="2" placeholder="她的主观评价或补充感想"></textarea>
          </label>
          <label class="field">
            <span class="field-label">来源端</span>
            <select v-model="form.sourceBranch">
              <option v-for="opt in branchOptions" :key="opt.branchId" :value="opt.branchId">{{ opt.label }}</option>
            </select>
          </label>
          <label class="field">
            <span class="field-label">可见范围</span>
            <select v-model="form.visibility">
              <option value="public">公开</option>
              <option value="group">群聊</option>
              <option value="private">私聊</option>
            </select>
          </label>
          <div class="row row-end">
            <button class="btn btn-quiet" type="button" @click="emit('close')">取消</button>
            <button class="btn btn-ink" type="submit" :disabled="busy">添加</button>
          </div>
        </form>
      </div>
    </div>
  </DialogTransition>
</template>

<script setup lang="ts">
/** 添加待聊话题的对话框。字段与长度限制照后端 TopicCreateIn；
 * 存活期用后端配置的默认值（缺省 3 天），这里不给存活期输入框。 */
import { reactive, watch } from "vue";
import { useEscapeClose } from "../../composables/useEscapeClose";
import DialogTransition from "../../components/DialogTransition.vue";

export interface TopicFormPayload {
  title: string;
  summary: string;
  reaction: string;
  sourceBranch: string;
  visibility: "public" | "group" | "private";
}

const props = defineProps<{
  visible: boolean;
  branchOptions: Array<{ branchId: string; label: string }>;
  busy?: boolean;
}>();

const emit = defineEmits<{
  close: [];
  submit: [payload: TopicFormPayload];
}>();

useEscapeClose(() => props.visible, () => emit("close"));

const form = reactive({
  title: "",
  summary: "",
  reaction: "",
  sourceBranch: "operator",
  visibility: "public" as "public" | "group" | "private",
});

// 每次打开都回到空白状态，避免上一次未提交的输入残留到下一次。
watch(
  () => props.visible,
  (visible) => {
    if (!visible) return;
    form.title = "";
    form.summary = "";
    form.reaction = "";
    form.sourceBranch = props.branchOptions[0]?.branchId ?? "operator";
    form.visibility = "public";
  },
);

function submit(): void {
  emit("submit", {
    title: form.title.trim(),
    summary: form.summary.trim(),
    reaction: form.reaction.trim(),
    sourceBranch: form.sourceBranch,
    visibility: form.visibility,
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
