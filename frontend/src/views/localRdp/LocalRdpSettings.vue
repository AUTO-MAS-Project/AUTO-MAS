<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { message } from 'ant-design-vue'
import { useI18n } from 'vue-i18n'
import {
  AimOutlined,
  DesktopOutlined,
  ScanOutlined,
  UnlockOutlined,
  UserAddOutlined,
} from '@ant-design/icons-vue'
import { AppModal, SectionCard, SettingRow } from '@/components/ui'
import type {
  LocalRdpAccount,
  LocalRdpDetection,
  LocalRdpMode,
  LocalRdpState,
} from '../../../electron/services/localRdpProtocol'

const mode = defineModel<LocalRdpMode>('mode', { required: true })
const { t } = useI18n()
const text = (key: string) => t(`bootstrap.localRdp.${key}`)
const state = ref<LocalRdpState>()
const detection = ref<LocalRdpDetection>()
const accounts = ref<LocalRdpAccount[] | null>(null)
const detecting = ref(false)
const unlocking = ref(false)
const scanning = ref(false)
const switching = ref(false)
const actingChannel = ref<string>()
// 新增账户的草稿；提交失败时保留全部输入。
const account = ref({
  open: false,
  kind: 'existing' as 'existing' | 'create',
  sid: '',
  username: '',
  password: '',
  grant: false,
})
const adding = ref(false)
const formError = ref('')
let unsubscribe: (() => void) | undefined
let disposed = false

const apiAvailable = computed(() => Boolean(window.electronAPI?.localRdp))
const supported = computed(() => apiAvailable.value && state.value?.supported !== false)
const localMode = computed(() => mode.value === 'local-rdp')
const checks = computed(() => detection.value?.checks ?? [])
const channels = computed(() => state.value?.channels ?? [])
// 通道已连接时 busy 仍为 true；只有空闲通道才表示 busy 来自系统操作或桌面分身。
const systemBusy = computed(
  () => state.value?.busy === true && channels.value.every(channel => phaseIdle(channel))
)
const checking = computed(() => detecting.value || unlocking.value)
const phaseIdle = (channel: LocalRdpState['channels'][number]) =>
  channel.phase === 'idle' || channel.phase === 'error'
const addLocked = computed(() => !supported.value || !localMode.value || state.value?.busy === true)
const availableAccounts = computed(() => accounts.value ?? [])
const selectedAccount = computed(() =>
  availableAccounts.value.find(item => item.sid === account.value.sid)
)
const modeOptions = computed(() => [
  { value: 'desktop-session', label: text('desktopSession') },
  { value: 'local-rdp', label: text('localRdp') },
])
const accountKindOptions = computed(() => [
  { value: 'existing', label: text('existingAccount') },
  { value: 'create', label: text('newAccount') },
])
const accountOptions = computed(() =>
  availableAccounts.value.map(account => ({
    value: account.sid,
    label: accountLabel(account),
    disabled: !account.usable,
  }))
)
function submittedUsername() {
  return (
    account.value.kind === 'existing' ? selectedAccount.value?.username : account.value.username
  )?.trim()
}
const canSubmitAccount = computed(
  () =>
    !adding.value &&
    Boolean(account.value.password && submittedUsername()) &&
    (account.value.kind === 'create' || Boolean(selectedAccount.value?.usable))
)
const phaseStyle = {
  idle: ['channelIdle', 'default'],
  connecting: ['channelConnecting', 'processing'],
  connected: ['channelConnected', 'success'],
  disconnecting: ['channelDisconnecting', 'warning'],
  error: ['channelError', 'error'],
} as const
const connectable = (channel: LocalRdpState['channels'][number]) =>
  channel.phase === 'connected' || channel.phase === 'connecting' ? 'disconnect' : 'connect'

