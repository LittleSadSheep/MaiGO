<template>
  <!-- TransitionGroup 管提示的进出场：新的从右侧滑进来，关掉时滑回去，下面的跟着补位。 -->
  <TransitionGroup name="toast" tag="div" class="message-area" role="status" aria-live="polite">
    <div v-for="message in messages" :key="message.id" class="message-item" :class="message.kind">
      <span>{{ message.text }}</span>
      <button class="btn btn-quiet" type="button" @click="dismiss(message.id)">关闭</button>
    </div>
  </TransitionGroup>
</template>

<script setup lang="ts">
/** 全局消息区：渲染 useMessages 里的消息。成功提示自动消失，错误提示手动关闭。
 * 在 App.vue 里挂一次即可。 */
import { useMessages } from "../composables/useMessages";

const { messages, dismiss } = useMessages();
</script>
