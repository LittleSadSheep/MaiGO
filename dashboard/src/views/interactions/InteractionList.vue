<template>
  <section class="panel">
    <div class="log-head">
      <span><b>{{ total }}</b> 次往来，折成 <b>{{ rows.length }}</b> 行</span>
      <span class="hint">同一个端连续的同类往来折成一行；中途被拒或换了形态就断开</span>
      <span class="live">
        <!-- 已经往前加载过或有展开着的行时不自动刷新，改成一个手动的刷新按钮 -->
        <button v-if="hasNewPending" class="btn btn-xs live-btn" type="button" @click="emit('refresh')">
          有新往来，点这里刷新
        </button>
        <template v-else><i class="is-live"></i>有新往来会自动出现</template>
      </span>
    </div>

    <p v-if="entries.length === 0" class="muted empty-line">这段时间没有往来。</p>

    <!-- 新往来从上面落进列表，筛掉或折掉的行淡出，其余行平滑补位（过渡类在 styles.css 的 .list-*）。 -->
    <TransitionGroup v-else name="list" tag="div" class="rows">
      <div v-for="row in rows" :key="row.key" class="lgroup">
        <!-- 组头行：单条的组就是这条往来本身；多条的组显示这一段的合计 -->
        <div class="lrow" :class="{ fail: row.problem !== null }">
          <time>{{ row.time }}</time>
          <span class="source-mark" :title="row.sourceName">{{ row.mark }}</span>
          <span class="lkind">
            {{ row.kindText }}
            <span v-if="row.folded" class="cnt">×{{ row.entries.length }}</span>
          </span>
          <span class="lsum">{{ row.summary }}</span>
          <span class="lres">
            <span v-if="row.problem" class="tag tag-red">{{ problemTagText(row.problem) }}</span>
            <span v-else-if="!row.multi">{{ formatDuration(row.durationMs) }}</span>
            <button
              v-if="row.multi"
              class="btn btn-quiet btn-xs"
              type="button"
              @click="emit('toggle-expand', row.key)"
            >
              {{ row.expanded ? "收起" : "展开" }}
            </button>
          </span>
        </div>
        <!-- 被拒或失败的行下面展开一块红色说明：原因、状态码、耗时；成功时不出现。
             没记下原因时不印“原因”这一行，免得出现一句空话 -->
        <Transition name="collapse">
          <div v-if="row.problem" class="collapse-wrap">
            <div class="collapse-inner">
              <div class="ldetail">
                <div v-if="row.problem.detail"><b>原因</b>　{{ row.problem.detail }}</div>
                <div><b>结果</b>　{{ problemResultText(row.problem) }}</div>
                <div class="hint">只记下是哪个字段、什么原因；上报的原文不记。</div>
              </div>
            </div>
          </div>
        </Transition>
        <!-- 展开后的组：组里每条往来各占一行，显示口径与单条的组一致 -->
        <Transition name="collapse">
          <div v-if="row.expanded" class="collapse-wrap">
            <div class="collapse-inner">
              <template v-for="entry in row.entries" :key="entry.id">
                <div class="lrow sub" :class="{ fail: entry.status !== 'ok' }">
                  <time>{{ formatHHMMSS(entry.occurred_ms) }}</time>
                  <span class="source-mark" :title="interactionSourceName(entry)">{{ interactionSourceMark(entry) }}</span>
                  <span class="lkind">{{ interactionKindLabel(entry.kind) }}</span>
                  <span class="lsum">{{ entrySummary(entry) }}</span>
                  <span class="lres">
                    <span v-if="entry.status !== 'ok'" class="tag tag-red">{{ problemTagText(entry) }}</span>
                    <span v-else>{{ formatDuration(entry.duration_ms) }}</span>
                  </span>
                </div>
                <div v-if="entry.status !== 'ok'" class="ldetail">
                  <div v-if="entry.detail"><b>原因</b>　{{ entry.detail }}</div>
                  <div><b>结果</b>　{{ problemResultText(entry) }}</div>
                  <div class="hint">只记下是哪个字段、什么原因；上报的原文不记。</div>
                </div>
              </template>
            </div>
          </div>
        </Transition>
      </div>
    </TransitionGroup>

    <div class="lfoot">
      <button
        v-if="hasMore"
        class="btn btn-quiet"
        type="button"
        :disabled="loadingMore"
        @click="emit('load-more')"
      >
        {{ loadingMore ? "正在加载…" : "再往前加载 300 条" }}
      </button>
      <span v-else-if="entries.length > 0" class="hint">已经到头了</span>
      <!-- 加载更早的一页失败：原因显示在按钮旁，已经显示出来的列表不受影响 -->
      <span v-if="olderError" class="older-error">没能加载更早的往来：{{ olderError }}</span>
      <span v-else-if="hasMore" class="hint">列表只取最近的一段，往前的按需加载。</span>
    </div>
  </section>