function applyState(next: LocalRdpState) {
  if (disposed) return
  state.value = next
  mode.value = next.mode
}
function errorText(error: unknown, fallback: string) {
  const raw = error instanceof Error ? error.message : String(error)
  return (
    raw.replace(/^Error invoking remote method '[^']+':\s*(?:Error:\s*)?/, '').trim() || fallback
  )
}
async function refreshState(showError = true) {
  const invoke = window.electronAPI?.localRdp
  if (!invoke) return
  try {
    applyState(await invoke('state'))
  } catch (error) {
    if (showError && !disposed) message.error(errorText(error, text('loadFailed')))
  }
}
async function changeMode(value: unknown) {
  const invoke = window.electronAPI?.localRdp
  if (value !== 'desktop-session' && value !== 'local-rdp') return
  if (!invoke || value === mode.value || switching.value || state.value?.busy) return
  switching.value = true
  try {
    applyState(await invoke('mode', { mode: value }))
  } catch (error) {
    message.error(errorText(error, text('switchFailed')))
    await refreshState(false)
  } finally {
    switching.value = false
  }
}
async function runAction(kind: 'detect' | 'unlock' | 'scan') {
  const invoke = window.electronAPI?.localRdp
  const busy = kind === 'detect' ? detecting : kind === 'unlock' ? unlocking : scanning
  if (!invoke || busy.value || (kind === 'unlock' && !localMode.value)) return
  busy.value = true
  try {
    if (kind === 'detect') detection.value = await invoke('detect')
    else if (kind === 'scan') accounts.value = (await invoke('scan')).accounts
    else {
      detection.value = await invoke('unlock')
      await refreshState(false)
    }
  } catch (error) {
    message.error(errorText(error, text(`${kind}Failed`)))
    if (kind === 'unlock') await refreshState(false)
  } finally {
    busy.value = false
  }
}
function accountLabel(item: LocalRdpAccount) {
  return `${item.username} · ${text(accountTags(item)[0][0])}`
}
function accountTags(item: LocalRdpAccount) {
  const tags = [
    item.current ? ['accountCurrent', 'processing'] : null,
    !item.enabled ? ['accountDisabled', 'error'] : null,
    !item.rdpAllowed ? ['accountNoRdp', 'warning'] : null,
    !item.usable ? ['accountUnusable', 'error'] : null,
  ].filter(tag => tag !== null)
  return tags.length ? tags : [['accountReady', 'success']]
}
const checkStyle = (status: LocalRdpDetection['checks'][number]['status']) =>
  status === 'ok'
    ? ['checkOk', 'success']
    : status === 'warning'
      ? ['checkWarning', 'warning']
      : ['checkError', 'error']

