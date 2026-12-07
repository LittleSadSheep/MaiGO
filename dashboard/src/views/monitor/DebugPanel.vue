<template>
  <div class="panel stack">
    <h3 class="panel-title">调试工具</h3>

    <!-- 测试发送事件 -->
    <div class="section">
      <div class="row row-between">
        <h4 class="sub-title">测试发送事件</h4>
        <div class="row">
          <button class="btn btn-quiet" type="button" @click="fillPreset('bili')">示例：B站浏览</button>
          <button class="btn btn-quiet" type="button" @click="fillPreset('qq')">示例：QQ 群约定</button>
        </div>
      </div>
      <form class="stack form-grid" @submit.prevent="submitSimulate">
        <div class="row form-row">
          <UiSelect v-model="simBranchId" :options="simBranchOptions" placeholder="选择来源端" aria-label="来源端" />
          <UiSelect v-model="simKind" :options="SIM_KIND_OPTIONS" aria-label="事件种类" />
          <UiSelect v-model="simActorRole" :options="SIM_ROLE_OPTIONS" aria-label="触发角色" />
          <UiSelect v-model="simVisibility" :options="SIM_VISIBILITY_OPTIONS" aria-label="可见范围" />
        </div>
        <input v-model="simSummary" placeholder="事件摘要" required />
        <input v-model="simVerbatim" placeholder="原话（发观点或约定时必填）" />
        <input v-model="simReaction" placeholder="主观评价（可留空）" />
        <div class="row form-row">
          <input v-model="simActorPlatform" class="w-third" placeholder="触发人所在的平台（可选）" />
          <input v-model="simActorExternalId" class="w-third" placeholder="触发人在那个平台的账号（可选）" />
          <input v-model="simActorDisplayName" class="w-third" placeholder="触发人昵称" />
        </div>
        <div class="row">
          <button class="btn btn-ink" type="submit" :disabled="simRunning">提交并触发整理</button>
        </div>
      </form>
      <div v-if="simResult" class="muted">{{ simResult }}</div>
    </div>

    <div class="row tool-row">
      <!-- 立即整理与热备份 -->
      <button class="btn" type="button" :disabled="synthesizeRunning" @click="runSynthesize">立即整理</button>
      <button class="btn" type="button" :disabled="backupRunning" @click="runBackup">热备份</button>
      <span v-if="backupResult" class="muted">{{ backupResult }}</span>
    </div>

    <!-- 访问令牌：密钥，输入框用密码样式；写入后底座自动重连实时通知流，清除后若后端启用鉴权会自动锁回登录闸门 -->
    <form class="row tool-row" @submit.prevent="saveToken">
      <input
        v-model="tokenInput"
        class="w-token"
        type="password"
        autocomplete="off"
        placeholder="访问令牌（未启用鉴权时留空）"
      />
      <button class="btn" type="submit">应用</button>
      <button v-if="hasStoredToken" class="btn btn-quiet" type="button" @click="logoutToken">清除令牌</button>
    </form>
  </div>
</template>

<script setup lang="ts">
/** 调试工具：测试发送事件（含 B站/QQ群 两个预设）、立即整理、热备份、访问令牌。
 * 所有写请求都走 useAction（失败进全局消息区、按钮随运行禁用）；
 * 访问令牌是密钥，只在内存与 localStorage 之间搬运，不进日志与提示文字。
 */
import { computed, onMounted, onUnmounted, ref } from "vue";
import { TOKEN_CHANGED_EVENT, clearStoredToken, getStoredToken, setStoredToken } from "../../api/client";
import { listBranches, simulateEvent, triggerBackup, triggerSynthesize } from "../../api/endpoints";
import type { SimulateEventRequest } from "../../api/types";
import { branchName } from "../../constants/labels";
import { useAction } from "../../composables/useAction";
import { useMessages } from "../../composables/useMessages";
import UiSelect from "../../components/UiSelect.vue";

const SIM_KIND_OPTIONS = [
  { value: "browsed", label: "浏览见闻" },
  { value: "speech", label: "本人发言" },
  { value: "interaction", label: "互动" },
  { value: "milestone", label: "里程碑" },
];

const SIM_ROLE_OPTIONS = [
  { value: "self", label: "本人" },
  { value: "peer", label: "别人" },
  { value: "system", label: "系统" },
];

const SIM_VISIBILITY_OPTIONS = [
  { value: "public", label: "公开" },
  { value: "group", label: "群聊" },
  { value: "private", label: "私聊" },
];

const { running: simRunning, run: runSim } = useAction();
const { running: synthesizeRunning, run: runSyn } = useAction();
const { running: backupRunning, run: runBak } = useAction();
const { showError, showSuccess } = useMessages();

// ---- 测试发送事件 ----

/** 来源端从后端登记的各端里选：界面只显示中文名，提交时才用分支标识。 */
const knownBranches = ref<Array<{ branch_id: string; label: string }>>([]);
const simBranchId = ref<string>("");
const simBranchOptions = computed(() =>
  knownBranches.value.map((entry) => ({ value: entry.branch_id, label: branchName(entry.branch_id) })),
);

