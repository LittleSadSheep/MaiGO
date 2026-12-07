<template>
  <div class="detail">
    <div class="row-between detail-head">
      <div>
        <h3>{{ person.display_name }}</h3>
        <span class="muted">#{{ person.id }} · 可见范围：{{ visibilityLabel(person.visibility_tier) }}</span>
      </div>
      <button class="btn btn-danger" type="button" :disabled="running" @click="deleteConfirmVisible = true">
        删除档案
      </button>
    </div>
    <p v-if="person.notes" class="muted notes">备注：{{ person.notes }}</p>

    <!-- 平台账号列表：解绑与遗忘清除都针对其中一条 -->
    <div class="section">
      <h4>平台账号</h4>
      <div v-if="person.identities.length" class="stack id-list">
        <div v-for="ident in person.identities" :key="ident.id" class="id-row">
          <div class="id-info">
            <b>{{ ident.platform }}:{{ ident.external_id }}</b>
            <span class="muted">{{ ident.external_name || "无昵称" }} · 绑定方式 {{ bindSourceLabel(ident.bind_source) }} · 绑定于 {{ formatMs(ident.bound_at_ms) }}</span>
          </div>
          <div class="row id-acts">
            <button class="btn btn-quiet" type="button" :disabled="running" @click="fillForget(ident)">填入遗忘</button>
            <button class="btn btn-danger" type="button" :disabled="running" @click="askUnbind(ident)">解绑</button>
          </div>
        </div>
      </div>
      <p v-else class="hint">还没有绑定任何平台账号。</p>

      <!-- 绑定账号：点开才出现，不再常驻 -->
      <div class="row bind-row">
        <button v-if="!bindOpen" class="btn" type="button" @click="bindOpen = true">绑定账号</button>
        <form v-else class="row form-line" @submit.prevent="submitBind">
          <input v-model="bindForm.platform" placeholder="平台（qq/bilibili/minecraft）" required />
          <input v-model="bindForm.externalId" placeholder="外部 ID / UUID" required />
          <input v-model="bindForm.externalName" placeholder="昵称（可空）" />
          <button class="btn btn-ink" type="submit" :disabled="running">绑定</button>
          <button class="btn btn-quiet" type="button" @click="bindOpen = false">收起</button>
        </form>
      </div>
    </div>

    <!-- 自助绑定口令：签发显示在这里，核销也在这个展开里做 -->
    <div class="section">
      <h4>自助绑定口令</h4>
      <div class="row token-row">
        <UiSelect v-model="tokenTtl" :options="TOKEN_TTL_OPTIONS" aria-label="口令有效期" />
        <button class="btn" type="button" :disabled="running" @click="submitIssueToken">签发口令</button>
      </div>
      <Transition name="fade">
        <div v-if="issuedToken" class="issued-token">
          <span>新口令（对方在对应平台提交它即可自助绑定）：</span>
          <code>{{ issuedToken }}</code>
          <button class="btn btn-quiet" type="button" @click="copyToken">复制</button>
        </div>
      </Transition>
      <form class="row form-line redeem-form" @submit.prevent="submitRedeem">
        <input v-model="redeemForm.token" placeholder="口令 MAI-…" required />
        <input v-model="redeemForm.platform" placeholder="平台" required />
        <input v-model="redeemForm.externalId" placeholder="外部 ID" required />
        <input v-model="redeemForm.externalName" placeholder="昵称（可空）" />
        <button class="btn" type="submit" :disabled="running">核销口令</button>
      </form>
      <p class="hint">核销按口令本身归属的档案生效，不一定是当前这个人物。</p>
    </div>

    <!-- 脱敏预览：看各场合下模型会拿到的人物摘要 -->
    <div class="section">
      <h4>预览脱敏后的样子</h4>
      <div class="seg" v-slide-indicator="{ variant: 'pill' }">
        <button
          v-for="v in PREVIEW_LEVELS"
          :key="v.value"
          type="button"
          :class="{ on: v.value === previewVisibility }"
          @click="loadPreview(v.value)"
        >
          {{ v.label }}
        </button>
      </div>
      <pre v-if="previewCard" class="preview-box">{{ previewCard }}</pre>
      <p v-else class="hint">选一个场合查看给模型看的脱敏摘要。</p>
    </div>

    <!-- 遗忘清除：针对任意平台账号（含未绑定的），需输入账号确认 -->
    <div class="section forget-section">
      <h4>执行遗忘清除</h4>
      <form class="row form-line" @submit.prevent="askForget">
        <input v-model="forgetForm.platform" placeholder="平台（如 qq）" required />
        <input v-model="forgetForm.externalId" placeholder="平台账号 / UUID" required />
        <button class="btn btn-danger" type="submit" :disabled="running">遗忘清除</button>
      </form>
      <Transition name="fade">
        <div v-if="forgetStats" class="forget-stats">
          已完成遗忘清除：清理互动记录 {{ forgetStats.cleared_interactions }} 条，抹去事件里的账号名 {{ forgetStats.scrubbed_events }} 处。
        </div>
      </Transition>
    </div>

    <!-- 解绑确认 -->
    <ConfirmDialog
      :visible="unbindConfirmVisible"
      title="解绑平台账号"
      :message="`确定解绑 ${unbindTarget?.platform}:${unbindTarget?.external_id} 吗？此操作不可撤销。`"
      confirm-label="解绑"
      @confirm="doUnbind"
      @cancel="unbindConfirmVisible = false"
    />

    <!-- 删除档案确认 -->
    <ConfirmDialog
      :visible="deleteConfirmVisible"
      title="删除人物档案"
      :message="`确定删除「${person.display_name}」及其全部绑定吗？此操作不可撤销。`"
      confirm-label="删除"
      @confirm="doDelete"
      @cancel="deleteConfirmVisible = false"
    />

    <!-- 遗忘清除对话框：破坏性最强，要求把平台账号原样敲进去才能确认 -->
    <DialogTransition>
      <div v-if="forgetConfirmVisible" class="dialog-mask" @click.self="forgetConfirmVisible = false">
        <div class="dialog" role="dialog" aria-modal="true" aria-label="执行遗忘清除">
          <h3>执行遗忘清除</h3>
          <div class="muted dialog-message">
            将对 {{ forgetForm.platform }}:{{ forgetForm.externalId }} 永久停止记录，并抹去已入库事件里的这个账号与相关互动。此操作不可撤销。
            请在下面输入这个平台账号（{{ forgetForm.externalId }}）以确认。
          </div>
          <input v-model="forgetTypedId" class="forget-input" placeholder="输入平台账号以确认" />
          <div class="row row-end">
            <button class="btn btn-quiet" type="button" @click="forgetConfirmVisible = false">取消</button>
            <button class="btn btn-danger" type="button" :disabled="forgetTypedId !== forgetForm.externalId || running" @click="doForget">
              确认遗忘
            </button>
          </div>
        </div>
      </div>
    </DialogTransition>
  </div>
