<template>
  <div class="page">
    <div class="page-head">
      <div>
        <h1>人物</h1>
        <p>每位来访者跨平台对应哪些账号。只有你明确确认才会合并，不会因为昵称相同就自动合并。</p>
      </div>
      <div class="page-head-right">
        <button class="btn btn-ink" type="button" @click="createOpen = true">创建档案</button>
      </div>
    </div>

    <div v-if="loadError" class="load-error">
      <span>没能取到人物档案：{{ loadError }}</span>
      <button class="btn" type="button" @click="loadAll">重试</button>
    </div>

    <template v-else>
      <!-- 待审候选：疑似同人，要运营做决定，从列表里提出来放最上面 -->
      <div v-if="pendingCandidates.length" class="panel candidates-panel">
        <h3 class="panel-title">疑似同人，等你确认<span class="title-note">只有你确认是同一人才会合并</span></h3>
        <!-- 确认或驳回后那张卡片淡出，其余卡片平滑补位。 -->
        <TransitionGroup name="list" tag="div" class="stack cand-list">
          <div v-for="c in pendingCandidates" :key="c.id" class="cand-card">
            <div class="cand-accounts">
              <div class="cand-account">
                <span class="cand-side">已有档案</span>
                <b>{{ candidatePerson(c)?.display_name ?? `#${c.person_id}` }}</b>
                <span class="muted">{{ candidateExistingIdentities(c) }}</span>
              </div>
              <div class="cand-account">
                <span class="cand-side">新出现的账号</span>
                <b>{{ c.platform }}:{{ c.external_id }}</b>
                <span class="muted">{{ c.external_name || "无昵称" }}</span>
              </div>
            </div>
            <div class="cand-reason muted">{{ c.reason }}</div>
            <div class="row cand-acts">
              <button class="btn btn-ink" type="button" :disabled="running" @click="approve(c.id)">是同一人</button>
              <button class="btn btn-quiet" type="button" :disabled="running" @click="reject(c.id)">不是</button>
            </div>
          </div>
        </TransitionGroup>
      </div>

      <div class="catalog">
        <!-- 左：可搜索的人物目录 -->
        <div class="panel list-panel">
          <input v-model="search" class="search-input" placeholder="按称呼搜索" />
          <!-- 选中底色由 v-slide-indicator 画：从上一个人物滑到这一个。 -->
          <div v-if="filteredPersons.length" class="person-list" v-slide-indicator>
            <button
              v-for="p in filteredPersons"
              :key="p.id"
              type="button"
              class="person-item"
              :class="{ on: p.id === selectedId }"
              @click="selectedId = p.id"
            >
              <b>{{ p.display_name }}</b>
              <span class="muted">{{ p.identities.length ? `${p.identities.length} 个账号` : "未绑定账号" }}</span>
            </button>
          </div>
          <p v-else class="hint">{{ persons.length ? "没有匹配这个名字的档案。" : "还没有人物档案，点右上角创建。" }}</p>
        </div>

        <!-- 右：选中人物的详情展开 -->
        <div class="panel detail-panel">
          <!-- 换人时详情整块换一次：旧详情淡掉，新详情从下面浮上来。 -->
          <Transition name="swap" mode="out-in">
            <PersonDetail v-if="selectedPerson" :key="selectedPerson.id" :person="selectedPerson" @changed="loadAll" />
            <p v-else class="hint">从左边选一个人物，绑定账号、签发口令、脱敏预览都在这里做。</p>
          </Transition>
        </div>
      </div>
    </template>

    <!-- 创建档案：点开才出现的表单 -->
    <DialogTransition>
      <div v-if="createOpen" class="dialog-mask" @click.self="createOpen = false">
        <div class="dialog" role="dialog" aria-modal="true" aria-label="创建人物档案">
          <h3>创建人物档案</h3>
          <form class="stack create-form" @submit.prevent="submitCreate">
            <input v-model="createForm.displayName" placeholder="统一公开称呼（必填）" required />
            <input v-model="createForm.notes" placeholder="备注（可空）" />
            <select v-model="createForm.visibilityTier">
              <option value="public">可见范围：公开</option>
              <option value="group">可见范围：群聊</option>
              <option value="private">可见范围：私聊</option>
            </select>
            <div class="row row-end">
              <button class="btn btn-quiet" type="button" @click="createOpen = false">取消</button>
              <button class="btn btn-ink" type="submit" :disabled="running">创建</button>
            </div>
          </form>
        </div>
      </div>
    </DialogTransition>
  </div>
