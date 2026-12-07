<template>
  <!-- 遥测控制台自定义下拉选框：替代风格割裂的原生 <select>。
       弹层通过 Teleport 挂到 body 上，避免被对话框或滚动容器裁剪；
       展开与收起由阻尼弹簧驱动，随时可中途打断反向运动，下方空间不足时自动向上翻开。 -->
  <div ref="rootEl" class="ui-select" :class="{ 'is-open': open, 'is-disabled': disabled, 'is-compact': compact }">
    <button
      ref="triggerEl"
      type="button"
      class="ui-select-trigger"
      :disabled="disabled"
      role="combobox"
      aria-haspopup="listbox"
      :aria-expanded="open"
      :aria-label="ariaLabel"
      @click="toggle"
      @keydown="onTriggerKeydown"
    >
      <span class="ui-select-val" :class="{ 'is-placeholder': !selectedOption }">
        {{ selectedOption ? selectedOption.label : placeholder }}
      </span>
      <svg class="ui-select-arrow" viewBox="0 0 12 12" aria-hidden="true">
        <path d="M2.25 4.25 6 8l3.75-3.75" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="square" />
      </svg>
    </button>

    <Teleport to="body">
      <Transition
        :css="false"
        @enter="onMenuEnter"
        @enter-cancelled="onMenuCancelled"
        @leave="onMenuLeave"
        @leave-cancelled="onMenuCancelled"
      >
        <div
          v-if="open"
          ref="menuEl"
          class="ui-select-menu"
          :class="placement === 'top' ? 'is-top' : 'is-bottom'"
          role="listbox"
          :aria-label="ariaLabel"
          @pointerdown.stop
        >
          <button
            v-for="(opt, index) in options"
            :key="String(opt.value)"
            type="button"
            class="ui-select-opt"
            :class="{
              'is-selected': opt.value === modelValue,
              'is-active': index === activeIndex,
              'is-disabled': opt.disabled,
            }"
            role="option"
            :aria-selected="opt.value === modelValue"
            :disabled="opt.disabled"
            @pointerenter="activeIndex = index"
            @click.stop="choose(opt)"
          >
            <span class="ui-select-opt-label">{{ opt.label }}</span>
            <i v-if="opt.value === modelValue" class="ui-select-dot" aria-hidden="true"></i>
          </button>
        </div>
      </Transition>
    </Teleport>
  </div>
</template>

<script setup lang="ts">
/** 自定义下拉选框组件：支持 string | number 双向绑定、键盘导航与可打断弹簧弹层。 */
import { computed, nextTick, onBeforeUnmount, ref } from "vue";
import { SPRINGS, SpringGroup } from "../utils/spring";

export interface SelectOption<T extends string | number = string | number> {
  value: T;
  label: string;
  disabled?: boolean;
}

const props = withDefaults(
  defineProps<{
    modelValue: string | number;
    options: ReadonlyArray<SelectOption>;
    placeholder?: string;
    disabled?: boolean;
    ariaLabel?: string;
    compact?: boolean;
  }>(),
  {
    placeholder: "请选择",
    disabled: false,
    ariaLabel: undefined,
    compact: false,
  },
);

const emit = defineEmits<{
  "update:modelValue": [value: any];
}>();

const rootEl = ref<HTMLElement | null>(null);
const triggerEl = ref<HTMLButtonElement | null>(null);
const menuEl = ref<HTMLElement | null>(null);
const open = ref<boolean>(false);
const placement = ref<"bottom" | "top">("bottom");
const activeIndex = ref<number>(0);

const selectedOption = computed(() => props.options.find((o) => o.value === props.modelValue) ?? null);

