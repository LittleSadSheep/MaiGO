<template>
  <div class="page">
    <div class="page-head">
      <div>
        <h1 v-scramble>接入</h1>
        <p>排障时才来的页面：各端在不在线、库有多大、哪个端正在运行。</p>
      </div>
    </div>
    <div class="stack">
      <RunningSessions />
      <BranchStatusPanel />
      <HealthPanel />
      <DebugPanel />
    </div>
  </div>
</template>

<script setup lang="ts">
/** “接入”页：正在运行的场次与信令、各端在线状态、运行状况（各类记录的条数）、调试工具。
 * 数据全部靠实时通知流驱动（订阅 useServerEvents），页面自身不做接口轮询；
 * 唯一的定时器是场次“已播时长”的每秒显示刷新，只改本地显示值，不发请求。
 */
import RunningSessions from "./monitor/RunningSessions.vue";
import BranchStatusPanel from "./monitor/BranchStatusPanel.vue";
import HealthPanel from "./monitor/HealthPanel.vue";
import DebugPanel from "./monitor/DebugPanel.vue";
</script>
