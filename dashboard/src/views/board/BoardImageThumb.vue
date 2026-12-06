<template>
  <!-- 对象地址取回来才渲染按钮；点缩略图把地址交给父级开原图 -->
  <button v-if="objectUrl" type="button" class="img-thumb" :title="'点开看原图'" @click="emit('enlarge', objectUrl)">
    <img :src="objectUrl" alt="留言附图缩略图" />
  </button>
  <span v-else-if="errorText" class="hint img-fail">附图取不到：{{ errorText }}</span>
  <span v-else class="hint">正在取附图…</span>
</template>

<script setup lang="ts">
/** 留言附图缩略图：挂载时才用 fetchBoardImage 取回图片（授权头 <img> 带不上，只能转对象地址），
 * 卸载时（父级把详情折起或整条留言离开列表）释放对象地址。
 * 设计原因：附图不在列表加载时统一取回，只有展开了详情的这一条才产生请求与内存占用。 */
import { onMounted, onUnmounted, ref } from "vue";
import { fetchBoardImage } from "../../api/endpoints";

const props = defineProps<{
  /** 图片的材料编号，取图用。 */
  materialId: number;
}>();

const emit = defineEmits<{
  /** 点缩略图：把对象地址交给父级放大显示。地址仍归本组件所有，父级只借用渲染。 */
  (e: "enlarge", objectUrl: string): void;
}>();

const objectUrl = ref<string>("");
const errorText = ref<string>("");

onMounted(() => {
  void (async () => {
    try {
      objectUrl.value = await fetchBoardImage(props.materialId);
    } catch (error) {
      // 取图失败只影响这一张图，记录后在原位显示原因，不打断整页
      console.error("[留言板] 取附图失败", error);
      errorText.value = error instanceof Error ? error.message : String(error);
    }
  })();
});

onUnmounted(() => {
  if (objectUrl.value) URL.revokeObjectURL(objectUrl.value);
});
</script>

<style scoped>
.img-thumb {
  border: 1px solid var(--rule);
  border-radius: var(--radius);
  padding: 0;
  background: var(--soft);
  cursor: zoom-in;
  line-height: 0;
  max-width: 100%;
}

.img-thumb img {
  display: block;
  max-width: 100%;
  max-height: 120px;
  border-radius: var(--radius);
}

.img-fail {
  overflow-wrap: anywhere;
}
</style>
