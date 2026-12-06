<template>
  <span ref="rootEl" class="menu-wrap">
    <button class="btn btn-quiet" type="button" @click.stop="open = !open">更多</button>
    <!-- 菜单从“更多”按钮一侧长出来（过渡类在 styles.css 的 .pop-*）。 -->
    <Transition name="pop">
      <span v-if="open" class="menu-pop">
        <button v-for="act in actions" :key="act.key" class="menu-item" :class="{ danger: act.danger }" type="button"
          @click.stop="pick(act.key)">{{ act.label }}</button>
      </span>
    </Transition>
  </span>
</template>

<script setup lang="ts">
/** 行内“更多”菜单：把删除这类破坏性操作收进菜单，避免每张卡片一排按钮堆。
 * 点菜单外或再点一次“更多”都会收起；选中后立即收起并向上抛出所选项。 */
import { onMounted, onUnmounted, ref } from "vue";

export interface MenuAction {
  /** 菜单项的稳定标识，父组件按它分发。 */
  key: string;
  label: string;
  /** 破坏性操作用红字。 */
  danger?: boolean;
}

const props = defineProps<{
  actions: MenuAction[];
}>();

const emit = defineEmits<{
  pick: [key: string];
}>();

const rootEl = ref<HTMLElement | null>(null);
const open = ref(false);

function pick(key: string): void {
  open.value = false;
  emit("pick", key);
}

function handleDocumentClick(event: MouseEvent): void {
  if (open.value && rootEl.value && !rootEl.value.contains(event.target as Node)) {
    open.value = false;
  }
}

function handleKeydown(event: KeyboardEvent): void {
  if (event.key === "Escape") open.value = false;
}

onMounted(() => {
  document.addEventListener("click", handleDocumentClick);
  document.addEventListener("keydown", handleKeydown);
});
onUnmounted(() => {
  document.removeEventListener("click", handleDocumentClick);
  document.removeEventListener("keydown", handleKeydown);
});

// props 目前只透传 actions，声明 props 以便模板访问类型收窄。
void props;
</script>

<style scoped>
.menu-wrap {
  position: relative;
  display: inline-block;
}

.menu-pop {
  position: absolute;
  right: 0;
  top: calc(100% + 2px);
  z-index: var(--z-popover);
  display: flex;
  flex-direction: column;
  min-width: 96px;
  background: var(--white);
  border: 1px solid var(--rule);
  border-radius: var(--radius);
  box-shadow: var(--shadow-2);
  padding: 4px;
}

.menu-item {
  border: 0;
  background: none;
  text-align: left;
  padding: 5px 10px;
  border-radius: 4px;
  font-size: var(--font-size-sm);
  color: var(--ink);
  cursor: pointer;
  font-family: inherit;
  white-space: nowrap;
  transition: background-color var(--dur-1) var(--ease-std);
}

.menu-item:hover {
  background: var(--soft);
}

.menu-item.danger {
  color: var(--red);
}

.menu-item.danger:hover {
  background: var(--red-soft);
}
</style>
