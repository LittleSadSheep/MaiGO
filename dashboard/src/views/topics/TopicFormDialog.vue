<template>
  <DialogTransition>
    <div v-if="visible" class="dialog-mask" @click.self="emit('close')">
      <div class="dialog dialog-wide" role="dialog" aria-modal="true" aria-label="添加见闻或待聊话题">
        <h3>添加见闻 / 话题</h3>
        <form class="stack" @submit.prevent="submit">
          <label class="field">
            <span class="field-label">标题</span>
            <input v-model="form.title" required maxlength="120" placeholder="例如：某乐队香港演唱会定档 / 群友近况" />
          </label>
          <label class="field">
            <span class="field-label">见闻概要</span>
            <textarea v-model="form.summary" required maxlength="1000" rows="3" placeholder="客观写清发生了什么、是谁或哪边的消息"></textarea>
          </label>
          <div class="two-col">
            <label class="field">
              <span class="field-label">视角归属</span>
              <UiSelect v-model="form.scopeType" :options="SCOPE_OPTIONS" aria-label="视角归属" />
            </label>
            <label class="field">
              <span class="field-label">信源可信度</span>
              <UiSelect v-model="form.epistemic" :options="EPISTEMIC_OPTIONS" aria-label="信源可信度" />
            </label>
          </div>
          <p v-if="scopeNotice" class="hint">{{ scopeNotice }}</p>
          <div class="two-col">
            <label class="field">
              <span class="field-label">事件日期（可选，进入外界时间轴）</span>
              <input v-model="form.eventDate" type="date" />
            </label>
            <label class="field">
              <span class="field-label">时段或补充时间（可选）</span>
              <input v-model="form.eventTimeLabel" maxlength="64" placeholder="如 19:00 / 晚间 / 上旬" />
            </label>
          </div>
          <div class="two-col">
            <label class="field">
              <span class="field-label">来源平台</span>
              <UiSelect v-model="form.sourcePlatform" :options="PLATFORM_OPTIONS" aria-label="来源平台" />
            </label>
            <label class="field">
              <span class="field-label">出处/发布者（可选）</span>
              <input v-model="form.sourceAuthor" maxlength="120" placeholder="例如：官方账号 / 某媒体" />
            </label>
          </div>
          <label class="field">
            <span class="field-label">兴趣标签（可选，逗号或空格分隔）</span>
            <input v-model="form.tagsText" maxlength="200" placeholder="例如：二次元乐队, 演唱会, 音乐" />
          </label>
          <label class="field">
            <span class="field-label">原始链接（可选）</span>
            <input v-model="form.sourceUrl" type="url" maxlength="1024" placeholder="https://..." />
          </label>
          <label class="field">
            <span class="field-label">麦麦的想法或切入点（可选）</span>
            <textarea v-model="form.reaction" maxlength="1000" rows="2" placeholder="她的主观评价或聊天切入点"></textarea>
          </label>
          <div class="two-col">
            <label class="field">
              <span class="field-label">来源端</span>
              <UiSelect v-model="form.sourceBranch" :options="branchSelectOptions" aria-label="来源端" />
            </label>
            <label class="field">
              <span class="field-label">可见范围</span>
              <UiSelect v-model="form.visibility" :options="VISIBILITY_OPTIONS" aria-label="可见范围" />
            </label>
          </div>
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
/** 添加见闻与待聊话题的对话框。字段与长度限制对齐后端 TopicCreateIn。 */
import { computed, reactive, watch } from "vue";
import type { SightingEpistemic, SightingScopeType } from "../../api/types";
import { useEscapeClose } from "../../composables/useEscapeClose";
import DialogTransition from "../../components/DialogTransition.vue";
import UiSelect from "../../components/UiSelect.vue";

const SCOPE_OPTIONS = [
  { value: "world", label: "外界资讯（公共新闻/演出/热梗）" },
  { value: "peer", label: "群友近况（仅限本端/原群）" },
  { value: "self", label: "本人见闻（麦麦自身经历延展）" },
];

const EPISTEMIC_OPTIONS = [
  { value: "confirmed", label: "已证实 / 官方公告" },
  { value: "tentative", label: "待定 / 口述计划" },
  { value: "rumor", label: "小道传闻 / 未证实" },
];

