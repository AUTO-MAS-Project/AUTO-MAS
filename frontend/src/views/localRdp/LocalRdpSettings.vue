<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { message } from 'ant-design-vue'
import { useI18n } from 'vue-i18n'
import {
  AimOutlined,
  DeleteOutlined,
  FileTextOutlined,
  LinkOutlined,
  ScanOutlined,
  UnlockOutlined,
  UserAddOutlined,
} from '@ant-design/icons-vue'
import { AppModal, SettingRow } from '@/components/ui'
import { getConfig, saveConfig } from '@/utils/config'
import { openExternalUrl } from '@/utils/openExternal'
import LocalRdpRecovery from './LocalRdpRecovery.vue'
import LocalRdpTaskActions from './LocalRdpTaskActions.vue'
import { localRdpErrorText } from './localRdpErrorText'
import { localRdpCheckStyle } from './localRdpCheckPresentation'
import { localRdpConnectionAction } from '../../../electron/services/localRdpProtocol'
import type {
  LocalRdpAccount,
  LocalRdpCheck,
  LocalRdpDetection,
  LocalRdpMode,
  LocalRdpResolution,
  LocalRdpState,
} from '../../../electron/services/localRdpProtocol'

const props = defineProps<{ active: boolean }>()
const { t } = useI18n()
const text = (key: string) => t(`bootstrap.localRdp.${key}`)
const state = ref<LocalRdpState>()
const mode = computed<LocalRdpMode>(() => state.value?.mode ?? 'desktop-session')
const detection = ref<LocalRdpDetection>()
const accounts = ref<LocalRdpAccount[] | null>(null)
const detecting = ref(false)
const unlocking = ref(false)
const unlockOpen = ref(false)
const uninstalling = ref(false)
const uninstallOpen = ref(false)
const forModeSwitch = ref(false)
let finishUninstall: ((removed: boolean) => void) | undefined
const resolution = ref<LocalRdpResolution>('1080p')
const iniOpen = ref(false)
const iniContent = ref('')
const savingIni = ref(false)
const iniError = ref('')
const scanning = ref(false)
const acting = ref(new Set<string>())
// 新增账户的草稿；提交失败时保留全部输入。
const account = ref({
  open: false,
  kind: 'existing' as 'existing' | 'create',
  sid: '',
  username: '',
  password: '',
})
const adding = ref(false)
const formError = ref('')
let disposed = false
let resolutionLoaded = false

const apiAvailable = computed(() => Boolean(window.electronAPI?.localRdp))
const supported = computed(() => apiAvailable.value && state.value?.supported !== false)
const localMode = computed(() => mode.value === 'local-rdp')
const checks = computed(() => detection.value?.checks ?? [])
const channels = computed(() => state.value?.channels ?? [])
// 通道已连接时 busy 仍为 true；只有空闲通道才表示 busy 来自系统操作或桌面分身。
const systemBusy = computed(
  () => state.value?.busy === true && channels.value.every(channel => phaseIdle(channel))
)
const canUnlock = computed(
  () =>
    supported.value &&
    localMode.value &&
    !unlocking.value &&
    !detection.value?.pendingRecovery &&
    !systemBusy.value &&
    detection.value?.checks.some(check => check.key === 'wrapper' && check.status === 'warning')
)
const phaseIdle = (channel: LocalRdpState['channels'][number]) =>
  channel.phase === 'idle' || channel.phase === 'error'
