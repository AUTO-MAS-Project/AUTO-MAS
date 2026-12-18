<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, shallowRef } from 'vue'
import { useI18n } from 'vue-i18n'
import { message } from 'ant-design-vue'
import {
  DESKTOP_SESSION_CREDENTIAL_ERRORS,
  desktopSessionRebootCode,
  type DesktopSessionControlMode,
  type DesktopSessionPendingRequest,
  type DesktopSessionRequest,
  type DesktopSessionSnapshot,
  type DesktopQueueResult,
} from '../../../electron/services/desktopSessionProtocol'

import DesktopSessionDiagnostics from './DesktopSessionDiagnostics.vue'

const { t, te } = useI18n()
const preview = ref<HTMLElement | null>(null)
const snapshot = shallowRef<DesktopSessionSnapshot | null>(null)
const pending = shallowRef<DesktopSessionPendingRequest | null>(null)
const readingPending = ref(false)
const results = shallowRef<DesktopQueueResult[]>([])
const resolution = ref<DesktopSessionRequest['resolution']>('1080p')
const confirmingRepair = ref(false)
const repairing = ref(false)
const starting = ref(false)
const checking = ref(true)
const volume = ref(0)
const changingControl = ref(false)
const disposers: (() => void)[] = []
const api = window.electronAPI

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
const masHint = computed(() =>
  t(
    snapshot.value?.idleClosePolicy === 'logoff'
      ? 'bootstrap.desktopSession.controlMasHintLogoff'
      : 'bootstrap.desktopSession.controlMasHint'
  )
)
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

function queueResultText(result: DesktopQueueResult) {
  if (result.taskId) {
    return result.executionSession === 'main'
      ? t('bootstrap.desktopSession.mainDispatched')
      : t('bootstrap.desktopSession.dispatched')
  }
  const dispatchReasonKey = `bootstrap.desktopSession.dispatchReasons.${result.reason}`
  if (result.reason && te(dispatchReasonKey)) return t(dispatchReasonKey)
  if (result.code === 'target_missing') return t('bootstrap.desktopSession.targetMissing')
  if (result.code === 'power_action') return t('bootstrap.desktopSession.powerAction')
  if (result.code === 'unsupported_target') {
    return result.reason
      ? t(`bootstrap.desktopSession.reasons.${result.reason}`)
      : t('bootstrap.desktopSession.unsupportedTarget')
  }
  return t('bootstrap.desktopSession.dispatchFailed')
}

function reportBounds() {
  if (!preview.value) return
  const { x, y, width, height } = preview.value.getBoundingClientRect()
  if (width >= 1 && height >= 1) {
    api?.desktopSessionBounds?.({
      x: Math.round(x),
      y: Math.round(y),
      width: Math.round(width),
      height: Math.round(height),
    })
  }
}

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
  results.value = []
  reportBounds()
  try {
    const response = await api?.desktopSessionStart?.({
      queueIds: request?.queueIds ?? [],
      resolution: resolution.value,
      taskConnectId: request?.taskConnectId,
    })
    if (!response) return
    results.value = response.queues
    {
      if (!response.code || request?.forTask) pending.value = null
      if (response.code && snapshot.value)
        snapshot.value = { ...snapshot.value, code: response.code }
    }
  } catch {
    message.error(t('bootstrap.desktopSession.startFailed'))
  } finally {
    starting.value = false
    if (!pending.value) void readPending()
  }
}