</template>

<script setup lang="ts">
/** 人物详情展开：绑定账号、签发与核销口令、脱敏预览、解绑与删除、遗忘清除。
 * 全部写操作经 useAction；解绑、删除、遗忘先经确认对话框，遗忘还要输入账号比对。
 */
import { ref, watch } from "vue";
import UiSelect from "../../components/UiSelect.vue";

const TOKEN_TTL_OPTIONS = [
  { value: "86400000", label: "有效期 1 天" },
  { value: "259200000", label: "有效期 3 天" },
  { value: "604800000", label: "有效期 7 天" },
];
import {
  bindPersonIdentity,
  deletePerson,
  forgetIdentity,
  issueBindToken,
  previewPerson,
  redeemBindToken,
  unbindPersonIdentity,
} from "../../api/endpoints";
import type { ActorCard, ForgetResponse, Person, PersonIdentity } from "../../api/types";
import { bindSourceLabel, visibilityLabel } from "../../constants/labels";
import { formatMs } from "../../api/client";
import { useAction } from "../../composables/useAction";
import { useEscapeClose } from "../../composables/useEscapeClose";
import { useMessages } from "../../composables/useMessages";
import ConfirmDialog from "../../components/ConfirmDialog.vue";
import DialogTransition from "../../components/DialogTransition.vue";

