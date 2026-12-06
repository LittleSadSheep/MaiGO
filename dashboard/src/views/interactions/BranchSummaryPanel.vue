<template>
  <!-- 选中框由 v-slide-indicator 画：点了哪个端，框就从上一个端滑到它。 -->
  <aside class="log-aside" v-slide-indicator="{ variant: 'ring', radius: 10 }">
    <h3 class="panel-title">各端概况<span class="hint">（{{ rangeLabel }}）</span></h3>
    <p v-if="cards.length === 0" class="muted">这段时间没有往来。</p>
    <!-- 每个端一张卡片，最后是“MaiGO 自己”；点卡片把列表限定到这个端，再点一次取消 -->
    <button
      v-for="card in cards"
      :key="card.branchId"
      type="button"
      class="panel ep-card"
      :class="{ on: card.isMaigo ? maigoSelected : selectedBranch === card.branchId }"
      @click="emit('select', card.branchId)"
    >
      <span class="ep-head">
        <span class="source-mark">{{ card.mark }}</span>
        <b>{{ card.name }}</b>
        <time>{{ card.headLabel }} {{ card.headTime }}</time>
      </span>
      <span class="ep-stats">
        <template v-if="card.statsParts.length > 0">{{ card.statsParts.join(" · ") }}</template>
        <template v-else>这段时间没有往来</template>
        <template v-if="card.problems > 0"> · <span class="fail-count">被拒 {{ card.problems }}</span></template>
      </span>
    </button>
  </aside>
</template>

<script setup lang="ts">
/** 各端概况（右栏）：每个在这段时间里有往来的端一张卡片，另有“MaiGO 自己”一张。
 * 计数来自往来汇总接口，不在前端对列表再统计，保证和筛选无关的口径一致。 */
import { computed } from "vue";
import type { InteractionBranchSummary, InteractionsSummaryResponse } from "../../api/types";
import { interactionBranchMark, interactionBranchName, interactionKindLabel } from "../../constants/labels";
import { formatHHMMSS } from "./format";

const props = defineProps<{
  /** 往来汇总；还没取到时整栏显示提示。 */
  summary: InteractionsSummaryResponse | null;
  /** 当前时间范围的叫法（“最近 1 小时”等），放在标题里。 */
  rangeLabel: string;
  /** 当前把列表限定到的端；null 是不限。 */
  selectedBranch: string | null;
  /** “MaiGO 自己”那张卡片是否处在选中状态（列表正只看“整理一轮”）。 */
  maigoSelected: boolean;
}>();

const emit = defineEmits<{
  /** 点了一张卡片，参数是端标识（“MaiGO 自己”是空串）；父页面负责切换选中状态。 */
  (e: "select", branchId: string): void;
}>();

/** 一张概况卡片要用的展示数据。 */
interface CardModel {
  branchId: string;
  /** 是不是最后那张“MaiGO 自己”。 */
  isMaigo: boolean;
  mark: string;
  name: string;
  /** 卡片头上的时间叫法：普通端是“最后往来”，MaiGO 自己是“最近一轮”。 */
  headLabel: string;
  headTime: string;
  /** 各种类的次数（多的排前面），加上 MaiGO 自己的“整理了 N 轮”。 */
  statsParts: string[];
  problems: number;
}

const cards = computed<CardModel[]>(() => {
  const data = props.summary;
  if (!data) return [];
  const branchCards = data.branches.map((branch: InteractionBranchSummary): CardModel => ({
    branchId: branch.branch_id,
    isMaigo: false,
    mark: interactionBranchMark(branch.branch_id),
    name: interactionBranchName(branch.branch_id),
    headLabel: "最后往来",
    headTime: branch.last_occurred_ms === null ? "—" : formatHHMMSS(branch.last_occurred_ms),
    statsParts: kindStatsParts(branch.by_kind),
    problems: branch.problems,
  }));
  // “MaiGO 自己”固定排最后：它是整理引擎自己的动作，不是某个接入端。
  const maigo = data.maigo;
  branchCards.push({
    branchId: "",
    isMaigo: true,
    mark: "麦",
    name: "MaiGO 自己",
    headLabel: "最近一轮",
    headTime: maigo?.last_occurred_ms ? formatHHMMSS(maigo.last_occurred_ms) : "—",
    statsParts: maigo && maigo.count > 0 ? [`整理了 ${maigo.count} 轮`] : [],
    problems: 0,
  });
  return branchCards;
});

/** 各种类的次数排成“种类 N”的小段，多的排前面；空的种类的叫法照中文叫法表兜底。 */
function kindStatsParts(byKind: Record<string, number>): string[] {
  return Object.entries(byKind)
    .sort((a, b) => b[1] - a[1])
    .map(([kind, count]) => `${interactionKindLabel(kind)} ${count}`);
}
</script>

<style scoped>
.log-aside {
  position: relative;
  display: grid;
  gap: 14px;
  align-content: start;
}

.log-aside .panel-title .hint {
  margin-left: 8px;
  font-weight: 400;
}

/* 概况卡片做成按钮：整卡可点，选中时描黑边表示列表已被限定到这个端 */
.ep-card {
  padding: 12px 16px;
  text-align: left;
  font-family: inherit;
  cursor: pointer;
  transition:
    border-color var(--dur-1) var(--ease-std),
    box-shadow var(--dur-2) var(--ease-std),
    transform var(--dur-1) var(--ease-std);
}

.ep-card:hover {
  border-color: var(--rule-strong);
  box-shadow: var(--shadow-2);
}

.ep-card:active {
  transform: translateY(1px);
}

.ep-card.on {
  border-color: var(--ink);
  box-shadow: inset 0 0 0 1px var(--ink);
}

/* 指示器量到位置以后，选中卡片自己的描边让给指示器。 */
.log-aside.has-ind .ep-card.on {
  border-color: var(--rule);
  box-shadow: none;
}

.ep-head {
  display: flex;
  align-items: center;
  gap: 8px;
}

.ep-head b {
  font-weight: 650;
}

.ep-head time {
  margin-left: auto;
  font-size: var(--font-size-xs);
  color: var(--ink2);
}

.ep-stats {
  margin: 5px 0 0;
  display: block;
  font-size: var(--font-size-sm);
  color: var(--ink2);
  line-height: 1.7;
}

.fail-count {
  font-weight: 650;
  color: var(--red);
}
</style>
