<template>
  <div class="panel">
    <h3 class="panel-title">
      持续主线
      <button class="lnk" type="button" @click="goTopics">在“话题与主线”里管理</button>
    </h3>
    <p v-if="arcs.length === 0" class="muted empty-line">现在没有进行中的持续主线。</p>
    <div v-for="arc in arcs" :key="arc.id" class="arc">
      <span class="arc-head">
        <span class="arc-title">{{ arc.title }}</span>
        <span v-if="arc.mood_hint" class="tag">{{ arc.mood_hint }}</span>
      </span>
      <small>{{ arc.summary }}</small>
    </div>
  </div>
</template>

<script setup lang="ts">
/** 持续主线摘要：标题、状态标注（mood_hint）与一句话进展，只读，管理入口跳“话题与主线”。 */
import type { LifeArc } from "../../api/types";

defineProps<{
  arcs: LifeArc[];
}>();

function goTopics(): void {
  window.location.hash = "#/topics";
}
</script>

<style scoped>
.lnk {
  margin-left: auto;
  font-size: 13px;
  font-weight: 400;
  color: var(--ink2);
  background: none;
  border: 0;
  border-bottom: 1px solid var(--rule);
  padding: 0;
  cursor: pointer;
  font-family: inherit;
  transition:
    color var(--dur-1) var(--ease-std),
    border-color var(--dur-1) var(--ease-std);
}

.lnk:hover {
  color: var(--ink);
  border-bottom-color: var(--ink);
}

.empty-line {
  margin: 8px 0 4px;
}

.arc {
  padding: 7px 0;
  border-top: 1px solid var(--rule);
  font-size: 14px;
  line-height: 1.5;
}

.arc:first-of-type {
  border-top: 0;
}

.arc-head {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 8px;
}

.arc-title {
  font-weight: 600;
}

.arc small {
  display: block;
  color: var(--ink2);
  font-size: 13px;
}
</style>