const props = defineProps<{ person: Person & { identities: PersonIdentity[] } }>();

const emit = defineEmits<{ changed: [] }>();

const { running, run } = useAction();
const { showSuccess } = useMessages();

const PREVIEW_LEVELS = [
  { value: "public", label: "公开" },
  { value: "group", label: "群聊" },
  { value: "private", label: "私聊" },
] as const;

const bindOpen = ref(false);
const bindForm = ref({ platform: "", externalId: "", externalName: "" });
const tokenTtl = ref("86400000");
const issuedToken = ref("");
const redeemForm = ref({ token: "", platform: "", externalId: "", externalName: "" });
const previewVisibility = ref<string>("public");
const previewCard = ref("");
const forgetForm = ref({ platform: "", externalId: "" });
const forgetStats = ref<ForgetResponse | null>(null);
const unbindConfirmVisible = ref(false);
const unbindTarget = ref<PersonIdentity | null>(null);
const deleteConfirmVisible = ref(false);
const forgetConfirmVisible = ref(false);
const forgetTypedId = ref("");

useEscapeClose(forgetConfirmVisible, () => {
  forgetConfirmVisible.value = false;
});

// 换了人物就清掉上一个展开留下的表单与结果，避免误把 A 的口令当成 B 的。
watch(
  () => props.person.id,
  () => {
    bindOpen.value = false;
    bindForm.value = { platform: "", externalId: "", externalName: "" };
    issuedToken.value = "";
    redeemForm.value = { token: "", platform: "", externalId: "", externalName: "" };
    previewCard.value = "";
    forgetForm.value = { platform: "", externalId: "" };
    forgetStats.value = null;
    forgetConfirmVisible.value = false;
    forgetTypedId.value = "";
    unbindConfirmVisible.value = false;
    deleteConfirmVisible.value = false;
  },
);

async function submitBind(): Promise<void> {
  const result = await run(
    () =>
      bindPersonIdentity({
        person_id: props.person.id,
        platform: bindForm.value.platform.trim(),
        external_id: bindForm.value.externalId.trim(),
        external_name: bindForm.value.externalName.trim(),
      }),
    { actionName: "绑定账号", successMessage: "已绑定" },
  );
  if (result) {
    bindOpen.value = false;
    bindForm.value = { platform: "", externalId: "", externalName: "" };
    emit("changed");
  }
}

function askUnbind(ident: PersonIdentity): void {
  unbindTarget.value = ident;
  unbindConfirmVisible.value = true;
}

async function doUnbind(): Promise<void> {
  const target = unbindTarget.value;
  if (!target) return;
  unbindConfirmVisible.value = false;
  const result = await run(
    () => unbindPersonIdentity({ platform: target.platform, external_id: target.external_id }),
    { actionName: "解绑账号", successMessage: "已解绑" },
  );
  if (result) emit("changed");
}

async function doDelete(): Promise<void> {
  deleteConfirmVisible.value = false;
  const result = await run(() => deletePerson(props.person.id), {
    actionName: "删除人物档案",
    successMessage: "已删除档案",
  });
  if (result) emit("changed");
}

async function submitIssueToken(): Promise<void> {
  const result = await run(
    () => issueBindToken({ person_id: props.person.id, platform_hint: "", ttl_ms: Number(tokenTtl.value) }),
    { actionName: "签发口令", successMessage: "已签发口令" },
  );
  if (result) issuedToken.value = result.token.token;
}

async function copyToken(): Promise<void> {
  try {
    await navigator.clipboard.writeText(issuedToken.value);
    showSuccess("已复制口令");
  } catch (error) {
    console.error("[人物] 复制口令失败", error);
  }
}

async function submitRedeem(): Promise<void> {
  const result = await run(
    () =>
      redeemBindToken({
        token: redeemForm.value.token.trim(),
        platform: redeemForm.value.platform.trim(),
        external_id: redeemForm.value.externalId.trim(),
        external_name: redeemForm.value.externalName.trim(),
      }),
    { actionName: "核销口令", successMessage: "已核销口令并完成绑定" },
  );
  if (result) {
    redeemForm.value = { token: "", platform: "", externalId: "", externalName: "" };
    emit("changed");
  }
}