const channelsIdle = computed(() => channels.value.every(channel => phaseIdle(channel)))
const canUninstall = computed(
  () =>
    supported.value &&
    localMode.value &&
    !uninstalling.value &&
    !unlocking.value &&
    channelsIdle.value &&
    !detection.value?.pendingRecovery &&
    !systemBusy.value &&
    detection.value?.recoveryOwnership === 'auto-mas' &&
    Boolean(detection.value?.deployedTransactionId)
)
const restartNotice = computed(() => {
  switch (detection.value?.rebootStatus) {
    case 'pending_reboot':
      return text('restartRequired')
    case 'reboot_recheck_failed':
      return text('restartFailed')
    case 'recovery_restart':
      return text('restartRecovery')
    default:
      return ''
  }
})
const needsIni = computed(() => localMode.value && detection.value?.versionUncovered === true)
const addLocked = computed(() => !supported.value || !localMode.value || state.value?.busy === true)
const sandboxAccountNames = new Set(['codexsandboxoffline', 'codexsandboxonline'])
const availableAccounts = computed(() =>
  (accounts.value ?? []).filter(
    item => !item.builtIn && !sandboxAccountNames.has(item.username.toLowerCase())
  )
)
const selectedAccount = computed(() =>
  availableAccounts.value.find(item => item.sid === account.value.sid)
)
const resolutionOptions = computed(() => [
  { value: '1080p', label: '1920 × 1080' },
  { value: '1440p', label: '2560 × 1440' },
  { value: 'primary', label: text('primaryResolution') },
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
const channelStyle = (channel: LocalRdpState['channels'][number]) => phaseStyle[channel.phase]

function applyState(next: LocalRdpState) {
  if (disposed) return
  state.value = next
}
function errorText(error: unknown, fallback: string) {
  return localRdpErrorText(error, fallback, t)
}
async function refreshState(showError = true) {
  const invoke = window.electronAPI?.localRdp
  if (!invoke) return
  try {
    const before = state.value
    const next = await invoke('state')
    if (before === state.value) applyState(next)
  } catch (error) {
    if (showError && !disposed) message.error(errorText(error, text('loadFailed')))
  }
}
async function runAction(kind: 'detect' | 'scan') {
  const invoke = window.electronAPI?.localRdp
  const busy = kind === 'detect' ? detecting : scanning
  if (!invoke || busy.value) return
  busy.value = true
  try {
    if (kind === 'detect') detection.value = await invoke('detect')
    else accounts.value = (await invoke('scan')).accounts
  } catch (error) {
    message.error(errorText(error, text(`${kind}Failed`)))
  } finally {
    busy.value = false
  }
}
function openIniDialog() {
  if (addLocked.value) return
  iniError.value = ''
  iniOpen.value = true
}
function openIniSource() {
  void openExternalUrl('https://github.com/stascorp/rdpwrap/issues')
}
async function saveIni() {
  const invoke = window.electronAPI?.localRdp
  const content = iniContent.value
  if (!invoke || !content.trim() || savingIni.value) return
  savingIni.value = true
  iniError.value = ''
  try {
    detection.value = await invoke('saveIni', { content })
    iniOpen.value = false
    iniContent.value = ''
    message.success(text('iniSucceeded'))
  } catch (error) {
    iniError.value = errorText(error, text('iniFailed'))
  } finally {
    savingIni.value = false
  }
}
async function loadResolution() {
  if (resolutionLoaded) return
  resolutionLoaded = true
  try {
    const config = await getConfig()
    const value = config.localRdpResolution
    if (value === '1080p' || value === '1440p' || value === 'primary') resolution.value = value
  } catch {
    // 读取不到偏好时沿用默认分辨率。
  }
}
function changeResolution(value: unknown) {
  if (value !== '1080p' && value !== '1440p' && value !== 'primary') return
  resolution.value = value
  void saveConfig({ localRdpResolution: value }).catch(() => undefined)
}
async function unlock() {
  const invoke = window.electronAPI?.localRdp
  if (!invoke || !canUnlock.value || unlocking.value) return
  unlocking.value = true
  try {
    const outcome = await invoke('unlock')
    detection.value = outcome.detection
    if (outcome.state === 'pending_reboot') message.warning(text('restartRequired'))
    else if (outcome.state === 'completed') message.success(text('unlockSucceeded'))
    else if (outcome.state === 'rolled_back') message.warning(text('unlockRolledBack'))
    else message.warning(text('unlockNeedsRecovery'))
  } catch (error) {
    message.error(errorText(error, text('unlockFailed')))
    await runAction('detect')
  } finally {
    unlocking.value = false
    unlockOpen.value = false
  }
}
// 两个入口共用同一个卸载确认框、归属检查和卸载动作。
function openSwitchUninstall(): Promise<boolean> {
  if (!props.active || !canUninstall.value || uninstallOpen.value) return Promise.resolve(false)
  forModeSwitch.value = true
  uninstallOpen.value = true
  return new Promise(resolve => {
    finishUninstall = resolve
  })
}
function finishSwitchUninstall(removed = false) {
  const resolve = finishUninstall
  finishUninstall = undefined
  forModeSwitch.value = false
  resolve?.(removed)
}
watch(
  uninstallOpen,
  open => {
    if (!open) finishSwitchUninstall()
  },
  { flush: 'sync' }
)
watch(
  () => props.active,
  active => {
    if (!active && forModeSwitch.value && !uninstalling.value) uninstallOpen.value = false
  }
)
defineExpose({ canUninstall, openSwitchUninstall })

async function uninstallRdp() {
  const invoke = window.electronAPI?.localRdp
  if (!invoke || !canUninstall.value || uninstalling.value) return
  uninstalling.value = true
  try {
    const outcome = await invoke('uninstall')
    detection.value = outcome.detection
    if (outcome.state === 'rolled_back' && !outcome.detection.pendingRecovery) {
      message.success(text('uninstallSucceeded'))
      finishSwitchUninstall(true)
    } else message.warning(text('uninstallNeedsRecovery'))
  } catch (error) {
    message.error(errorText(error, text('uninstallFailed')))
    await runAction('detect')
  } finally {
    uninstalling.value = false
    uninstallOpen.value = false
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
const checkStyle = (check: LocalRdpCheck) =>
  localRdpCheckStyle(check, detection.value?.externallyManaged)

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
  }
  formError.value = ''
}
function changeAccountKind(value: unknown) {
  if (value !== 'existing' && value !== 'create') return
  account.value.kind = value
  if (value === 'create') account.value.sid = ''
  formError.value = ''
}
function selectAccount(sid: unknown) {
  if (typeof sid !== 'string') return
  account.value.sid = sid
}
async function submitAccount() {
  const invoke = window.electronAPI?.localRdp
  const accountName = submittedUsername()
  if (!invoke || !accountName || !canSubmitAccount.value) return
  adding.value = true
  formError.value = ''
  try {
    applyState(
      await invoke('add', {
        username: accountName,
        password: account.value.password,
        create: account.value.kind === 'create',
        grantAccess: true,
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
async function toggleConnection(channel: LocalRdpState['channels'][number]) {
  const invoke = window.electronAPI?.localRdp
  const action = localRdpConnectionAction(channel)
  if (!invoke || !supported.value || !localMode.value || !action) return
  if (action === 'connect' && (systemBusy.value || detection.value?.rebootStatus)) return
  if (action !== 'cancel' && acting.value.has(channel.id)) return
  acting.value.add(channel.id)
  try {
    if (action === 'connect') {
      applyState(await invoke('connect', { id: channel.id, resolution: resolution.value }))
    } else {
      applyState(await invoke('disconnect', { id: channel.id }))
    }
  } catch (error) {
    message.error(errorText(error, text('connectionFailed')))
    await refreshState(false)
  } finally {
    acting.value.delete(channel.id)
  }
}
async function channelAction(
  channel: LocalRdpState['channels'][number],
  action: 'show' | 'logoff'
) {
  const invoke = window.electronAPI?.localRdp
  if (!invoke || channel.phase !== 'connected' || acting.value.has(channel.id)) return
  acting.value.add(channel.id)
  try {
    applyState(await invoke(action, { id: channel.id }))
  } catch (error) {
    message.error(errorText(error, text(action === 'logoff' ? 'logoffFailed' : 'showFailed')))
    await refreshState(false)
  } finally {
    acting.value.delete(channel.id)
  }
}
watch(
  () => props.active,
  (active, _, onCleanup) => {
    if (!active || !window.electronAPI?.localRdp) return
    void refreshState()
    void runAction('detect')
    void loadResolution()
    const timer = setInterval(() => {
      if (!adding.value) void refreshState(false)
    }, 1500)
    onCleanup(() => clearInterval(timer))
  },
  { immediate: true }
)
onBeforeUnmount(() => {
  disposed = true
  finishSwitchUninstall()
})
watch(
  () => account.value.open,
  open => {
    if (!open) account.value.password = ''
  }
)
</script>
<template>
  <div>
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

    <SettingRow :label="text('resolution')" :hint="text('resolutionHint')">
      <a-select
        :value="resolution"
        class="resolution-select"
        :aria-label="text('resolution')"
        :disabled="!supported"
        :options="resolutionOptions"
        @change="changeResolution"
      />
    </SettingRow>

    <SettingRow stacked :label="text('detection')" :hint="text('description')">
      <div class="toolbar">
        <a-button :loading="detecting" :disabled="!supported" @click="runAction('detect')">
          <template #icon><AimOutlined /></template>
          {{ detecting ? text('detecting') : text('detect') }}
        </a-button>
        <a-button :disabled="!canUnlock" @click="unlockOpen = true">
          <template #icon><UnlockOutlined /></template>
          {{ text('unlock') }}
        </a-button>
        <a-button :disabled="!canUninstall" @click="uninstallOpen = true">
          <template #icon><DeleteOutlined /></template>
          {{ text('uninstall') }}
        </a-button>
        <a-button :loading="scanning" :disabled="!supported || scanning" @click="runAction('scan')">
          <template #icon><ScanOutlined /></template>
          {{ scanning ? text('scanning') : text('scan') }}
        </a-button>
        <a-button type="primary" :disabled="addLocked" @click="openAccountDialog">
          <template #icon><UserAddOutlined /></template>
          {{ text('addAccount') }}
        </a-button>
        <a-button v-if="needsIni" :disabled="addLocked" @click="openIniDialog">
          <template #icon><FileTextOutlined /></template>
          {{ text('getIni') }}
        </a-button>
      </div>

      <a-list v-if="checks.length" size="small" bordered :data-source="checks" class="result-list">
        <template #renderItem="{ item }">
          <a-list-item>
            <template #actions>
              <a-tag :color="checkStyle(item)[1]">
                {{ text(checkStyle(item)[0]) }}
              </a-tag>
            </template>
            <span class="list-text">{{ item.detail }}</span>
          </a-list-item>
        </template>
      </a-list>
      <a-alert v-if="restartNotice" type="warning" show-icon :message="restartNotice" />
      <LocalRdpRecovery
        v-if="apiAvailable && detection?.pendingRecovery"
        :detection="detection"
        :disabled="!supported || !state || state.busy"
        @updated="detection = $event"
        @refresh="runAction('detect')"
      />
    </SettingRow>

    <AppModal
      v-model:open="unlockOpen"
      :title="text('unlockTitle')"
      :ok-text="unlocking ? text('unlocking') : text('unlock')"
      :submitting="unlocking"
      :ok-disabled="!canUnlock"
      @ok="unlock"
    >
      <p>{{ text('unlockConfirm') }}</p>
    </AppModal>

    <AppModal
      v-model:open="uninstallOpen"
      :title="text('uninstallTitle')"
      :layer="forModeSwitch ? 'nested' : 'default'"
      :ok-text="uninstalling ? text('uninstalling') : text('uninstall')"
      :submitting="uninstalling"
      :ok-disabled="!canUninstall"
      :ok-danger="true"
      @ok="uninstallRdp"
    >
      <p>{{ text('uninstallConfirm') }}</p>
      <p v-if="forModeSwitch">{{ text('switchNotice') }}</p>
    </AppModal>

    <AppModal
      v-model:open="iniOpen"
      size="lg"
      :title="text('iniTitle')"
      :ok-text="savingIni ? text('iniSaving') : text('iniSave')"
      :submitting="savingIni"
      :ok-disabled="!iniContent.trim() || savingIni"
      @ok="saveIni"
    >
      <template #header>
        <div class="ini-modal-header">
          <span class="ini-modal-title">{{ text('iniTitle') }}</span>
          <a-button size="small" :disabled="savingIni" @click="openIniSource">
            <template #icon><LinkOutlined /></template>
            {{ text('getIni') }}
          </a-button>
        </div>
      </template>
      <p class="form-detail">{{ text('iniHint') }}</p>
      <a-textarea
        v-model:value="iniContent"
        class="ini-input"
        :rows="12"
        :disabled="savingIni"
        :placeholder="text('iniPlaceholder')"
        spellcheck="false"
      />
      <a-alert v-if="iniError" type="error" show-icon class="ini-alert" :message="iniError" />
    </AppModal>

    <SettingRow v-if="accounts !== null" stacked :label="text('scanTitle')">
      <div v-if="!availableAccounts.length" class="empty-hint">{{ text('noAccounts') }}</div>
      <a-list v-else size="small" bordered :data-source="availableAccounts" class="result-list">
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
              <LocalRdpTaskActions
                :key="item.id"
                :channel="item"
                :available="active && supported && localMode && !unlocking && !uninstalling"
                :acting="acting.has(item.id)"
                :system-busy="systemBusy || !!detection?.rebootStatus"
                @preview="channelAction(item, 'show')"
                @logoff="channelAction(item, 'logoff')"
                @connection="toggleConnection(item)"
              />
            </template>
            <div class="item-main">
              <div class="item-heading">
                <span class="item-name">{{ item.username }}</span>
                <a-tag :color="channelStyle(item)[1]">
                  {{ text(channelStyle(item)[0]) }}
                </a-tag>
                <a-tag v-if="item.phase === 'connected' && item.controlMode">
                  {{ text(item.controlMode === 'mas' ? 'controlMas' : 'controlManual') }}
                </a-tag>
              </div>
              <span v-if="item.phase === 'disconnecting'" class="list-detail">{{
                text('cleanupPending')
              }}</span>
              <span
                v-else-if="
                  item.phase === 'connected' && (!item.previewState || item.previewState === 'none')
                "
                class="list-detail"
                >{{ text('previewRequired') }}</span
              >
              <span v-if="item.phase === 'error' && item.detail" class="list-detail">{{
                errorText(item.detail, item.detail)
              }}</span>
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
        </a-form-item>
        <a-alert v-if="formError" type="error" show-icon :message="formError" />
      </a-form>
    </AppModal>
  </div>
</template>
<style scoped src="./localRdpSettings.css"></style>
