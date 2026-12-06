<template>
  <article class="msg" :class="{ unread: unreadCount > 0 }">
    <header class="msg-head">
      <time class="msg-time">{{ formatMs(message.created_at_ms) }}</time>
      <span :title="branchName(message.source_branch)"><SourceMark :branch-id="message.source_branch" /></span>
      <b class="msg-source">{{ branchName(message.source_branch) }}</b>
      <span class="tag">{{ eventKindLabel(message.kind) }}</span>
      <span class="tag">{{ visibilityLabel(message.visibility) }}</span>
      <!-- 黄色标签只给"要你处理"的事：还有端没读的留言正属于此 -->
      <span v-if="unreadCount > 0" class="tag tag-amber">{{ unreadCount }} 个端未读</span>
      <span v-else class="hint msg-done">都已读</span>
    </header>

    <p class="msg-summary">{{ message.summary }}</p>
    <!-- 想法与原话有才显示；原话用楷体并与概括在样式上分开 -->
    <p v-if="message.reaction" class="msg-reaction">{{ message.reaction }}</p>
    <p v-if="message.verbatim" class="speech msg-verbatim">{{ message.verbatim }}</p>

    <!-- 点名与已读：每个被点名的端一格，读没读一眼可见 -->
    <div v-if="message.targets.length" class="msg-targets">
      <span class="hint targets-title">点名</span>
      <span v-for="target in message.targets" :key="target.target_branch" class="target">
        <SourceMark :branch-id="target.target_branch" />
        <span class="target-name">{{ branchName(target.target_branch) }}</span>
        <span v-if="target.read_at_ms !== null" class="hint">已读 · {{ formatMs(target.read_at_ms) }}</span>
        <span v-else class="target-unread">{{ waitingText }}</span>
      </span>
    </div>

    <!-- 材料：链接直接可点；图片只在展开详情后才取，见 BoardImageThumb -->
    <div v-if="linkMaterials.length" class="msg-links">
      <template v-for="(material, index) in linkMaterials" :key="index">
        <a v-if="isWebLink(material.url)" :href="material.url" target="_blank" rel="noreferrer">
          {{ material.title || material.url }}
        </a>
        <span v-else>{{ material.title || material.url }}</span>
      </template>
    </div>

    <!-- 展开详情只服务附图：没有附图的留言不显示按钮 -->
    <div v-if="imageMaterials.length" class="msg-detail">
      <button class="btn btn-quiet" type="button" @click="expanded = !expanded">
        {{ expanded ? "收起附图" : `看附图（${imageMaterials.length} 张）` }}
      </button>
      <div v-if="expanded" class="msg-images">
        <BoardImageThumb
          v-for="(material, index) in imageMaterials"
          :key="index"
          :material-id="material.material_id ?? 0"
          @enlarge="(url) => emit('enlarge', url)"
        />
      </div>
    </div>
  </article>
</template>

<script setup lang="ts">
/** 一条留言的卡片：谁贴的、几点、内容、点名了谁、谁读了、材料。
 * 附图的取回与释放收在 BoardImageThumb 里，展开才挂载、折起即卸载。 */
import { computed, ref } from "vue";
import type { BoardMessage, BoardMaterial } from "../../api/types";
import { branchName, eventKindLabel, visibilityLabel } from "../../constants/labels";
import { formatMs } from "../../api/client";
import SourceMark from "../../components/SourceMark.vue";
import BoardImageThumb from "./BoardImageThumb.vue";

const props = defineProps<{
  message: BoardMessage;
  /** 服务端的当前时间（毫秒），算"等了多久"用它，不用本机时钟。 */
  nowMs: number;
}>();

const emit = defineEmits<{
  /** 点了某张附图的缩略图：把对象地址交给页面放大显示。 */
  (e: "enlarge", objectUrl: string): void;
}>();

/** 详情是否展开：展开才渲染附图缩略图，折起即释放。 */
const expanded = ref<boolean>(false);

/** 还没读的端的个数：决定头部黄色标签。 */
const unreadCount = computed<number>(() => props.message.targets.filter((t) => t.read_at_ms === null).length);

/** 链接与图片分开：链接常驻可点，图片要展开详情才取。 */
const linkMaterials = computed<BoardMaterial[]>(() => props.message.materials.filter((m) => m.kind === "link"));
const imageMaterials = computed<BoardMaterial[]>(() =>
  props.message.materials.filter((m) => m.kind === "image" && m.material_id !== null),
);

/** 等了多久：按小时说到 48 小时，再长按天数说；间隔不足一小时说"等了不到 1 小时"。 */
const waitingText = computed<string>(() => {
  const diffMs = Math.max(0, props.nowMs - props.message.created_at_ms);
  const hours = Math.floor(diffMs / 3_600_000);
  if (hours < 1) return "未读 · 等了不到 1 小时";
  if (hours < 48) return `未读 · 等了 ${hours} 小时`;
  return `未读 · 等了 ${Math.floor(hours / 24)} 天`;
});

/** 只有网页地址才渲染成可点的链接；后端已经不收别的协议，这里是第二道，不当链接就只当文字显示。 */
function isWebLink(url: string): boolean {
  return /^https?:\/\//i.test(url.trim());
}
</script>

<style scoped>
.msg {
  padding: 12px 0;
  border-top: 1px solid var(--rule);
}

/* 还有端没读的留言：左侧一条黄色侧线，扫一眼列表就能定位 */
.msg.unread {
  box-shadow: inset 3px 0 0 var(--amber-dot);
  padding-left: 10px;
}

.msg-head {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 6px 10px;
}

.msg-time {
  color: var(--ink2);
  font-size: var(--font-size-sm);
}

.msg-source {
  font-weight: 650;
}

.msg-done {
  white-space: nowrap;
}

.msg-summary {
  margin: 4px 0 0;
  min-width: 0;
  overflow-wrap: anywhere;
}

.msg-reaction {
  margin: 4px 0 0;
  color: var(--ink2);
  font-size: var(--font-size-sm);
  overflow-wrap: anywhere;
}

.msg-verbatim {
  margin: 8px 0 0;
  padding: 8px 12px;
  border-left: 2px solid var(--rule);
  background: var(--paper);
  border-radius: 0 var(--radius) var(--radius) 0;
  overflow-wrap: anywhere;
}

.msg-targets {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 4px 14px;
  margin-top: 8px;
}

.targets-title {
  white-space: nowrap;
}

.target {
  display: inline-flex;
  align-items: baseline;
  gap: 6px;
  font-size: var(--font-size-sm);
}

.target-name {
  font-weight: 600;
}

.target-unread {
  color: var(--amber);
  font-size: var(--font-size-xs);
  font-weight: 600;
}

.msg-links {
  display: flex;
  flex-direction: column;
  gap: 2px;
  margin-top: 8px;
  font-size: var(--font-size-sm);
  min-width: 0;
}

.msg-links a {
  color: var(--ink);
  overflow-wrap: anywhere;
}

.msg-detail {
  margin-top: 8px;
}

.msg-images {
  display: flex;
  flex-wrap: wrap;
  /* 各缩略图按自己的高度排：并排容器默认会把矮的拉到和最高的一样高，横图下面会多出一块空白 */
  align-items: flex-start;
  gap: 10px;
  margin-top: 8px;
}
</style>
