<template>
  <!-- 遮罩与面板的过渡类在 styles.css 的 .dialog-*；这里只在入场前算出面板的“来处”。 -->
  <Transition name="dialog" @before-enter="onBeforeEnter">
    <slot />
  </Transition>
</template>

<script setup lang="ts">
/** 对话框过渡：把面板的来处（最近一次点击或键盘激活的位置）算成三个 CSS 变量写进面板，
 * 入场时面板从那一点长出来，退场时回到那一点。
 * 数值只在这里算一次，缓动与时长仍归 styles.css；关掉动效时由那条媒体查询统一停掉。 */
import { originPoint } from "../composables/useOrigin";

/** 起点缩放：来处离面板中心越远缩得越小，但不低于下限，免得糊成一团。 */
const MIN_SCALE = 0.55;
const MAX_SCALE = 0.92;

function onBeforeEnter(mask: Element): void {
  const panel = mask.querySelector<HTMLElement>(".dialog");
  if (!panel) return;
  const origin = originPoint();
  // offsetLeft / offsetTop 不受 transform 影响，量到的是面板最终停下的位置；
  // 遮罩是 fixed 且铺满视口，所以这组偏移就是视口坐标。
  const dx = origin.x - (panel.offsetLeft + panel.offsetWidth / 2);
  const dy = origin.y - (panel.offsetTop + panel.offsetHeight / 2);
  const scale = Math.min(MAX_SCALE, Math.max(MIN_SCALE, 1 - Math.hypot(dx, dy) / 1600));
  panel.style.setProperty("--from-x", `${dx.toFixed(1)}px`);
  panel.style.setProperty("--from-y", `${dy.toFixed(1)}px`);
  panel.style.setProperty("--from-s", scale.toFixed(3));
  // 面板里的内容依次浮上来。这个类挂上以后不再摘：退场时它不影响什么，
  // 下次打开时面板是新建的元素，会重新播一遍。
  panel.classList.add("is-entering");
}
</script>
