<template>
  <DialogTransition>
    <div v-if="visible" class="dialog-mask" @click.self="emit('close')">
      <div class="dialog">
        <h3>记录导出</h3>
        <p class="muted dialog-lede">
          按天数与可见范围导出 Markdown 日常记录文本。这里的可见范围只决定导出文件本身包含哪些内容，和看板页面显示什么无关。
        </p>
        <div class="row">
          <UiSelect v-model="days" :options="DAYS_OPTIONS" aria-label="导出天数" />
          <UiSelect v-model="visibility" :options="VISIBILITY_OPTIONS" aria-label="导出可见范围" />
          <button class="btn btn-ink" type="button" :disabled="running" @click="generate">
            {{ running ? "生成中…" : "生成" }}
          </button>
          <button v-if="markdown.length > 0" class="btn" type="button" :disabled="running" @click="copyMarkdown">
            {{ copied ? "已复制" : "复制全文" }}
          </button>
        </div>
        <!-- 生成结果出现时淡入，不让一大块文字凭空跳出来。 -->
        <Transition name="fade">
          <pre v-if="markdown.length > 0" class="preview">{{ markdown }}</pre>
          <p v-else class="muted">点击“生成”按所选天数与可见范围输出记录文本。</p>
        </Transition>
        <div class="row row-end">
          <button class="btn btn-quiet" type="button" @click="emit('close')">关闭</button>
        </div>
      </div>
    </div>
  </DialogTransition>
</template>

<script setup lang="ts">
/** 记录导出对话框：选天数与可见范围，调 exportDiary 生成 Markdown，可复制全文。
 * 导出以当前查看的作息日为终点日。 */
import { ref } from "vue";
import { exportDiary } from "../../api/endpoints";
import { useAction } from "../../composables/useAction";
import { useEscapeClose } from "../../composables/useEscapeClose";
import { useMessages } from "../../composables/useMessages";
import DialogTransition from "../../components/DialogTransition.vue";
import UiSelect from "../../components/UiSelect.vue";

const DAYS_OPTIONS = [
  { value: 1, label: "最近 1 天" },
  { value: 3, label: "最近 3 天" },
  { value: 7, label: "最近 7 天" },
];

const VISIBILITY_OPTIONS = [
  { value: "public", label: "公开" },
  { value: "group", label: "群聊" },
  { value: "private", label: "私聊（完整含私聊）" },
];

const props = defineProps<{
  visible: boolean;
  /** 当前查看的作息日（YYYY-MM-DD）；为空时后端按今天处理。 */
  dayKey: string;
}>();

const emit = defineEmits<{ close: [] }>();

useEscapeClose(() => props.visible, () => emit("close"));

const days = ref<number>(1);
const visibility = ref<"public" | "group" | "private">("public");
const markdown = ref<string>("");
const copied = ref<boolean>(false);

const { running, run } = useAction();
const { showError, showSuccess } = useMessages();

async function generate(): Promise<void> {
  const res = await run(
    () =>
      exportDiary({
        day_key: props.dayKey || undefined,
        days: days.value,
        target_visibility: visibility.value,
      }),
    { actionName: "记录导出" },
  );
  if (res) {
    markdown.value = res.markdown;
    copied.value = false;
  }
}

async function copyMarkdown(): Promise<void> {
  if (markdown.value.length === 0) return;
  try {
    await navigator.clipboard.writeText(markdown.value);
    copied.value = true;
    showSuccess("记录全文已复制到剪贴板");
  } catch (error) {
    console.error("[记录导出] 复制失败", error);
    showError("复制失败：浏览器没有给剪贴板权限");
  }
}
</script>

<style scoped>
.preview {
  margin: 12px 0 0;
  padding: 12px 14px;
  background: var(--soft);
  border: 1px solid var(--rule);
  border-radius: var(--radius);
  max-height: 320px;
  overflow-y: auto;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  font-family: var(--font-sans);
  font-size: var(--font-size-sm);
  line-height: 1.7;
}
</style>