</template>

<script setup lang="ts">
/** 往来列表（左栏）：折叠行、被拒失败的红色说明、加载更早的一页。
 * 折叠规则与合计文字在 grouping.ts；展开状态由父页面持有，
 * 父页面要知道“有没有展开着的行”来决定实时通知是自动刷新还是只提示。 */
import { computed } from "vue";
import type { InteractionEntry } from "../../api/types";
import { interactionKindLabel, interactionSourceMark, interactionSourceName, interactionStatusLabel, visibilityLabel } from "../../constants/labels";
import { formatDuration, formatHHMMSS } from "./format";
import { foldEntries, groupSummaryText } from "./grouping";

const props = defineProps<{
  /** 这段时间里的往来，新的在前。 */
  entries: InteractionEntry[];
  /** 符合筛选条件的往来总数（折叠前）。 */
  total: number;
  /** 更早的往来还有没有没取回来的。 */
  hasMore: boolean;
  /** 更早的一页是否正在加载。 */
  loadingMore: boolean;
  /** 加载更早的一页失败时的原因；空串表示没有失败。 */
  olderError: string;
  /** 收到了新往来通知但没能自动刷新：把自动出现的提示换成手动刷新按钮。 */
  hasNewPending: boolean;
  /** 各行是否展开，键是行的 key（组里最新一条的 id）。 */
  expandedKeys: Set<number>;
}>();

const emit = defineEmits<{
  /** 点“再往前加载 300 条”。 */
  (e: "load-more"): void;
  /** 点“有新往来，点这里刷新”。 */
  (e: "refresh"): void;
  /** 展开 / 收起一行。 */
  (e: "toggle-expand", key: number): void;
}>();

/** 组头行模板要用的展示数据，一次性算好，模板里不再做条件判断。 */
interface RowModel {
  key: number;
  entries: InteractionEntry[];
  /** 组里是否多于一条（多于一条才有折叠与展开）。 */
  multi: boolean;
  /** 多条的组当前是否展开。 */
  expanded: boolean;
  /** 多条的组当前是否折着（种类后面带 ×次数）。 */
  folded: boolean;
  time: string;
  mark: string;
  sourceName: string;
  kindText: string;
  summary: string;
  durationMs: number;
  /** 组头这条往来被拒或失败时非空，行加红色边并在下面给说明。 */
  problem: InteractionEntry | null;
}

const rows = computed<RowModel[]>(() =>
  foldEntries(props.entries).map((group) => {
    const newest = group.entries[0];
    const multi = group.entries.length > 1;
    const expanded = multi && props.expandedKeys.has(group.key);
    return {
      key: group.key,
      entries: group.entries,
      multi,
      expanded,
      folded: multi && !expanded,
      time: newest ? formatHHMMSS(newest.occurred_ms) : "",
      mark: newest ? interactionSourceMark(newest) : "",
      sourceName: newest ? interactionSourceName(newest) : "",
      kindText: newest ? interactionKindLabel(newest.kind) : "",
      // 折着的组显示这一段的合计；其余显示组头那条自己的要点
      summary: multi && !expanded && newest ? groupSummaryText(group.entries) : newest ? entrySummary(newest) : "",
      durationMs: newest?.duration_ms ?? 0,
      problem: newest && newest.status !== "ok" ? newest : null,
    };
  }),
);

/** 单条往来的要点：拉取上下文前面加场合（“群聊场合 · ”），其余种类原样显示。 */
function entrySummary(entry: InteractionEntry): string {
  if (entry.kind === "pull" && entry.scope) return `${visibilityLabel(entry.scope)}场合 · ${entry.summary}`;
  return entry.summary;
}

