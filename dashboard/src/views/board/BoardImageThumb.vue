<template>
  <!-- 对象地址取回来才渲染按钮；点缩略图把地址交给父级开原图 -->
  <button v-if="objectUrl" type="button" class="img-thumb" title="点开看原图" @click="emit('enlarge', objectUrl)">
    <img :src="objectUrl" alt="留言附图缩略图" />
  </button>
  <span v-else-if="errorText" class="hint img-fail">附图取不到：{{ errorText }}</span>
  <span v-else-if="started" class="hint img-pending">正在取附图…</span>
  <!-- 没滚到跟前时不取也不提示，只留一块占位，滚进来才开始取 -->
  <span v-else ref="rootEl" class="img-hold" aria-hidden="true"></span>
</template>

<script setup lang="ts">
/** 留言附图缩略图：滚到跟前后才用 fetchBoardImage 取回图片（授权头 <img> 带不上，只能转对象地址），
 * 卸载时（父级把详情折起或整条留言离开列表）释放对象地址。
 * 设计原因：聊天流一页最多 30 条、每条最多 3 张图，挂载即全量预取会拖慢首屏；
 * 用 IntersectionObserver 观察，进视口附近（上下多留 160px）才开始取。 */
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
/** 是否已经滚到跟前、开始取图（没取图前只渲染占位块）。 */
const started = ref<boolean>(false);
const rootEl = ref<HTMLElement | null>(null);
let observer: IntersectionObserver | null = null;

async function load(): Promise<void> {
  try {
    objectUrl.value = await fetchBoardImage(props.materialId);
  } catch (error) {
    // 取图失败只影响这一张图，记录后在原位显示原因，不打断整页
    console.error("[留言板] 取附图失败", error);
    errorText.value = error instanceof Error ? error.message : String(error);
  }
}

onMounted(() => {
  observer = new IntersectionObserver(
    (entries) => {
      if (entries.some((entry) => entry.isIntersecting)) {
        observer?.disconnect();
        observer = null;
        started.value = true;
        void load();
      }
    },
    // 上下多留一段：稍微滚到图片附近就提前取，等气泡滚进来时图已经好了
    { rootMargin: "160px" },
  );
  if (rootEl.value) observer.observe(rootEl.value);
  else {
    // 占位块没渲染出来（异常路径）：直接取，别让图一直空着
    started.value = true;
    void load();
  }
});

onUnmounted(() => {
  observer?.disconnect();
  observer = null;
  if (objectUrl.value) URL.revokeObjectURL(objectUrl.value);
});
</script>

<style scoped>
.img-thumb {
  border: 1px solid var(--rule);
  border-radius: var(--radius);
  padding: 0;
  background: var(--white);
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

.img-fail,
.img-pending {
  overflow-wrap: anywhere;
}

/* 占位块：取图前给气泡一个稳定的尺寸，图到了再撑开 */
.img-hold {
  display: inline-block;
  width: 120px;
  height: 84px;
  border: 1px dashed var(--rule);
  border-radius: var(--radius);
  background: var(--soft);
}
</style>
