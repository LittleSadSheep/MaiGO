<template>
  <div class="bubble-row">
    <!-- 头一行：谁贴的、几点、作为哪种事件记的、可见范围，还有几个端没读 -->
    <div class="head">
      <b class="src">{{ branchName(message.source_branch) }}</b>
      <time class="t">{{ timeText }}</time>
      <span class="tag">{{ eventKindLabel(message.kind) }}</span>
      <span class="tag">{{ visibilityLabel(message.visibility) }}</span>
      <!-- 黄色标签只给"要你处理"的事：还有端没读的留言正属于此 -->
      <span v-if="unreadCount > 0" class="tag tag-amber">{{ unreadCount }} 个端未读</span>
    </div>
    <!-- 气泡：还有端没读的留言带一条黄色侧线。被提及的端以 @ 开头写在正文最前面，
         聊天软件的惯例：这条在喊谁，一眼可见 -->
    <div class="bubble" :class="{ 'bubble-unread': unreadCount > 0 }">
      <p class="summary">
        <span v-for="target in message.targets" :key="target.target_branch" class="mention">@{{ branchName(target.target_branch) }}</span>{{ message.summary }}
      </p>
      <!-- 想法与原话有才显示；原话用楷体引用在气泡里 -->
      <p v-if="message.reaction" class="reaction">{{ message.reaction }}</p>
      <p v-if="message.verbatim" class="speech verbatim">「{{ message.verbatim }}」</p>
      <!-- 材料：链接直接可点；附图像聊天软件一样放在气泡里，滚到跟前才取，见 BoardImageThumb -->
      <div v-if="linkMaterials.length" class="links">
        <template v-for="(material, index) in linkMaterials" :key="index">
          <a v-if="isWebLink(material.url)" :href="material.url" target="_blank" rel="noreferrer">
            {{ material.title || material.url }}
          </a>
          <span v-else>{{ material.title || material.url }}</span>
        </template>
      </div>
      <div v-if="imageMaterials.length" class="imgs">
        <BoardImageThumb
          v-for="(material, index) in imageMaterials"
          :key="index"
          :material-id="material.material_id ?? 0"
          @enlarge="(url) => emit('enlarge', url)"
        />
      </div>
    </div>
    <!-- 气泡下面一行：每个被提及的端各带 @，配上读没读 -->
    <div class="foot">
      <span v-for="target in message.targets" :key="target.target_branch" class="target">
        <span class="target-name">@{{ branchName(target.target_branch) }}</span>
        <span
          v-if="target.read_at_ms !== null"
          class="hint"
          :title="`读完于 ${formatMs(target.read_at_ms)}`"
        >已读</span>
        <span v-else class="target-unread">{{ waitingText }}</span>
      </span>
    </div>
  </div>
</template>

<script setup lang="ts">
/** 留言板聊天流里的一条留言：气泡加上头尾两行说明。
 * 头一行是谁贴的，气泡里是内容与材料，尾一行是被@的端读没读。 */
import { computed } from "vue";
import type { BoardMessage, BoardMaterial } from "../../api/types";
import { branchName, eventKindLabel, visibilityLabel } from "../../constants/labels";
import { formatMs } from "../../api/client";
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

/** 还有端没读的个数：决定黄色标签与气泡侧线。 */
const unreadCount = computed<number>(() => props.message.targets.filter((t) => t.read_at_ms === null).length);

/** 气泡头上的时间只写钟点；日期由聊天流里的分隔条说明。 */
const timeText = computed<string>(() => formatMs(props.message.created_at_ms).slice(6));

/** 等了多久：按小时说到 48 小时，再长按天数说；间隔不足一小时说"等了不到 1 小时"。 */
const waitingText = computed<string>(() => {
  const diffMs = Math.max(0, props.nowMs - props.message.created_at_ms);
  const hours = Math.floor(diffMs / 3_600_000);
  if (hours < 1) return "未读 · 等了不到 1 小时";
  if (hours < 48) return `未读 · 等了 ${hours} 小时`;
  return `未读 · 等了 ${Math.floor(hours / 24)} 天`;
});

/** 链接与图片分开：链接常驻可点，图片滚到跟前才取。 */
const linkMaterials = computed<BoardMaterial[]>(() => props.message.materials.filter((m) => m.kind === "link"));
const imageMaterials = computed<BoardMaterial[]>(() =>
  props.message.materials.filter((m) => m.kind === "image" && m.material_id !== null),
);

/** 只有网页地址才渲染成可点的链接；后端已经不收别的协议，这里是第二道，不当链接就只当文字显示。 */
function isWebLink(url: string): boolean {
  return /^https?:\/\//i.test(url.trim());
}
</script>

<style scoped>
.bubble-row {
  margin-top: 14px;
  max-width: 760px;
}

.head {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 4px 8px;
  margin-bottom: 4px;
}

.src {
  font-weight: 650;
}

.t {
  color: var(--ink2);
  font-size: var(--font-size-xs);
}

.bubble {
  background: var(--soft);
  border-radius: 4px 12px 12px 12px;
  padding: 9px 12px;
  overflow-wrap: anywhere;
}

/* 还有端没读的留言：气泡左侧一条黄色侧线，扫一眼列表就能定位 */
.bubble-unread {
  box-shadow: inset 3px 0 0 var(--amber-dot);
}

.summary {
  margin: 0;
}

/* 正文开头的 @端名：白底小名牌，在灰气泡里一眼可见；一个端一个 @ */
.mention {
  display: inline-block;
  background: var(--white);
  border-radius: 3px;
  padding: 0 4px;
  margin-right: 5px;
  font-weight: 650;
}

.reaction {
  margin: 4px 0 0;
  color: var(--ink2);
  font-size: var(--font-size-sm);
}

.verbatim {
  margin: 6px 0 0;
  padding: 6px 10px;
  border-left: 2px solid var(--rule);
}

.links {
  display: flex;
  flex-direction: column;
  gap: 2px;
  margin-top: 8px;
  font-size: var(--font-size-sm);
  min-width: 0;
}

.links a {
  color: var(--ink);
  overflow-wrap: anywhere;
}

.imgs {
  display: flex;
  flex-wrap: wrap;
  /* 各缩略图按自己的高度排：并排容器默认会把矮的拉到和最高的一样高，横图下面会多出一块空白 */
  align-items: flex-start;
  gap: 8px;
  margin-top: 8px;
}

.foot {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 4px 12px;
  margin-top: 5px;
  font-size: var(--font-size-xs);
}

.target {
  display: inline-flex;
  align-items: baseline;
  gap: 5px;
}

.target-name {
  font-weight: 600;
}

.target-unread {
  color: var(--amber);
  font-weight: 600;
}
</style>