/** 结果标签：“被拒 422”；没有状态码的只写“被拒”或“失败”。 */
function problemTagText(entry: InteractionEntry): string {
  const label = interactionStatusLabel(entry.status);
  return entry.status_code === null ? label : `${label} ${entry.status_code}`;
}

/** 红色说明里的“结果”一行：状态码（没有就写明）加耗时。 */
function problemResultText(entry: InteractionEntry): string {
  const codeText = entry.status_code === null ? "没有状态码" : `状态码 ${entry.status_code}`;
  return `${interactionStatusLabel(entry.status)}，${codeText} · 耗时 ${formatDuration(entry.duration_ms)}`;
}
</script>

<style scoped>
.log-head {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 4px 12px;
  padding-bottom: 8px;
  font-size: var(--font-size-sm);
  color: var(--ink2);
}

.log-head b {
  color: var(--ink);
  font-weight: 650;
}

.live {
  margin-left: auto;
  display: inline-flex;
  align-items: center;
  gap: 6px;
}

.live i {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: var(--red);
}

.live-btn {
  color: var(--red);
}

.empty-line {
  margin: 10px 0;
}

/* 往来行：时刻 / 端方标 / 种类 / 要点 / 结果 五列对齐 */
.rows {
  /* 离开列表的行要脱离文档流（见 .list-leave-active），容器得是定位参考。 */
  position: relative;
}

.lrow {
  display: grid;
  grid-template-columns: 64px 22px 116px minmax(0, 1fr) auto;
  gap: 0 10px;
  align-items: baseline;
  padding: 8px 0;
  border-top: 1px solid var(--rule);
  transition:
    background-color var(--dur-1) var(--ease-std),
    box-shadow var(--dur-1) var(--ease-std);
}

/* 鼠标落在哪一行，哪一行底色变浅并在左侧立起一道标记；被拒或失败的行保持红底不动。 */
.lrow:not(.fail):hover {
  background: var(--row-hover);
  box-shadow: inset 3px 0 0 var(--rule-strong);
}

/* 新落进列表的行先带一层浅底再褪掉，让人看得出哪几行是刚来的。 */
.rows .list-enter-active {
  animation: row-flash 1.6s var(--ease-std) both;
}

@keyframes row-flash {
  from {
    background-color: var(--soft);
  }

  to {
    background-color: transparent;
  }
}

.lrow time {
  color: var(--ink2);
  font-size: var(--font-size-sm);
}

.lkind {
  font-weight: 600;
  white-space: nowrap;
}

.lkind .cnt {
  color: var(--ink2);
  font-weight: 400;
}

.lsum {
  color: var(--ink2);
  font-size: var(--font-size-sm);
  overflow-wrap: anywhere;
  min-width: 0;
}

.lres {
  font-size: var(--font-size-xs);
  color: var(--ink2);
  white-space: nowrap;
  text-align: right;
  display: inline-flex;
  align-items: center;
  gap: 8px;
}

/* 被拒或失败的行：红色侧边加浅红底，让问题一眼看到 */
.lrow.fail {
  box-shadow: inset 3px 0 0 var(--red);
  background: var(--red-soft);
  padding-left: 8px;
}

.lrow.fail .lsum {
  color: var(--ink);
}

/* 展开后的组里各行缩进一点，表示它们属于上面的合计行 */
.lrow.sub {
  padding-left: 20px;
  border-top-style: dashed;
}

.ldetail {
  border-top: 1px dashed var(--red-rule);
  background: var(--red-soft);
  padding: 8px 10px 10px 80px;
  font-size: var(--font-size-sm);
  display: grid;
  gap: 4px;
}

.lfoot {
  padding: 10px 0 6px;
  border-top: 1px solid var(--rule);
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 12px;
}

.older-error {
  color: var(--red);
  font-size: var(--font-size-sm);
}

/* 窄屏：一行放不下五列，要点另起一行占满整行宽度，上面一行只留时刻、端、种类和结果 */
@media (max-width: 640px) {
  .lrow {
    grid-template-columns: 56px 20px minmax(0, 1fr) auto;
    gap: 0 6px;
  }

  .lsum {
    grid-column: 1 / -1;
    grid-row: 2;
  }

  .ldetail {
    padding-left: 10px;
  }
}
</style>