async function openAccountDialog() {
  if (addLocked.value) return
  if (accounts.value === null) await runAction('scan')
  if (addLocked.value) return
  const usable = availableAccounts.value.find(item => item.usable)
  account.value = {
    open: true,
    kind: usable ? 'existing' : 'create',
    sid: usable?.sid ?? '',
    username: '',
    password: '',
    grant: !usable?.rdpAllowed,
  }
  formError.value = ''
}
function changeAccountKind(value: unknown) {
  if (value !== 'existing' && value !== 'create') return
  account.value.kind = value
  if (value === 'create') account.value.sid = ''
  account.value.grant = selectedAccount.value?.rdpAllowed === false || value === 'create'
  formError.value = ''
}
function selectAccount(sid: unknown) {
  if (typeof sid !== 'string') return
  account.value.sid = sid
  account.value.grant = selectedAccount.value?.rdpAllowed === false
}
async function submitAccount() {
  const invoke = window.electronAPI?.localRdp
  const accountName = submittedUsername()
  if (!invoke || !accountName || !account.value.password || adding.value) return
  adding.value = true
  formError.value = ''
  try {
    applyState(
      await invoke('add', {
        username: accountName,
        password: account.value.password,
        create: account.value.kind === 'create',
        grantAccess: account.value.grant,
      })
    )
    account.value.open = false
    message.success(text('addSucceeded'))
  } catch (error) {
    formError.value = errorText(error, text('addFailed'))
  } finally {
    adding.value = false
  }
}
function connectionCanToggle(channel: LocalRdpState['channels'][number]) {
  if (!supported.value || !localMode.value || actingChannel.value) return false
  return connectable(channel) === 'disconnect' || !systemBusy.value
}
async function toggleConnection(channel: LocalRdpState['channels'][number]) {
  const invoke = window.electronAPI?.localRdp
  if (!invoke || !connectionCanToggle(channel)) return
  actingChannel.value = channel.id
  try {
    const action = connectable(channel)
    applyState(await invoke(action, { id: channel.id }))
  } catch (error) {
    message.error(errorText(error, text('connectionFailed')))
    await refreshState(false)
  } finally {
    actingChannel.value = undefined
  }
}
onMounted(async () => {
  if (!window.electronAPI?.localRdp) return
  unsubscribe = window.electronAPI.onLocalRdpState?.(next => applyState(next))
  await refreshState()
})
onBeforeUnmount(() => {
  disposed = true
  unsubscribe?.()
})
watch(
  () => account.value.open,
  open => {
    if (!open) account.value.password = ''
  }
)
</script>
<template>
  <SectionCard :title="text('title')" :icon="DesktopOutlined">
    <a-alert
      v-if="!apiAvailable || state?.supported === false"
      type="info"
      show-icon
      class="card-alert"
      :message="text('unsupported')"
    />
    <a-alert
      v-else-if="systemBusy"
      type="info"
      show-icon
      class="card-alert"
      :message="text('busy')"
    />

    <SettingRow :label="text('mode')" :description="text('modeHint')">
      <a-segmented
        :value="mode"
        :options="modeOptions"
        :disabled="!supported || !state || state.busy || switching"
        :aria-label="text('mode')"
        @change="changeMode"
      />
    </SettingRow>

    <SettingRow stacked :label="text('detection')" :description="text('description')">
      <div class="toolbar">
        <a-button :loading="checking" :disabled="!supported" @click="runAction('detect')">
          <template #icon><AimOutlined /></template>
          {{ checking ? text('detecting') : text('detect') }}
        </a-button>
        <a-button
          :loading="unlocking"
          :disabled="!supported || !localMode || state?.busy === true"
          @click="runAction('unlock')"
        >
          <template #icon><UnlockOutlined /></template>
          {{ unlocking ? text('unlocking') : text('unlock') }}
        </a-button>
        <a-button :loading="scanning" :disabled="!supported || scanning" @click="runAction('scan')">
          <template #icon><ScanOutlined /></template>
          {{ scanning ? text('scanning') : text('scan') }}
        </a-button>
        <a-button type="primary" :disabled="addLocked" @click="openAccountDialog">
          <template #icon><UserAddOutlined /></template>
          {{ text('addAccount') }}
        </a-button>
      </div>

      <p class="tool-hint">{{ text('unlockHint') }}</p>
      <a-list v-if="checks.length" size="small" bordered :data-source="checks" class="result-list">
        <template #renderItem="{ item }">
          <a-list-item>
            <template #actions>
              <a-tag :color="checkStyle(item.status)[1]">
                {{ text(checkStyle(item.status)[0]) }}
              </a-tag>
            </template>
            <span class="list-text">{{ item.detail }}</span>
          </a-list-item>
        </template>
      </a-list>
    </SettingRow>

    <SettingRow stacked :label="text('scanTitle')">
      <p v-if="accounts === null" class="tool-hint">{{ text('addHint') }}</p>
      <div v-else-if="!accounts.length" class="empty-hint">{{ text('noAccounts') }}</div>
      <a-list v-else size="small" bordered :data-source="accounts" class="result-list">
        <template #renderItem="{ item }">
          <a-list-item>
            <div class="item-main">
              <div class="item-heading">
                <span class="item-name">{{ item.username }}</span>
                <a-tag
                  v-for="tag in accountTags(item)"
                  :key="tag[0]"
                  :color="tag[1]"
                  class="item-tag"
                >
                  {{ text(tag[0]) }}
                </a-tag>
              </div>
              <span v-if="item.reason" class="list-detail">
                {{ item.reason }}
              </span>
            </div>
          </a-list-item>
        </template>
      </a-list>
    </SettingRow>

    <SettingRow stacked :label="text('channels')">
      <div v-if="!channels.length" class="empty-hint">{{ text('noChannels') }}</div>
      <a-list v-else size="small" bordered :data-source="channels" class="result-list">
        <template #renderItem="{ item }">
          <a-list-item>
            <template #actions>
              <a-button
                type="link"
                size="small"
                :loading="actingChannel === item.id"
                :disabled="!connectionCanToggle(item)"
                @click="toggleConnection(item)"
              >
                {{ connectable(item) === 'disconnect' ? text('disconnect') : text('connect') }}
              </a-button>
            </template>
            <div class="item-main">
              <div class="item-heading">
                <span class="item-name">{{ item.username }}</span>
                <a-tag :color="phaseStyle[item.phase][1]">
                  {{ text(phaseStyle[item.phase][0]) }}
                </a-tag>
              </div>
              <span v-if="item.detail" class="list-detail">{{ item.detail }}</span>
            </div>
          </a-list-item>
        </template>
      </a-list>
    </SettingRow>

    <AppModal
      v-model:open="account.open"
      size="sm"
      :title="account.kind === 'create' ? text('addTitleCreate') : text('addTitleExisting')"
      :ok-text="adding ? text('adding') : text('addAccount')"
      :submitting="adding"
      :ok-disabled="!canSubmitAccount"
      @ok="submitAccount"
    >
      <a-form layout="vertical" class="account-form">
        <a-form-item>
          <a-segmented
            :value="account.kind"
            :options="accountKindOptions"
            :disabled="adding"
            @change="changeAccountKind"
          />
        </a-form-item>
        <a-form-item v-if="account.kind === 'existing'" :label="text('selectAccount')">
          <a-select
            :value="account.sid"
            :options="accountOptions"
            :disabled="adding || !accountOptions.length"
            :placeholder="text('selectAccount')"
            @change="selectAccount"
          />
          <p v-if="selectedAccount?.reason" class="form-detail">
            {{ selectedAccount.reason }}
          </p>
        </a-form-item>
        <a-form-item v-else :label="text('username')">
          <a-input
            v-model:value="account.username"
            :maxlength="256"
            :disabled="adding"
            autocomplete="off"
          />
        </a-form-item>
        <a-form-item :label="text('password')">
          <a-input-password
            v-model:value="account.password"
            :maxlength="512"
            :disabled="adding"
            autocomplete="new-password"
          />
          <p class="form-detail">{{ text('addHint') }}</p>
        </a-form-item>
        <a-form-item>
          <a-checkbox v-model:checked="account.grant" :disabled="adding">
            {{ text('grantAccess') }}
          </a-checkbox>
          <p class="form-detail">{{ text('grantAccessHint') }}</p>
        </a-form-item>
        <a-alert v-if="formError" type="error" show-icon :message="formError" />
      </a-form>
    </AppModal>
  </SectionCard>
</template>
<style scoped>
.card-alert {
  margin-bottom: 8px;
}
.toolbar {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  width: 100%;
}
.tool-hint,
.form-detail {
  display: block;
  margin-top: 6px;
  font-size: 12px;
  line-height: 18px;
}
.result-list {
  width: 100%;
  margin-top: 8px;
}
.result-list :deep(.ant-list-item) {
  gap: 8px;
}
.result-list :deep(.ant-list-item-action) {
  margin-inline-start: 0;
}
.list-text,
.list-detail {
  min-width: 0;
  color: var(--ant-color-text-secondary);
  font-size: 12px;
  line-height: 18px;
  overflow-wrap: anywhere;
}
.item-main {
  display: flex;
  flex: 1;
  flex-direction: column;
  gap: 3px;
  min-width: 0;
}
.item-heading {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
}
.item-name {
  min-width: 0;
  overflow: hidden;
  color: var(--ant-color-text);
  font-weight: 600;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.item-tag {
  margin-inline-end: 0;
}
.empty-hint {
  width: 100%;
  color: var(--ant-color-text-secondary);
  font-size: 12px;
  line-height: 20px;
}
.account-form :deep(.ant-form-item) {
  margin-bottom: 14px;
}
</style>
