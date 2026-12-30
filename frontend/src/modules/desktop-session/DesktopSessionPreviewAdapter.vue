<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, shallowRef } from 'vue'
import { useI18n } from 'vue-i18n'
import { message } from 'ant-design-vue'
import {
  DESKTOP_SESSION_CREDENTIAL_ERRORS,
  desktopSessionRebootCode,
  type DesktopSessionPendingRequest,
  type DesktopSessionRequest,
  type DesktopSessionSnapshot,
} from '../../../electron/services/desktopSessionProtocol'

import DesktopSessionDiagnostics from './DesktopSessionDiagnostics.vue'
import SessionPreviewWindow from './SessionPreviewWindow.vue'
import { useSessionPreviewBounds } from './useSessionPreviewBounds'
import { useSessionPreviewControl } from './useSessionPreviewControl'

const { t, te } = useI18n()
const preview = ref<InstanceType<typeof SessionPreviewWindow>>()
const snapshot = shallowRef<DesktopSessionSnapshot | null>(null)
const pending = shallowRef<DesktopSessionPendingRequest | null>(null)
const readingPending = ref(false)
const resolution = ref<DesktopSessionRequest['resolution']>('1080p')
const confirmingRepair = ref(false)
const repairing = ref(false)
const starting = ref(false)
const checking = ref(true)
const volume = ref(0)
const disposers: (() => void)[] = []
const api = window.electronAPI

const { changingControl, controlNotice, changeControlMode } = useSessionPreviewControl(
  () => (snapshot.value?.state === 'connected' ? snapshot.value.controlMode : undefined),
  async mode => {
    const result = await api?.desktopSessionSetControlMode?.(mode)
    return result?.code ? undefined : result?.controlMode
  },
  () => snapshot.value?.sessionId
)

const statusText = computed(() => {
  if (snapshot.value?.closing) return t('bootstrap.desktopSession.closing')
  if (checking.value) return t('bootstrap.desktopSession.checking')
  if (snapshot.value?.pendingReboot?.status === 'pending_reboot')
    return t('bootstrap.desktopSession.pendingReboot.waitingTitle')
  if (snapshot.value?.pendingReboot?.status === 'reboot_recheck_failed')
    return t('bootstrap.desktopSession.pendingReboot.failedTitle')
  if (snapshot.value?.pendingReboot?.status === 'repair_interrupted')
    return t('bootstrap.desktopSession.pendingReboot.interruptedTitle')
  if (blocked.value) return t('bootstrap.desktopSession.blocked')
  if (starting.value || snapshot.value?.state === 'connecting')
    return t('bootstrap.desktopSession.starting')
  return snapshot.value?.state === 'connected'
    ? t('bootstrap.desktopSession.connected')
    : snapshot.value?.state === 'disconnected'
      ? t('bootstrap.desktopSession.disconnected')
      : t('bootstrap.desktopSession.idle')
})
const running = computed(() => snapshot.value?.state === 'connected')
const blocked = computed(
  () =>
    !!snapshot.value?.pendingReboot ||
    snapshot.value?.state === 'blocked' ||
    !snapshot.value?.checks.length ||
    snapshot.value.checks.some(item => item.required && !item.ok)
)
const canStart = computed(
  () =>
    !checking.value &&
    !blocked.value &&
    !starting.value &&
    !readingPending.value &&
    !confirmingRepair.value &&
    !repairing.value &&
    !snapshot.value?.busy &&
    !snapshot.value?.closing
)
const errorText = computed(() => {
  const code = snapshot.value?.code
  const pending = snapshot.value?.pendingReboot
  if (pending && code === desktopSessionRebootCode(pending.status)) return ''
  return code
    ? te(`bootstrap.desktopSession.errors.${code}`)
      ? t(`bootstrap.desktopSession.errors.${code}`)
      : t('bootstrap.desktopSession.operationFailed', { code })
    : ''
})
const errorSection = computed(() => {
  const code = snapshot.value?.code
  if (!code) return undefined
  if (code === 'rdp_home_compatibility') return t('bootstrap.desktopSession.compatibilitySection')
  if (DESKTOP_SESSION_CREDENTIAL_ERRORS.has(code) || code === 'account_locked')
    return t('bootstrap.desktopSession.accountSection')
  if (code.startsWith('environment_')) return t('bootstrap.desktopSession.environmentSection')
  return undefined
})
const authenticationDetail = computed(() => {
  const event = snapshot.value?.authenticationFailure
  return event
    ? t('bootstrap.desktopSession.authenticationDetail', {
        ...event,
        time: new Date(event.time).toLocaleString(),
      })
    : ''
})

const { reportBounds, syncBoundsNow } = useSessionPreviewBounds(
  () => preview.value?.viewport,
  ({ x, y, width, height }) => ({
    x: Math.round(x),
    y: Math.round(y),
    width: Math.round(width),
    height: Math.round(height),
  }),
  bounds => api?.desktopSessionBounds?.(bounds)
)

async function check() {
  checking.value = true
  try {
    snapshot.value = (await api?.desktopSessionCheck?.()) ?? null
  } finally {
    checking.value = false
  }
  const handledPending = await readPending()
  if (!handledPending && !pending.value && !running.value) void start()
}

function showEnvironmentResult(code: string | undefined) {
  if (code && snapshot.value) snapshot.value = { ...snapshot.value, code }
}

