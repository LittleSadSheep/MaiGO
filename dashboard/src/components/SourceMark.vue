<template>
  <span class="source-mark" :class="{ 'source-mark-inverse': inverse, 'source-mark-off': off }" :title="title">{{
    markText
  }}</span>
</template>

<script setup lang="ts">
/** 来源小方标：按分支标识给一个字的方标，密集列表里代替端的全名。
 * 鼠标悬停显示端的中文名；中文名来自后端登记表，登记表自带响应式版本号，
 * 所以这两个计算属性在名字登记后会自动重新求值。 */
import { computed } from "vue";
import { branchMark, branchName } from "../constants/labels";

const props = defineProps<{
  branchId: string;
  /** 反白样式：放在深色底（如已封存的时段块）上时用。 */
  inverse?: boolean;
  /** 淡化样式：表示“这个端没有聊过/没有记录”。 */
  off?: boolean;
}>();

const markText = computed(() => branchMark(props.branchId));
const title = computed(() => branchName(props.branchId));
</script>
