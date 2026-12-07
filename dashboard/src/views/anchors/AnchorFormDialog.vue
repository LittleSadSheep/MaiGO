<template>
  <DialogTransition>
    <div v-if="visible" class="dialog-mask" @click.self="emit('close')">
      <div class="dialog" role="dialog" aria-modal="true" aria-label="手动添加言行">
        <h3>手动添加一条</h3>
        <form class="stack" @submit.prevent="submit">
          <label class="field">
            <span class="field-label">类型</span>
            <UiSelect v-model="form.anchorType" :options="ANCHOR_TYPE_OPTIONS" aria-label="类型" />
          </label>
          <label class="field">
            <span class="field-label">概括</span>
            <input v-model="form.content" required maxlength="500" placeholder="用一句话概括这条言行" />
          </label>
          <label class="field">
            <span class="field-label">原话</span>
            <textarea v-model="form.verbatim" required maxlength="2000" rows="3"
              placeholder="她本人的原话，只收本人说过的话"></textarea>
          </label>
          <label class="field">
            <span class="field-label">在哪个端说的</span>
            <UiSelect v-model="form.branchId" :options="branchSelectOptions" aria-label="在哪个端说的" />
          </label>
          <label class="field">
            <span class="field-label">可见范围</span>
            <UiSelect v-model="form.visibility" :options="VISIBILITY_OPTIONS" aria-label="可见范围" />
          </label>
          <label class="field">
            <span class="field-label">存档标识（可选）</span>
            <input v-model="form.saveId" maxlength="128" placeholder="游戏存档标识，例如 save-lighthouse-01" />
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
/** 手动添加观点与约定的对话框。字段的内部值与长度限制照后端 AnchorCreateIn；
 * 提交只向上抛载荷，发请求与报错提示由页面统一走 useAction。 */
import { computed, reactive, watch } from "vue";
import { useEscapeClose } from "../../composables/useEscapeClose";
import DialogTransition from "../../components/DialogTransition.vue";
import UiSelect from "../../components/UiSelect.vue";

const ANCHOR_TYPE_OPTIONS = [
  { value: "promise", label: "约定" },
  { value: "stance", label: "观点" },
];

const VISIBILITY_OPTIONS = [
  { value: "public", label: "公开" },
  { value: "group", label: "群聊" },
  { value: "private", label: "私聊" },
];

/** 可见范围的内部取值，与后端 Literal 一致。 */
export type VisibilityValue = "public" | "group" | "private";

/** 下拉用的端选项：branchId 是内部标识，label 是界面上的中文名。 */
export interface BranchOption {
  branchId: string;
  label: string;
}

/** 提交给父组件的载荷；saveId 为空字符串时父组件转成 null。 */
export interface AnchorFormPayload {
  anchorType: "promise" | "stance";
  content: string;
  verbatim: string;
  branchId: string;
  visibility: VisibilityValue;
  saveId: string | null;
}

const props = defineProps<{
  visible: boolean;
  branchOptions: BranchOption[];
  /** 父组件的写操作运行中时禁用提交按钮。 */
  busy?: boolean;
}>();

const emit = defineEmits<{
  close: [];
  submit: [payload: AnchorFormPayload];
}>();

useEscapeClose(() => props.visible, () => emit("close"));

const branchSelectOptions = computed(() => props.branchOptions.map((opt) => ({ value: opt.branchId, label: opt.label })));

const form = reactive({
  anchorType: "promise" as "promise" | "stance",
  content: "",
  verbatim: "",
  branchId: "operator",
  visibility: "public" as VisibilityValue,
  saveId: "",
});

// 每次打开都回到空白状态，避免上一次未提交的输入残留到下一次。
watch(
  () => props.visible,
  (visible) => {
    if (!visible) return;
    form.anchorType = "promise";
    form.content = "";
    form.verbatim = "";
    form.branchId = props.branchOptions[0]?.branchId ?? "operator";
    form.visibility = "public";
    form.saveId = "";
  },
);

function submit(): void {
  const saveId = form.saveId.trim();
  emit("submit", {
    anchorType: form.anchorType,
    content: form.content.trim(),
    verbatim: form.verbatim.trim(),
    branchId: form.branchId,
    visibility: form.visibility,
    saveId: saveId ? saveId : null,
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
