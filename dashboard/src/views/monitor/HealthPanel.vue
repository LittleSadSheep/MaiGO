<template>
  <div class="panel">
    <h3 class="panel-title">运行状况</h3>
    <div v-if="loadError" class="error-line">
      <span class="muted">{{ loadError }}</span>
      <button class="btn btn-quiet" type="button" @click="reload">重试</button>
    </div>

    <template v-else>
      <!-- 三个状态标签：整理模式、召回模式、数据库结构版本 -->
      <div class="row badges">
        <span class="tag">整理模式：{{ synthesizerText }}</span>
        <span class="tag">召回模式：{{ retrievalText }}</span>
        <span class="tag">数据库结构版本 v{{ status?.db?.schema_version ?? "?" }}</span>
      </div>

      <!-- 仪表条：几项最常看的总数，滚动数字；待整理有积压时变橙。 -->
      <section v-if="counts" class="deck health-deck">
        <div class="deck-cell">
          <div class="deck-label"><i class="glow-dot green ping"></i>原始事件</div>
          <div class="deck-value"><RollingNumber :value="counts.events" /></div>
        </div>
        <div class="deck-cell">
          <div class="deck-label">待整理</div>
          <div class="deck-value" :class="{ hot: counts.unsynthesized_events > 0 }">
            <RollingNumber :value="counts.unsynthesized_events" />
          </div>
        </div>
        <div class="deck-cell">
          <div class="deck-label">场次档案</div>
          <div class="deck-value"><RollingNumber :value="counts.episodes" /></div>
        </div>
        <div class="deck-cell">
          <div class="deck-label">实体 / 关系</div>
          <div class="deck-value">
            <RollingNumber :value="counts.knowledge_entities" /><small>/ {{ counts.knowledge_relations }}</small>
          </div>
        </div>
      </section>

      <div v-if="counts" class="stats-grid">
        <div class="stat-box">
          <div class="muted">原始事件与日内整理结果</div>
          <b>事件 {{ counts.events }} · 日内时间线 {{ counts.chronicles }}</b>
          <div class="muted">
            待整理 {{ counts.unsynthesized_events }} · 持续主线 {{ counts.arcs }} · 观点与约定
            {{ counts.anchors }} · 待聊话题 {{ counts.topics }}
          </div>
        </div>
        <div class="stat-box">
          <div class="muted">场次档案与原件书库</div>
          <b>场次 {{ counts.episodes }} · 原件 {{ counts.episode_records }}</b>
          <div class="type-badges">
            <span v-for="(cnt, rtype) in recordTypeCounts" :key="rtype" class="tag">
              {{ recordTypeLabel(rtype) }} {{ cnt }}
            </span>
          </div>
        </div>
        <div class="stat-box">
          <div class="muted">实体关系图谱</div>
          <b>实体 {{ counts.knowledge_entities }} · 关系 {{ counts.knowledge_relations }}</b>
          <div class="muted">已登记跨端人物 {{ counts.persons }}</div>
        </div>
        <div class="stat-box">
          <div class="muted">语义向量索引</div>
          <b>向量 {{ counts.embeddings }}</b>
          <div class="muted">已生成热备份 {{ status?.backup_count ?? 0 }} 份</div>
        </div>
      </div>

      <template v-if="recentEpisodes.length">
        <div class="muted">最近入库场次（按开播时间倒序，便于核对回填推进到的日期）</div>
        <ul class="episode-list">
          <li v-for="ep in recentEpisodes" :key="ep.id" class="episode-row">
            <b>{{ ep.title || `场次 #${ep.external_episode_id}` }}</b>
            <span class="tag">{{ ep.record_count }} 条原件</span>
            <span class="muted">{{ branchName(ep.branch_id) }} · #{{ ep.external_episode_id }} · {{ formatMs(ep.started_at_ms) }}</span>
          </li>
        </ul>
      </template>
    </template>
  </div>
</template>

<script setup lang="ts">
/** 运行状况：各类记录的条数与最近入库场次、整理与召回的模式，来自 /dashboard/status。
 * 响应形状用共享的 SystemStatusResponse，原件种类的中文叫法用共享的 recordTypeLabel。
 * events_ingested 通知到达时重新拉取，让计数跟着新入库的事件走。
 */
import { computed, onMounted, onUnmounted, ref } from "vue";
import { formatMs } from "../../api/client";
import { getSystemStatus } from "../../api/endpoints";
import type { SystemStatusResponse } from "../../api/types";
import { branchName, recordTypeLabel } from "../../constants/labels";
import { useServerEvents } from "../../composables/useServerEvents";
import RollingNumber from "../../components/RollingNumber.vue";

const { onServerEvent } = useServerEvents();

const status = ref<SystemStatusResponse | null>(null);
const loadError = ref("");

const counts = computed(() => status.value?.db?.counts ?? null);
const recordTypeCounts = computed(() => status.value?.db?.record_type_counts ?? {});
const recentEpisodes = computed(() => status.value?.db?.recent_episodes ?? []);

const synthesizerText = computed(() => {
  const mode = status.value?.synthesizer_mode ?? "";
  return mode === "llm" ? "LLM 整理" : mode === "rule" ? "规则整理" : mode || "—";
});

const retrievalText = computed(() => {
  const mode = status.value?.retrieval_mode ?? "";
  return mode === "hybrid" ? "混合语义召回" : mode === "sparse" ? "稀疏全文召回" : mode || "—";
});

async function reload(): Promise<void> {
  try {
    status.value = await getSystemStatus();
    loadError.value = "";
  } catch (error) {
    loadError.value = `取不到运行状况：${error instanceof Error ? error.message : String(error)}`;
  }
}

onMounted(() => {
  void reload();
});

const offIngested = onServerEvent("events_ingested", () => {
  void reload();
});
onUnmounted(offIngested);
</script>

<style scoped>
.badges {
  margin-top: 4px;
}

.health-deck {
  margin: 12px 0;
  padding: 18px 4px;
}

.health-deck .deck-value {
  font-size: 42px;
}

.stats-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(220px, 1fr));
  gap: 10px;
  align-items: stretch;
}

.stat-box {
  border: 1px solid var(--rule);
  border-radius: var(--radius);
  padding: 10px 12px;
  display: flex;
  flex-direction: column;
  gap: 4px;
  transition:
    border-color var(--dur-1) var(--ease-std),
    box-shadow var(--dur-2) var(--ease-std);
}

.stat-box:hover {
  border-color: var(--rule-strong);
  box-shadow: var(--shadow-1);
}

.type-badges {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
}

.episode-list {
  list-style: none;
  margin: 0;
  padding: 0;
}

.episode-row {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 6px 12px;
  padding: 7px 0;
  border-top: 1px solid var(--rule);
  font-size: var(--font-size-base);
}

.episode-row:first-child {
  border-top: 0;
}

.error-line {
  display: flex;
  align-items: baseline;
  gap: 8px;
  padding: 6px 0;
}
</style>