/** 根据触发按钮在视口里的位置定位弹层；下方放不下且上方更宽裕时自动翻到上方。 */
function syncMenuRect(el: HTMLElement): void {
  const trigger = triggerEl.value;
  if (!trigger) return;
  const rect = trigger.getBoundingClientRect();
  const estHeight = Math.min(264, props.options.length * 36 + 12);
  const spaceBelow = window.innerHeight - rect.bottom - 10;
  const spaceAbove = rect.top - 10;
  const flipTop = spaceBelow < estHeight && spaceAbove > spaceBelow;
  placement.value = flipTop ? "top" : "bottom";

  const width = Math.max(rect.width, 112);
  const maxLeft = Math.max(8, window.innerWidth - width - 8);
  const left = Math.min(maxLeft, Math.max(8, rect.left));
  el.style.width = `${width.toFixed(1)}px`;
  el.style.left = `${left.toFixed(1)}px`;
  if (flipTop) {
    el.style.top = "";
    el.style.bottom = `${(window.innerHeight - rect.top + 5).toFixed(1)}px`;
  } else {
    el.style.bottom = "";
    el.style.top = `${(rect.bottom + 5).toFixed(1)}px`;
  }
}

function openMenu(): void {
  if (props.disabled || open.value) return;
  const idx = props.options.findIndex((o) => o.value === props.modelValue && !o.disabled);
  activeIndex.value = idx >= 0 ? idx : props.options.findIndex((o) => !o.disabled);
  open.value = true;
  bindGlobalListeners();
  void nextTick(() => {
    if (menuEl.value) syncMenuRect(menuEl.value);
    // 确保当前选中项在长列表里滚入可见区。
    const selected = menuEl.value?.querySelector<HTMLElement>(".ui-select-opt.is-selected");
    selected?.scrollIntoView({ block: "nearest" });
  });
}

function closeMenu(returnFocus = false): void {
  if (!open.value) return;
  open.value = false;
  unbindGlobalListeners();
  if (returnFocus) triggerEl.value?.focus();
}

/** 若按钮在 <label> 里，点空白文字时浏览器会派发 click 给 trigger，这里照常 toggle 即可。 */
function toggle(): void {
  if (open.value) closeMenu();
  else openMenu();
}

function choose(opt: SelectOption): void {
  if (opt.disabled) return;
  emit("update:modelValue", opt.value);
  closeMenu(true);
}

/** 键盘在选项中循环步进，自动跳过禁用项。 */
function moveActive(delta: 1 | -1): void {
  const len = props.options.length;
  if (len === 0) return;
  let next = activeIndex.value;
  for (let i = 0; i < len; i += 1) {
    next = (next + delta + len) % len;
    if (!props.options[next]?.disabled) {
      activeIndex.value = next;
      const items = menuEl.value?.querySelectorAll<HTMLElement>(".ui-select-opt");
      items?.[next]?.scrollIntoView({ block: "nearest" });
      return;
    }
  }
}

function onTriggerKeydown(event: KeyboardEvent): void {
  if (props.disabled) return;
  if (event.key === "ArrowDown") {
    event.preventDefault();
    if (!open.value) openMenu();
    else moveActive(1);
    return;
  }
  if (event.key === "ArrowUp") {
    event.preventDefault();
    if (!open.value) openMenu();
    else moveActive(-1);
    return;
  }
  if (event.key === "Enter" || event.key === " ") {
    event.preventDefault();
    if (!open.value) {
      openMenu();
    } else {
      const opt = props.options[activeIndex.value];
      if (opt && !opt.disabled) choose(opt);
    }
    return;
  }
  if (event.key === "Home" && open.value) {
    event.preventDefault();
    const first = props.options.findIndex((o) => !o.disabled);
    if (first >= 0) activeIndex.value = first;
    return;
  }
  if (event.key === "End" && open.value) {
    event.preventDefault();
    for (let i = props.options.length - 1; i >= 0; i -= 1) {
      if (!props.options[i]?.disabled) {
        activeIndex.value = i;
        break;
      }
    }
    return;
  }
  if (event.key === "Tab" && open.value) {
    closeMenu();
  }
}

// ---- 全局关闭与重定位监听 ----

function onDocPointerDown(event: PointerEvent): void {
  const target = event.target as Node | null;
  if (!target) return;
  if (rootEl.value?.contains(target) || menuEl.value?.contains(target)) return;
  closeMenu();
}

/** 捕获阶段监听 Escape：下拉框打开时先关下拉框并阻止事件继续传播，避免连外层弹窗一起关掉。 */
function onDocKeydown(event: KeyboardEvent): void {
  if (event.key !== "Escape" || !open.value) return;
  event.preventDefault();
  event.stopImmediatePropagation();
  closeMenu(true);
}

