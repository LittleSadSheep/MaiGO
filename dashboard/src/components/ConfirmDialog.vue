<template>
  <!-- 遮罩淡入淡出，面板从触发它的那一点长出来、关掉时回到那一点。 -->
  <DialogTransition>
    <div v-if="visible" class="dialog-mask" @click.self="cancel">
      <div class="dialog" role="dialog" aria-modal="true" :aria-label="title">
        <h3>{{ title }}</h3>
        <div class="muted dialog-message">{{ message }}</div>
        <div class="row row-end">
          <button class="btn btn-quiet" type="button" @click="cancel">取消</button>
          <button class="btn btn-danger" type="button" @click="confirm">{{ confirmLabel }}</button>
        </div>
      </div>
    </div>
  </DialogTransition>
</template>

<script setup lang="ts">
/** 确认对话框：破坏性操作（删除、清空、遗忘）统一先经这里确认再执行。
 * 按键盘 Esc 等同取消。挂载示例：
 * <ConfirmDialog :visible="b" title="删除主线" :message="…" confirm-label="删除"
 *   @confirm="doDelete" @cancel="b = false" />
 */
import { onUnmounted, watch } from "vue";
import DialogTransition from "./DialogTransition.vue";

const props = defineProps<{
  visible: boolean;
  title: string;
  message: string;
  /** 确认按钮的文字，按操作语义写（例如“删除”），缺省为“确认”。 */
  confirmLabel?: string;
}>();

const emit = defineEmits<{
  confirm: [];
  cancel: [];
}>();

function confirm(): void {
  emit("confirm");
}

function cancel(): void {
  emit("cancel");
}

function handleKeydown(event: KeyboardEvent): void {
  if (event.key === "Escape") cancel();
}

// 只在对话框可见时监听 Esc，避免开着别的浮层时误关。
watch(
  () => props.visible,
  (visible) => {
    if (visible) window.addEventListener("keydown", handleKeydown);
    else window.removeEventListener("keydown", handleKeydown);
  },
  { immediate: true },
);
onUnmounted(() => window.removeEventListener("keydown", handleKeydown));
</script>