async function changeControlMode(mode: DesktopSessionControlMode) {
  if (changingControl.value || snapshot.value?.controlMode === mode) return
  changingControl.value = true
  try {
    const result = await api?.desktopSessionSetControlMode?.(mode)
    if (!result || result.code || result.controlMode !== mode) {
      message.error(t('bootstrap.desktopSession.controlFailed'))
    } else if (mode === 'mas') {
      message.info(t('bootstrap.desktopSession.controlMasIdle'))
    }
  } catch {
    message.error(t('bootstrap.desktopSession.controlFailed'))
  } finally {
    changingControl.value = false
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

let observer: ResizeObserver | undefined
onMounted(async () => {
  const state = api?.onDesktopSessionState?.(value => {
    snapshot.value = value
    // The main process has already failed the automatic task connection.
    if (value.pendingReboot && pending.value?.forTask) pending.value = null
  })
  const incoming = api?.onDesktopSessionPending?.(() => void readPending())
  if (state) disposers.push(state)
  if (incoming) disposers.push(incoming)
  if (preview.value) {
    observer = new ResizeObserver(reportBounds)
    observer.observe(preview.value)
  }
  reportBounds()
  await check()
})
onBeforeUnmount(() => {
  observer?.disconnect()
  disposers.forEach(dispose => dispose())
})
</script>

<template>
  <main class="desktop-window">
    <header class="desktop-bar">
      <a-flex align="center" wrap="wrap" gap="small">
        <a-badge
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
        />
        <a-typography-text v-if="running && snapshot?.size" type="secondary">
          {{ snapshot.size?.join(' × ') }}
        </a-typography-text>
        <a-tag v-if="snapshot?.executing && !snapshot?.closing" color="processing">
          {{ t('bootstrap.desktopSession.running') }}</a-tag
        >
      </a-flex>
      <a-space wrap>
        <a-space-compact v-if="running && snapshot?.controlMode">
          <a-button
            size="small"
            :type="snapshot.controlMode === 'mas' ? 'primary' : 'default'"
            :aria-pressed="snapshot.controlMode === 'mas'"
            :disabled="changingControl || snapshot.closing"
            :title="masHint"
            @click="changeControlMode('mas')"
            >{{ t('bootstrap.desktopSession.controlMas') }}</a-button
          >
          <a-button
            size="small"
            :type="snapshot.controlMode === 'manual' ? 'primary' : 'default'"
            :aria-pressed="snapshot.controlMode === 'manual'"
            :disabled="changingControl || snapshot.closing"
            :title="t('bootstrap.desktopSession.controlManualHint')"
            @click="changeControlMode('manual')"
            >{{ t('bootstrap.desktopSession.controlManual') }}</a-button
          >
        </a-space-compact>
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
          {{
            pending?.queueIds.length
              ? t('bootstrap.desktopSession.startSelected')
              : t('bootstrap.desktopSession.start')
          }}
        </a-button>
        <a-button v-if="running" danger @click="api?.desktopSessionLogout?.()">{{
          t('bootstrap.desktopSession.closeLogoff')
        }}</a-button>
        <a-button @click="api?.desktopSessionLogs?.()">
          {{ t('bootstrap.desktopSession.viewLogs') }}</a-button
        >
      </a-space>
    </header>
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
    <div ref="preview" class="desktop-viewport">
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
    </div>
    <a-typography-paragraph v-if="authenticationDetail" type="secondary">
      {{ authenticationDetail }}
    </a-typography-paragraph>
    <a-flex v-if="results.length" vertical class="dispatch-results">
      <a-typography-text
        v-for="result in results"
        :key="result.queueId"
        :type="result.taskId ? 'success' : 'danger'"
      >
        {{ result.label }} · {{ queueResultText(result) }}
      </a-typography-text>
    </a-flex>
  </main>
</template>

<style scoped>
.desktop-window {
  display: flex;
  flex-direction: column;
  height: 100vh;
  padding: 12px;
  gap: 8px;
  box-sizing: border-box;
}
.desktop-bar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
}
.desktop-viewport {
  display: grid;
  min-height: 180px;
  flex: 1;
  overflow: auto;
  background: var(--app-color-bg-container, var(--ant-color-bg-container));
}
.volume {
  min-width: 96px;
}
.empty {
  align-self: center;
  justify-self: center;
  padding: 16px;
  max-width: 680px;
}
.dispatch-results {
  max-height: 100px;
  overflow: auto;
}
</style>