function onRepairFinished(code: string | undefined) {
  showEnvironmentResult(code)
  if (!blocked.value && !snapshot.value?.code && !running.value) void start()
}

async function start() {
  if (!canStart.value) return
  const request = pending.value
  starting.value = true
  syncBoundsNow()
  try {
    const response = await api?.desktopSessionStart?.({
      resolution: resolution.value,
      taskConnectId: request?.taskConnectId,
    })
    if (!response) return
    if (!response.code || request?.forTask) pending.value = null
    if (response.code && snapshot.value) snapshot.value = { ...snapshot.value, code: response.code }
  } catch {
    message.error(t('bootstrap.desktopSession.startFailed'))
  } finally {
    starting.value = false
    if (!pending.value) void readPending()
  }
}

async function cancelTaskConnect() {
  const request = pending.value
  if (request?.taskConnectId === undefined) return
  await api?.desktopSessionCancelTaskConnect?.(request.taskConnectId)
  if (pending.value === request) pending.value = null
  await readPending()
}

async function readPending() {
  if (readingPending.value || checking.value || starting.value || pending.value) return true
  readingPending.value = true
  try {
    const request = await api?.desktopSessionPending?.()
    if (!request || (request.forTask && snapshot.value?.pendingReboot)) return false
    pending.value = request
    if (!running.value) {
      resolution.value = request.resolution
    }
  } finally {
    readingPending.value = false
  }
  if (canStart.value) void start()
  return true
}

onMounted(async () => {
  const state = api?.onDesktopSessionState?.(value => {
    snapshot.value = value
    // The main process has already failed the automatic task connection.
    if (value.pendingReboot && pending.value?.forTask) pending.value = null
  })
  const incoming = api?.onDesktopSessionPending?.(() => void readPending())
  if (state) disposers.push(state)
  if (incoming) disposers.push(incoming)
  syncBoundsNow()
  await check()
})
onBeforeUnmount(() => {
  disposers.forEach(dispose => dispose())
})
</script>

<template>
  <SessionPreviewWindow
    ref="preview"
    :control="
      running && snapshot?.controlMode
        ? {
            mode: snapshot.controlMode,
            masLabel: t('bootstrap.desktopSession.controlMas'),
            manualLabel: t('bootstrap.desktopSession.controlManual'),
            masHint: t('bootstrap.desktopSession.controlMasHintLogoff'),
            manualHint: t('bootstrap.desktopSession.controlManualHint'),
            failure: t('bootstrap.desktopSession.controlFailed'),
            disabled: changingControl || !!snapshot.closing,
            notice: snapshot.closing ? undefined : controlNotice,
          }
        : undefined
    "
    :status="
      snapshot?.closing || checking || starting
        ? 'processing'
        : snapshot?.pendingReboot?.status === 'pending_reboot'
          ? 'warning'
          : blocked
            ? 'error'
            : running
              ? 'success'
              : 'default'
    "
    :text="statusText"
    :size="running ? snapshot?.size : undefined"
    @resize="reportBounds"
    @change="changeControlMode"
  >
    <template #status>
      <a-tag v-if="snapshot?.executing && !snapshot?.closing" color="processing">
        {{ t('bootstrap.desktopSession.running') }}</a-tag
      >
    </template>
    <template #actions>
      <a-space v-if="running">
        <label for="desktop-volume">{{ t('bootstrap.desktopSession.volume') }}</label>
        <a-slider
          id="desktop-volume"
          v-model:value="volume"
          class="volume"
          @change="(value: number) => api?.desktopSessionVolume?.(value)"
        />
      </a-space>
      <a-button
        v-if="(!running || pending) && !blocked"
        :disabled="!canStart"
        :loading="starting"
        type="primary"
        @click="start()"
      >
        {{ t('bootstrap.desktopSession.start') }}
      </a-button>
      <a-button @click="api?.desktopSessionLogs?.()">
        {{ t('bootstrap.desktopSession.viewLogs') }}</a-button
      >
    </template>
    <template #alerts>
      <a-alert
        v-if="snapshot?.closing"
        type="info"
        show-icon
        :message="t('bootstrap.desktopSession.closingHint')"
      />
      <a-alert
        v-else-if="errorText"
        type="warning"
        show-icon
        :message="errorSection ?? errorText"
        :description="errorSection ? errorText : undefined"
      />
      <a-alert
        v-if="snapshot?.credentialWarning"
        type="warning"
        show-icon
        :message="t('bootstrap.desktopSession.errors.credential_save_failed')"
      />
    </template>
    <a-flex v-if="!running || snapshot?.closing" vertical gap="middle" class="empty">
      <template v-if="snapshot?.closing">
        <a-spin />
      </template>
      <DesktopSessionDiagnostics
        v-if="!running"
        v-model:repairing="repairing"
        v-model:confirming="confirmingRepair"
        :snapshot="snapshot"
        :blocked="blocked"
        :checking="checking"
        :starting="starting"
        @check="check"
        @repair-finished="onRepairFinished"
        @repair-cancelled="cancelTaskConnect"
        @undo-finished="showEnvironmentResult"
      />
    </a-flex>
    <template #footer>
      <a-typography-paragraph v-if="authenticationDetail" type="secondary">
        {{ authenticationDetail }}
      </a-typography-paragraph>
    </template>
  </SessionPreviewWindow>
</template>

<style scoped>
.volume {
  min-width: 96px;
}
.empty {
  align-self: center;
  justify-self: center;
  padding: 16px;
  max-width: 680px;
}
</style>