const PLATFORM_OPTIONS = [
  { value: "manual", label: "手动录入" },
  { value: "bilibili", label: "B站" },
  { value: "x", label: "X" },
  { value: "rss", label: "订阅源" },
  { value: "qq", label: "QQ群" },
  { value: "live", label: "直播间" },
  { value: "minecraft", label: "Minecraft" },
];

const VISIBILITY_OPTIONS = [
  { value: "public", label: "公开" },
  { value: "group", label: "群聊" },
  { value: "private", label: "私聊" },
];

export interface TopicFormPayload {
  title: string;
  summary: string;
  reaction: string;
  sourceBranch: string;
  visibility: "public" | "group" | "private";
  scopeType: SightingScopeType;
  epistemic: SightingEpistemic;
  eventDate: string | null;
  eventTimeLabel: string;
  sourcePlatform: string;
  sourceAuthor: string;
  sourceUrl: string;
  tags: string[];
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

const branchSelectOptions = computed(() => props.branchOptions.map((opt) => ({ value: opt.branchId, label: opt.label })));

const form = reactive({
  title: "",
  summary: "",
  reaction: "",
  sourceBranch: "operator",
  visibility: "public" as "public" | "group" | "private",
  scopeType: "world" as SightingScopeType,
  epistemic: "confirmed" as SightingEpistemic,
  eventDate: "",
  eventTimeLabel: "",
  sourcePlatform: "manual",
  sourceAuthor: "",
  sourceUrl: "",
  tagsText: "",
});

const scopeNotice = computed(() => {
  if (form.scopeType === "peer") {
    return "群友近况会自动限制为群聊可见且禁止跨端外传，避免在直播间或别的群聊到他人私事。";
  }
  if (form.epistemic === "rumor") {
    return "小道传闻会强制带未证实口吻、不推去公开直播间播报，也不会反哺麦麦的长期偏好。";
  }
  if (form.eventDate) {
    return "填了事件日期后会同步出现在日程页的「外界节点」中，但不计入麦麦本人的已定排期。";
  }
  return "";
});

watch(
  () => form.scopeType,
  (scope) => {
    if (scope === "peer" && form.visibility === "public") {
      form.visibility = "group";
    }
  },
);

watch(
  () => props.visible,
  (visible) => {
    if (!visible) return;
    form.title = "";
    form.summary = "";
    form.reaction = "";
    form.sourceBranch = props.branchOptions[0]?.branchId ?? "operator";
    form.visibility = "public";
    form.scopeType = "world";
    form.epistemic = "confirmed";
    form.eventDate = "";
    form.eventTimeLabel = "";
    form.sourcePlatform = "manual";
    form.sourceAuthor = "";
    form.sourceUrl = "";
    form.tagsText = "";
  },
);

function parseTags(raw: string): string[] {
  return raw
    .split(/[,，、;\s]+/)
    .map((s) => s.trim())
    .filter(Boolean)
    .slice(0, 8);
}

function submit(): void {
  emit("submit", {
    title: form.title.trim(),
    summary: form.summary.trim(),
    reaction: form.reaction.trim(),
    sourceBranch: form.sourceBranch,
    visibility: form.visibility,
    scopeType: form.scopeType,
    epistemic: form.epistemic,
    eventDate: form.eventDate.trim() || null,
    eventTimeLabel: form.eventTimeLabel.trim(),
    sourcePlatform: form.sourcePlatform,
    sourceAuthor: form.sourceAuthor.trim(),
    sourceUrl: form.sourceUrl.trim(),
    tags: parseTags(form.tagsText),
  });
}
</script>

<style scoped>
.dialog-wide {
  max-width: 560px;
}

.two-col {
  display: grid;
  grid-template-columns: minmax(0, 1fr) minmax(0, 1fr);
  gap: 10px;
}

@media (max-width: 560px) {
  .two-col {
    grid-template-columns: minmax(0, 1fr);
  }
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

.hint {
  margin: 0;
  font-size: var(--font-size-xs);
  color: var(--amber);
}
</style>