function onViewportChange(event: Event): void {
  // 弹层内部自己滚动不关闭，外层容器滚动或缩放则重算位置（触发器滚出视口时收起）。
  if (event.target instanceof Node && menuEl.value?.contains(event.target)) return;
  const trigger = triggerEl.value;
  if (!trigger || !menuEl.value) return;
  const rect = trigger.getBoundingClientRect();
  if (rect.bottom < 0 || rect.top > window.innerHeight) {
    closeMenu();
    return;
  }
  syncMenuRect(menuEl.value);
}

let listenersBound = false;

function bindGlobalListeners(): void {
  if (listenersBound) return;
  listenersBound = true;
  window.addEventListener("pointerdown", onDocPointerDown, true);
  window.addEventListener("keydown", onDocKeydown, true);
  window.addEventListener("resize", onViewportChange, { passive: true });
  window.addEventListener("scroll", onViewportChange, { capture: true, passive: true });
}

function unbindGlobalListeners(): void {
  if (!listenersBound) return;
  listenersBound = false;
  window.removeEventListener("pointerdown", onDocPointerDown, true);
  window.removeEventListener("keydown", onDocKeydown, true);
  window.removeEventListener("resize", onViewportChange);
  window.removeEventListener("scroll", onViewportChange, true);
}

onBeforeUnmount(unbindGlobalListeners);

// ---- 可打断阻尼弹簧弹层过渡 ----

interface MenuMotion {
  spring: SpringGroup<"p">;
  done: (() => void) | null;
}

const menuMotions = new WeakMap<HTMLElement, MenuMotion>();

function applyMenuFrame(el: HTMLElement, p: number): void {
  const sign = placement.value === "top" ? 1 : -1;
  const dy = (1 - p) * sign * 8;
  const scale = 0.95 + 0.05 * p;
  el.style.transform = `translate3d(0, ${dy.toFixed(2)}px, 0) scale(${scale.toFixed(4)})`;
  el.style.opacity = String(Math.min(1, Math.max(0, p * 1.35)));
}

function onMenuEnter(rawEl: Element, done: () => void): void {
  const el = rawEl as HTMLElement;
  syncMenuRect(el);
  let motion = menuMotions.get(el);
  el.style.pointerEvents = "";
  el.style.willChange = "transform, opacity";

  if (!motion) {
    const spring = new SpringGroup<"p">(
      { p: 0 },
      {
        config: SPRINGS.SNAPPY,
        precisions: { p: 0.002 },
        onUpdate: ({ p }) => applyMenuFrame(el, p),
      },
    );
    motion = { spring, done: null };
    menuMotions.set(el, motion);
    spring.jump({ p: 0 });
  }

  motion.done = done;
  motion.spring.setTarget(
    { p: 1 },
    {
      config: SPRINGS.SNAPPY,
      onRest: () => {
        if (motion && motion.done === done) {
          motion.done = null;
          el.style.transform = "";
          el.style.opacity = "";
          el.style.willChange = "";
          done();
        }
      },
    },
  );
}

function onMenuLeave(rawEl: Element, done: () => void): void {
  const el = rawEl as HTMLElement;
  let motion = menuMotions.get(el);
  el.style.pointerEvents = "none";
  el.style.willChange = "transform, opacity";

  if (!motion) {
    const spring = new SpringGroup<"p">(
      { p: 1 },
      {
        config: SPRINGS.SNAPPY,
        precisions: { p: 0.002 },
        onUpdate: ({ p }) => applyMenuFrame(el, p),
      },
    );
    motion = { spring, done: null };
    menuMotions.set(el, motion);
    spring.jump({ p: 1 });
  }

  motion.done = done;
  motion.spring.setTarget(
    { p: 0 },
    {
      config: { stiffness: 520, damping: 38, mass: 1 },
      onRest: () => {
        if (motion && motion.done === done) {
          motion.done = null;
          el.style.transform = "";
          el.style.opacity = "";
          el.style.willChange = "";
          done();
        }
      },
    },
  );
}

