<template>
  <!-- 里程表式数字：每一位是一条 0–9 的竖排数字带，由阻尼弹簧实时驱动滚动位置。
       首次出现从 0 滚到真实值；快速连续变值时保留当前滚轮角速度直接转向新数字，完全可打断。 -->
  <span class="roll" :aria-label="text" role="img">
    <span
      v-for="cell in cells"
      :key="cell.key"
      class="roll-ch"
      :class="cell.digit !== null ? 'is-digit' : 'sym'"
      aria-hidden="true"
    >
      <span
        v-if="cell.digit !== null"
        class="roll-strip"
        :ref="(el) => bindStrip(cell.key, el, cell.digit!)"
      >
        <span v-for="n in 10" :key="n">{{ n - 1 }}</span>
      </span>
      <template v-else>{{ cell.char }}</template>
    </span>
  </span>
</template>

<script setup lang="ts">
/** 弹簧驱动的滚动数字。value 可以是数字或排好版的字符串（如 "02:13"、"12.07"）；非数字字符原样显示。 */
import { computed, onBeforeUnmount, watch, type ComponentPublicInstance } from "vue";
import { SPRINGS, SpringGroup } from "../utils/spring";

const props = defineProps<{
  value: number | string;
}>();

const text = computed<string>(() => String(props.value));

/** 每一位：从右往左编号做 key，个位永远是同一个轮子，位数增减时只在左边增删。 */
const cells = computed<Array<{ key: string; char: string; digit: number | null; staggerIndex: number }>>(() => {
  const chars = [...text.value];
  return chars.map((char, index) => ({
    key: `p${chars.length - index}`,
    char,
    digit: /\d/.test(char) ? Number(char) : null,
    // 越靠右的位刚度稍小一点，自然形成波浪式依次落定，无需延迟定时器（也就不会打断冲突）。
    staggerIndex: index,
  }));
});

interface DigitWheel {
  el: HTMLElement;
  spring: SpringGroup<"pos">;
}

const wheels = new Map<string, DigitWheel>();

function applyWheel(el: HTMLElement, pos: number): void {
  // 允许轻微弹簧过冲但钳位在可视安全区，避免滚出数字带边界露出空白。
  const clamped = Math.min(9.25, Math.max(-0.25, pos));
  el.style.transform = `translate3d(0, ${(-clamped * 10).toFixed(3)}%, 0)`;
}

function wheelConfig(staggerIndex: number) {
  // 高位略快、低位略沉，整排数字像机械拨盘一样有层次地归位。
  const offset = Math.min(staggerIndex, 4) * 18;
  return {
    ...SPRINGS.DIGIT,
    stiffness: Math.max(190, SPRINGS.DIGIT.stiffness - offset),
  };
}

function bindStrip(key: string, rawEl: Element | ComponentPublicInstance | null, digit: number): void {
  if (!(rawEl instanceof HTMLElement)) {
    const old = wheels.get(key);
    if (old) {
      old.spring.stop();
      wheels.delete(key);
    }
    return;
  }
  const existing = wheels.get(key);
  if (existing) {
    existing.el = rawEl;
    return;
  }
  // 首次挂载从 0 滚向目标数字，呈现机械上电校准感。
  const spring = new SpringGroup<"pos">(
    { pos: 0 },
    {
      config: SPRINGS.DIGIT,
      precisions: { pos: 0.002 },
      onUpdate: ({ pos }) => applyWheel(rawEl, pos),
    },
  );
  applyWheel(rawEl, 0);
  wheels.set(key, { el: rawEl, spring });
  const cell = cells.value.find((c) => c.key === key);
  spring.setTarget({ pos: digit }, { config: wheelConfig(cell?.staggerIndex ?? 0) });
}

// 数值变动时只改各轮目标值，保留此刻的实时角速度与位置，连续快翻时丝滑衔接。
watch(
  cells,
  (list) => {
    for (const cell of list) {
      if (cell.digit === null) continue;
      const wheel = wheels.get(cell.key);
      if (wheel) {
        wheel.spring.setTarget({ pos: cell.digit }, { config: wheelConfig(cell.staggerIndex) });
      }
    }
  },
  { flush: "post" },
);

onBeforeUnmount(() => {
  for (const wheel of wheels.values()) wheel.spring.stop();
  wheels.clear();
});
</script>

<style scoped>
.roll {
  display: inline-flex;
  align-items: baseline;
  white-space: nowrap;
}

/* 每一位只露出一个数字高：数字带整条往上挪 n 格就停在数字 n。 */
.roll-ch {
  display: inline-block;
  height: 1em;
  line-height: 1;
  overflow: hidden;
  vertical-align: baseline;
}

.roll-ch.sym {
  overflow: visible;
}

.roll-strip {
  display: flex;
  flex-direction: column;
  will-change: transform;
}

.roll-strip > span {
  display: block;
  height: 1em;
  line-height: 1;
  text-align: center;
}
</style>