</template>

<script setup lang="ts">
/** “人物”页：目录加详情。左侧可搜索的人物档案目录，右侧展开详情做绑定、口令、
 * 脱敏预览与遗忘清除；待审候选单独提出来做成要运营做决定的卡片。
 * 数据靠订阅后端通知流刷新，不做定时轮询。
 */
import { computed, onMounted, onUnmounted, ref } from "vue";
import {
  approveCandidate,
  createPerson,
  listPersons,
  rejectCandidate,
} from "../api/endpoints";
import type { IdentityCandidate, Person, PersonsResponse } from "../api/types";
import { useAction } from "../composables/useAction";
import { useEscapeClose } from "../composables/useEscapeClose";
import { useServerEvents } from "../composables/useServerEvents";
import DialogTransition from "../components/DialogTransition.vue";
import PersonDetail from "./persons/PersonDetail.vue";

const { running, run } = useAction();
const { onServerEvent } = useServerEvents();

const persons = ref<Array<Person & { identities: PersonsResponse["persons"][number]["identities"] }>>([]);
const candidates = ref<IdentityCandidate[]>([]);
const loadError = ref("");
const search = ref("");
const selectedId = ref<number | null>(null);
const createOpen = ref(false);
const createForm = ref({ displayName: "", notes: "", visibilityTier: "public" as "public" | "group" | "private" });

useEscapeClose(createOpen, () => {
  createOpen.value = false;
});

/** 待审候选只看状态为待审的。 */
const pendingCandidates = computed(() => candidates.value.filter((c) => c.status === "pending"));

/** 目录按称呼搜索，不区分大小写。 */
const filteredPersons = computed(() => {
  const keyword = search.value.trim().toLowerCase();
  if (!keyword) return persons.value;
  return persons.value.filter((p) => p.display_name.toLowerCase().includes(keyword));
});

const selectedPerson = computed(
  () => persons.value.find((p) => p.id === selectedId.value) ?? null,
);

/** 候选卡片“已有档案”一侧：优先展示已绑定的账号，没有就显示备注占位。 */
function candidatePerson(candidate: IdentityCandidate): (Person & { identities: PersonsResponse["persons"][number]["identities"] }) | undefined {
  return persons.value.find((p) => p.id === candidate.person_id);
}

function candidateExistingIdentities(candidate: IdentityCandidate): string {
  const person = candidatePerson(candidate);
  if (!person) return "档案不存在";
  if (!person.identities.length) return "还没有绑定任何账号";
  return person.identities.map((ident) => `${ident.platform}:${ident.external_id}`).join("、");
}

async function loadAll(): Promise<void> {
  loadError.value = "";
  try {
    const data = await listPersons();
    persons.value = data.persons;
    candidates.value = data.candidates;
    // 选中的人被删掉后回到未选中状态；列表为空时也保持空。
    if (selectedId.value !== null && !data.persons.some((p) => p.id === selectedId.value)) {
      selectedId.value = null;
    }
  } catch (error) {
    loadError.value = error instanceof Error ? error.message : String(error);
  }
}

async function submitCreate(): Promise<void> {
  const result = await run(
    () =>
      createPerson({
        display_name: createForm.value.displayName.trim(),
        notes: createForm.value.notes.trim(),
        visibility_tier: createForm.value.visibilityTier,
      }),
    { actionName: "创建人物档案", successMessage: "已创建档案" },
  );
  if (result) {
    createOpen.value = false;
    createForm.value = { displayName: "", notes: "", visibilityTier: "public" };
    await loadAll();
    // 新档案创建后直接选中，展开详情接着绑定账号。
    if (result.person?.id !== undefined) selectedId.value = result.person.id;
  }
}

/** 批准候选：后端会完成绑定，所以是身份合并的决定，不是普通勾选。 */
async function approve(candidateId: number): Promise<void> {
  const result = await run(() => approveCandidate(candidateId), {
    actionName: "确认同一人",
    successMessage: "已确认为同一人并完成绑定",
  });
  if (result) await loadAll();
}

