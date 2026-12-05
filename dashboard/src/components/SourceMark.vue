<template>
  <span class="source-mark" :class="{ 'source-mark-inverse': inverse, 'source-mark-off': off }" :title="title">{{
    markText
  }}</span>
</template>

<script setup lang="ts">
/** 来源小方标：按分支标识给一个字的方标，密集列表里代替端的全名。
 * 鼠标悬停显示端的中文名；中文名来自后端登记表，登记更新后悬停文字跟着变。 */
import { computed, onUnmounted, ref } from "vue";
import { subscribeBranchLabels } from "../constants/branchLabels";
import { branchMark, branchName } from "../constants/labels";

const props = defineProps<{
  branchId: string;
  /** 反白样式：放在深色底（如已封存的时段块）上时用。 */
  inverse?: boolean;
  /** 淡化样式：表示“这个端没有聊过/没有记录”。 */
  off?: boolean;
}>();

// 登记表本身不依赖 Vue；这里订阅它的变化并翻动一个版本号，
// 让依赖它的 computed 重新求值（悬停文字跟随后端登记更新）。
const registryVersion = ref(0);
const unsubscribe = subscribeBranchLabels(() => {
  registryVersion.value += 1;
});
onUnmounted(unsubscribe);

const markText = computed(() => {
  void registryVersion.value;
  return branchMark(props.branchId);
});
const title = computed(() => {
  void registryVersion.value;
  return branchName(props.branchId);
});
</script>