/** 打开页面时拉一次后端登记的各端做下拉选项，并默认选中第一个端。 */
onMounted(() => {
  void listBranches()
    .then((res) => {
      knownBranches.value = res.known_branches;
      if (!simBranchId.value && knownBranches.value.length > 0) {
        simBranchId.value = knownBranches.value[0].branch_id;
      }
    })
    .catch((error: unknown) => {
      // 拉不到端列表时下拉只有占位项，提交会被 required 拦下；错误留在控制台供排障。
      console.error("[调试工具] 取不到后端登记的端列表", error);
    });
});
const simKind = ref<SimulateEventRequest["kind"]>("browsed");
const simActorRole = ref<SimulateEventRequest["actor_role"]>("self");
const simVisibility = ref<NonNullable<SimulateEventRequest["visibility"]>>("public");
const simSummary = ref<string>("");
const simVerbatim = ref<string>("");
const simReaction = ref<string>("");
const simActorPlatform = ref<string>("");
const simActorExternalId = ref<string>("");
const simActorDisplayName = ref<string>("");
const simResult = ref<string>("");

/** 两个预设（B站浏览见闻、QQ 群里的约定发言）：填入示例内容，方便直接提交，
 * 用来验证一条事件从入库到整理的通路是否正常。 */
function fillPreset(kind: "bili" | "qq"): void {
  if (kind === "bili") {
    simBranchId.value = "bilibili_ops";
    simKind.value = "browsed";
    simActorRole.value = "self";
    simVisibility.value = "public";
    simSummary.value = "浏览粘土手工制作视频";
    simVerbatim.value = "造型细节还原得很细腻";
    simReaction.value = "晚上直播闲聊时可以分享手工制作见闻";
  } else {
    simBranchId.value = "maibot";
    simKind.value = "speech";
    simActorRole.value = "self";
    simVisibility.value = "group";
    simSummary.value = "在群里约定今晚直播建造海边灯塔";
    simVerbatim.value = "今晚直播带大家把海边新灯塔建起来！";
    simReaction.value = "";
  }
}

async function submitSimulate(): Promise<void> {
  if (!simBranchId.value) {
    showError("请先选择来源端");
    return;
  }
  // 触发人三个字段要么都填平台和外部 ID 才带上，要么整体省略 actors。
  const actors: SimulateEventRequest["actors"] =
    simActorPlatform.value && simActorExternalId.value
      ? [
          {
            platform: simActorPlatform.value,
            external_id: simActorExternalId.value,
            display_name: simActorDisplayName.value,
          },
        ]
      : [];
  const payload: SimulateEventRequest = {
    idempotency_key: `sim-${Date.now()}`,
    branch_id: simBranchId.value,
    occurred_at_ms: Date.now(),
    kind: simKind.value,
    actor_role: simActorRole.value,
    visibility: simVisibility.value,
    context_scope: "",
    actors,
    summary: simSummary.value,
    verbatim: simVerbatim.value,
    reaction: simReaction.value,
    save_id: null,
    metadata: {},
  };
  const res = await runSim(() => simulateEvent(payload), { actionName: "测试发送事件" });
  if (res) {
    simResult.value = `提交成功：入库 ${res.ingest.accepted} 条`;
  }
}

// ---- 立即整理 / 热备份 ----

async function runSynthesize(): Promise<void> {
  await runSyn(() => triggerSynthesize(false), {
    actionName: "立即整理",
    successMessage: "已触发一轮日内整理",
  });
}

const backupResult = ref<string>("");

async function runBackup(): Promise<void> {
  const res = await runBak(() => triggerBackup(), { actionName: "热备份" });
  if (res) {
    const kb = Math.max(1, Math.round(res.size_bytes / 1024));
    backupResult.value = `已生成一致性热备份：${res.filename}（${kb} KB）`;
  }
}

// ---- 访问令牌 ----

const tokenInput = ref<string>(getStoredToken());
const hasStoredToken = ref<boolean>(Boolean(getStoredToken()));

function syncTokenFromStorage(): void {
  const current = getStoredToken();
  tokenInput.value = current;
  hasStoredToken.value = Boolean(current);
}

function saveToken(): void {
  // 只写回存储；底座监听令牌变化事件并自动重连实时通知流，这里不做别的。
  setStoredToken(tokenInput.value);
  hasStoredToken.value = Boolean(getStoredToken());
  // 给运营一句不带令牌内容的确认提示。
  showSuccess("访问令牌已应用");
}

function logoutToken(): void {
  tokenInput.value = "";
  hasStoredToken.value = false;
  clearStoredToken();
}

onMounted(() => {
  window.addEventListener(TOKEN_CHANGED_EVENT, syncTokenFromStorage);
});

onUnmounted(() => {
  window.removeEventListener(TOKEN_CHANGED_EVENT, syncTokenFromStorage);
});
</script>

<style scoped>
.section {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.sub-title {
  margin: 0;
  font-size: var(--font-size-sm);
  font-weight: 650;
}

.form-row input,
.form-row select {
  flex: 1 1 140px;
  min-width: 0;
}

.w-third {
  max-width: 220px;
}

.w-token {
  width: 280px;
  max-width: 100%;
}

.tool-row {
  margin-top: 2px;
}
</style>