async function reject(candidateId: number): Promise<void> {
  const result = await run(() => rejectCandidate(candidateId), {
    actionName: "驳回候选",
    successMessage: "已驳回候选",
  });
  if (result) await loadAll();
}

let offEvents: Array<() => void> = [];

onMounted(() => {
  void loadAll();
  // 事件入库可能生成新的疑似同人候选；稳定背景变更通常伴随数据变化，一并重取。
  offEvents = [
    onServerEvent("events_ingested", () => void loadAll()),
    onServerEvent("brief_updated", () => void loadAll()),
  ];
});

onUnmounted(() => {
  for (const off of offEvents) off();
  offEvents = [];
});
</script>

<style scoped>
.load-error {
  display: flex;
  align-items: center;
  gap: 12px;
  padding: 10px 16px;
  margin-bottom: 16px;
  border: 1px solid var(--rule);
  border-radius: var(--radius);
  background: var(--white);
  color: var(--ink2);
  font-size: 13.5px;
}

/* 待审候选卡片：两个账号并排 */
.candidates-panel {
  padding: 12px 16px;
  margin-bottom: 18px;
}
.candidates-panel .panel-title {
  display: flex;
  align-items: baseline;
  gap: 8px;
  margin-bottom: 8px;
  font-size: 14.5px;
  font-weight: 650;
}
.title-note {
  margin-left: auto;
  font-size: 13px;
  font-weight: 400;
  color: var(--ink2);
}
.cand-list {
  gap: 10px;
  /* 离开列表的卡片要脱离文档流（见 .list-leave-active），容器得是定位参考。 */
  position: relative;
}
.cand-card {
  display: grid;
  gap: 8px;
  padding: 12px 14px;
  border: 1px solid var(--rule);
  border-left: 3px solid var(--amber);
  border-radius: var(--radius);
  background: var(--white);
  transition:
    border-color var(--dur-1) var(--ease-std),
    box-shadow var(--dur-2) var(--ease-std);
}
.cand-card:hover {
  box-shadow: var(--shadow-1);
}
.cand-accounts {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 12px;
}
.cand-account {
  display: grid;
  gap: 2px;
  font-size: 13.5px;
}
.cand-side {
  font-size: 12.5px;
  color: var(--ink2);
}
.cand-reason {
  font-size: 13px;
}
.cand-acts {
  gap: 8px;
}

/* 目录加详情的两栏 */
.catalog {
  display: grid;
  grid-template-columns: minmax(220px, 0.32fr) minmax(0, 0.68fr);
  gap: 18px;
  align-items: start;
}
.list-panel {
  padding: 12px;
}
.search-input {
  width: 100%;
  box-sizing: border-box;
  margin-bottom: 10px;
  font-size: 13.5px;
  padding: 6px 10px;
  border: 1px solid var(--rule);
  border-radius: 6px;
  background: var(--white);
  color: var(--ink);
}
.person-list {
  /* 选中底色画在条目底下：容器做定位参考并自成一个层叠上下文。 */
  position: relative;
  isolation: isolate;
  display: grid;
  gap: 2px;
}
.person-item {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  justify-content: space-between;
  gap: 4px 10px;
  width: 100%;
  text-align: left;
  padding: 8px 10px;
  border: 0;
  border-radius: var(--radius);
  background: none;
  cursor: pointer;
  font-size: 14px;
  color: var(--ink);
  /* 悬停、选中、取消选中都只换底色和字色，不让目录条目跳。 */
  transition:
    background-color var(--dur-1) var(--ease-std),
    color var(--dur-1) var(--ease-std);
}
.person-item:hover {
  background: var(--soft);
}
.person-item.on {
  background: var(--ink);
  color: var(--on-ink);
}
/* 指示器量到位置以后，选中条目自己的底色让给指示器。 */
.person-list.has-ind .person-item.on {
  background: none;
}
.person-item.on .muted {
  color: var(--on-ink-muted);
}
.person-item b {
  font-weight: 600;
}
.person-item .muted {
  font-size: 12.5px;
}
.detail-panel {
  padding: 16px;
  min-height: 240px;
}

/* 创建档案对话框 */
.create-form {
  gap: 10px;
  margin-top: 8px;
}
.create-form input,
.create-form select {
  font-size: 13.5px;
  padding: 6px 10px;
  border: 1px solid var(--rule);
  border-radius: 6px;
  background: var(--white);
  color: var(--ink);
}
</style>
