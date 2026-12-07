/** v-scramble：文字先乱码跳动、再从左到右逐字“解码”成真正的内容，像遥测终端刚接上信号。
 *
 * 用法：<h1 v-scramble>日程</h1>，或 <b v-scramble="label">{{ label }}</b>（绑定值变了就重播）。
 * 只在挂载时和绑定值变化时播一次；用户关掉了动效时直接显示原文。
 * 乱码字符只用方块、数字与大写字母，宽度和中文差不多，解码过程中行宽不会大幅跳动。
 */
import type { Directive } from "vue";

const GLYPHS = "█▓▒░▚▞#%&@0123456789ABCDEFGHJKLMNPQRSTUVWXYZ";
/** 每个字从开始乱跳到定格大约要多少帧；越靠后的字定格越晚，形成从左往右扫过去的效果。 */
const FRAMES_PER_CHAR = 3;
const MIN_FRAMES = 14;

interface ScrambleState {
  raf: number;
  lastValue: unknown;
}

const states = new WeakMap<HTMLElement, ScrambleState>();

/** 让某个带 v-scramble 的元素重播一遍的 DOM 事件名（App.vue 换页时派发）。 */
export const REPLAY_EVENT = "scramble";

function onReplay(event: Event): void {
  const el = event.currentTarget;
  if (!(el instanceof HTMLElement)) return;
  const state = states.get(el);
  if (state) window.cancelAnimationFrame(state.raf);
  play(el);
}

function reducedMotion(): boolean {
  return window.matchMedia("(prefers-reduced-motion: reduce)").matches;
}

function randomGlyph(): string {
  return GLYPHS[Math.floor(Math.random() * GLYPHS.length)] ?? "#";
}

function play(el: HTMLElement): void {
  const state = states.get(el);
  if (!state) return;
  window.cancelAnimationFrame(state.raf);
  // 只处理“里面只有一个文字节点”的块：带子元素的块（例如里面有计数徽章）不乱改结构，直接跳过。
  // 改的是那个文字节点本身的 data，而不是 el.textContent——后者会换掉节点，Vue 之后的更新就写不进来了。
  const node = el.firstChild;
  if (el.childNodes.length !== 1 || !(node instanceof Text)) return;
  const finalText = node.data;
  if (!finalText.trim() || reducedMotion()) return;
  const chars = [...finalText];
  const total = Math.max(MIN_FRAMES, chars.length * FRAMES_PER_CHAR + 8);
  let frame = 0;
  // 上一帧写进去的内容；下一帧发现节点里不是它，说明 Vue 已经写入了新文字，这一轮就停下不再覆盖。
  let written = finalText;
  const tick = (): void => {
    if (node.data !== written) return;
    frame += 1;
    // 第 i 个字在 (i * FRAMES_PER_CHAR + 8) 帧时定格；之前每帧换一个乱码，空白保持空白。
    const out = chars.map((ch, i) => {
      if (ch.trim() === "") return ch;
      return frame >= i * FRAMES_PER_CHAR + 8 ? ch : randomGlyph();
    });
    written = out.join("");
    node.data = written;
    if (frame < total) {
      state.raf = window.requestAnimationFrame(tick);
    } else {
      node.data = finalText;
    }
  };
  state.raf = window.requestAnimationFrame(tick);
}

export const scramble: Directive<HTMLElement, unknown> = {
  mounted(el, binding) {
    states.set(el, { raf: 0, lastValue: binding.value });
    play(el);
    // 外壳换页时对新页标题派发一个 scramble 事件：页面被 keep-alive 保活不会重新挂载，靠它重播。
    el.addEventListener(REPLAY_EVENT, onReplay);
  },
  updated(el, binding) {
    const state = states.get(el);
    if (!state) return;
    // 只有绑定值真的变了才重播；父组件别的数据变化引起的重渲染不触发。
    if (binding.value === state.lastValue) return;
    state.lastValue = binding.value;
    // 走到这里时 Vue 已经把新文字写进了节点，先停掉旧的一轮，再从新文字开始解码。
    window.cancelAnimationFrame(state.raf);
    play(el);
  },
  beforeUnmount(el) {
    const state = states.get(el);
    if (state) window.cancelAnimationFrame(state.raf);
    el.removeEventListener(REPLAY_EVENT, onReplay);
    states.delete(el);
  },
};