function onMenuCancelled(rawEl: Element): void {
  const el = rawEl as HTMLElement;
  const motion = menuMotions.get(el);
  if (motion) motion.done = null;
}
</script>

<style scoped>
.ui-select {
  display: inline-block;
  min-width: 0;
  max-width: 100%;
}

.ui-select-trigger {
  width: 100%;
  display: inline-flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  background: var(--paper);
  border: 1px solid var(--rule-strong);
  border-radius: var(--radius);
  color: var(--ink);
  padding: 6px 10px;
  font-size: var(--font-size-sm);
  font-family: inherit;
  line-height: 1.6;
  text-align: left;
  cursor: pointer;
  transition:
    border-color var(--dur-1) var(--ease-std),
    background-color var(--dur-2) var(--ease-std),
    box-shadow var(--dur-2) var(--ease-std);
}

.ui-select.is-compact .ui-select-trigger {
  padding: 2px 8px;
  font-size: var(--font-size-xs);
  line-height: 1.5;
}

.ui-select-trigger:hover:not([disabled]) {
  border-color: var(--ink2);
  background: var(--white);
}

.ui-select.is-open .ui-select-trigger,
.ui-select-trigger:focus-visible {
  outline: none;
  border-color: var(--ink);
  background: var(--white);
  box-shadow:
    0 0 0 3px var(--focus-ring),
    inset 0 -2px 0 var(--red);
}

.ui-select-trigger[disabled] {
  opacity: 0.45;
  cursor: default;
}

.ui-select-val {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.ui-select-val.is-placeholder {
  color: var(--ink2);
}

.ui-select-arrow {
  flex: none;
  width: 12px;
  height: 12px;
  color: var(--ink2);
  transition:
    transform 300ms var(--ease-spring),
    color var(--dur-1) var(--ease-std);
}

.ui-select.is-open .ui-select-arrow {
  transform: rotate(180deg);
  color: var(--red);
}
</style>

<!-- 弹层通过 Teleport 挂在 body 下，使用非 scoped 样式精确控制全局浮层表现。 -->
<style>
.ui-select-menu {
  position: fixed;
  z-index: calc(var(--z-toast) + 5);
  max-height: 264px;
  overflow-y: auto;
  padding: 4px;
  background: var(--white);
  border: 1px solid var(--ink);
  border-radius: var(--radius-lg);
  box-shadow: var(--shadow-2);
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.ui-select-menu.is-bottom {
  transform-origin: top center;
  border-top: 3px solid var(--red);
}

.ui-select-menu.is-top {
  transform-origin: bottom center;
  border-bottom: 3px solid var(--red);
}

.ui-select-opt {
  position: relative;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  width: 100%;
  padding: 7px 10px 7px 12px;
  border: 0;
  border-radius: var(--radius);
  background: transparent;
  color: var(--ink);
  font-family: inherit;
  font-size: var(--font-size-sm);
  line-height: 1.45;
  text-align: left;
  cursor: pointer;
  transition:
    background-color var(--dur-1) var(--ease-std),
    color var(--dur-1) var(--ease-std),
    padding-left var(--dur-2) var(--ease-out);
}

.ui-select-opt::before {
  content: "";
  position: absolute;
  left: 3px;
  top: 6px;
  bottom: 6px;
  width: 3px;
  border-radius: 2px;
  background: transparent;
  transition: background-color var(--dur-1) var(--ease-std);
}

.ui-select-opt.is-active:not(.is-disabled),
.ui-select-opt:hover:not(.is-disabled) {
  background: var(--soft);
  padding-left: 15px;
}

.ui-select-opt.is-active:not(.is-disabled)::before,
.ui-select-opt:hover:not(.is-disabled)::before {
  background: var(--rule-strong);
}

.ui-select-opt.is-selected {
  background: var(--red-soft);
  color: var(--ink);
  font-weight: 600;
}

.ui-select-opt.is-selected::before {
  background: var(--red);
}

.ui-select-opt.is-disabled {
  opacity: 0.4;
  cursor: default;
}

.ui-select-opt-label {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.ui-select-dot {
  flex: none;
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: var(--red);
  box-shadow: 0 0 8px var(--red-glow);
}
</style>