/** 按场合拉取脱敏卡片；后端已脱敏，前端原样显示。 */
async function loadPreview(visibility: string): Promise<void> {
  previewVisibility.value = visibility;
  const result = await run(() => previewPerson(props.person.id, visibility), { actionName: "读取脱敏预览" });
  if (result) {
    const card: ActorCard = result.card;
    previewCard.value = `${card.display_name}（${card.platforms.join("、")}）\n${card.hint}`;
  }
}

/** 从某条账号一键填入遗忘表单，减少手抄账号出错。 */
function fillForget(ident: PersonIdentity): void {
  forgetForm.value = { platform: ident.platform, externalId: ident.external_id };
}

function askForget(): void {
  forgetTypedId.value = "";
  forgetConfirmVisible.value = true;
}

async function doForget(): Promise<void> {
  forgetConfirmVisible.value = false;
  const result = await run(
    () =>
      forgetIdentity({
        platform: forgetForm.value.platform.trim(),
        external_id: forgetForm.value.externalId.trim(),
        // 只遗忘账号本身，不连带删掉整份人物档案；要删档案走“删除档案”。
        wipe_person: false,
      }),
    { actionName: "执行遗忘清除", successMessage: "已完成遗忘清除" },
  );
  if (result) {
    forgetStats.value = result;
    forgetForm.value = { platform: "", externalId: "" };
    emit("changed");
  }
}
</script>

<style scoped>
.detail {
  display: grid;
  gap: 16px;
}
.detail-head h3 {
  margin: 0 0 2px;
  font-size: 17px;
}
.notes {
  margin: 0;
  font-size: 13.5px;
}
.section h4 {
  margin: 0 0 8px;
  font-size: 14px;
  font-weight: 650;
}
/* 详情里每一块之间用一条细线分开，破坏性最强的“遗忘清除”用虚线再隔一道。 */
.section + .section {
  padding-top: 10px;
  border-top: 1px solid var(--rule);
}
.id-list {
  gap: 6px;
  margin-bottom: 10px;
}
.id-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 6px 12px;
  padding: 7px 10px;
  border: 1px solid var(--rule);
  border-radius: var(--radius);
  background: var(--white);
  font-size: 13.5px;
  transition:
    border-color var(--dur-1) var(--ease-std),
    box-shadow var(--dur-2) var(--ease-std);
}
.id-row:hover {
  border-color: var(--rule-strong);
  box-shadow: var(--shadow-1);
}
.id-info {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 4px 10px;
}
.id-acts {
  gap: 4px;
}
.bind-row {
  margin-top: 8px;
}
.form-line {
  flex-wrap: wrap;
  gap: 6px;
  margin-top: 6px;
}
.form-line input,
.form-line select {
  font-size: 13.5px;
  padding: 5px 10px;
  border: 1px solid var(--rule);
  border-radius: 6px;
  background: var(--white);
  color: var(--ink);
}
.token-row {
  gap: 8px;
  margin-bottom: 8px;
}
.token-row select {
  font-size: 13.5px;
  padding: 5px 10px;
  border: 1px solid var(--rule);
  border-radius: 6px;
  background: var(--white);
  color: var(--ink);
}
.issued-token {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  padding: 8px 12px;
  margin-bottom: 8px;
  background: var(--soft);
  border-radius: var(--radius);
  font-size: 13.5px;
}
.issued-token code {
  font-size: 13.5px;
}
.redeem-form {
  align-items: center;
}
.preview-box {
  margin: 8px 0 0;
  padding: 10px 14px;
  white-space: pre-wrap;
  word-break: break-word;
  font-family: inherit;
  font-size: 13.5px;
  line-height: 1.7;
  background: var(--soft);
  border-radius: var(--radius);
}
.section.forget-section {
  border-top-style: dashed;
}
.forget-stats {
  margin-top: 8px;
  padding: 8px 12px;
  background: var(--soft);
  border-radius: var(--radius);
  font-size: 13.5px;
  color: var(--ink);
}
.forget-input {
  width: 100%;
  margin: 8px 0 12px;
  font-size: 13.5px;
  padding: 6px 10px;
  border: 1px solid var(--rule);
  border-radius: 6px;
}
</style>
