<script setup lang="ts">
import { computed, shallowRef } from 'vue'
import { useI18n } from 'vue-i18n'
import { message } from 'ant-design-vue'
import { WarningOutlined } from '@ant-design/icons-vue'
import { AppModal } from '@/components/ui'
import type {
  DesktopSessionPendingReboot,
  DesktopSessionRepair,
  DesktopSessionSnapshot,
} from '../../../electron/services/desktopSessionProtocol'

const { snapshot } = defineProps<{
  snapshot: DesktopSessionSnapshot | null
  blocked: boolean
  checking: boolean
  starting: boolean
}>()
const emit = defineEmits<{
  check: []
  'repair-finished': [code: string | undefined]
  'repair-cancelled': []
  'undo-finished': [code: string | undefined]
}>()
const repairing = defineModel<boolean>('repairing', { required: true })
const confirming = defineModel<boolean>('confirming', { required: true })
const { t, te } = useI18n()
const api = window.electronAPI
const repairConfirmation = shallowRef<DesktopSessionRepair[]>([])
const undoConfirmation = shallowRef<DesktopSessionPendingReboot | null>(null)
const allowPreservePendingReboot = shallowRef(false)
const pendingReboot = computed(() => snapshot?.pendingReboot)
const waitingForReboot = computed(() => pendingReboot.value?.status === 'pending_reboot')
const interrupted = computed(() => pendingReboot.value?.status === 'repair_interrupted')
const confirmationChanges = computed(
  () => undoConfirmation.value?.changes ?? repairConfirmation.value
)

function requestRepair() {
  if (pendingReboot.value || !snapshot?.repairPlan?.length) return
  undoConfirmation.value = null
  repairConfirmation.value = [...snapshot.repairPlan]
  allowPreservePendingReboot.value = false
  confirming.value = true
}

function requestUndo() {
  const pending = pendingReboot.value
  if (!pending?.canUndo) return
  repairConfirmation.value = []
  undoConfirmation.value = pending
  confirming.value = true
}

const diagnosticGroups = computed(() => {
  const checks = snapshot?.checks ?? []
  const isAccountCheck = (code: string) =>
    code.startsWith('account_source_') ||
    code.startsWith('microsoft_internet_') ||
    code === 'hello_only' ||
    code === 'limit_blank_password' ||
    code === 'credssp_ready'
  return [
    {
      title: 'environmentSection',
      items: checks.filter(check => !check.ok && !isAccountCheck(check.code)),
    },
    {
      title: 'accountSection',
      items: checks.filter(
        check =>
          isAccountCheck(check.code) && (check.code.startsWith('account_source_') || !check.ok)
      ),
    },
  ].filter(group => group.items.length)
})

function closeConfirmation() {
  confirming.value = false
  undoConfirmation.value = null
  repairConfirmation.value = []
  allowPreservePendingReboot.value = false
}

function cancelRepair() {
  const undoing = !!undoConfirmation.value
  closeConfirmation()
  if (!undoing) emit('repair-cancelled')
}

async function changeEnvironment() {
  const plan = repairConfirmation.value
  const undo = undoConfirmation.value
  const allowPreserve = allowPreservePendingReboot.value
  if (repairing.value || (!undo && !plan.length)) return
  let code: string | undefined
  repairing.value = true
  closeConfirmation()
  try {
    if (undo) {
      code = api?.desktopSessionUndoRepair
        ? await api.desktopSessionUndoRepair(undo.recordId)
        : 'host_unavailable'
    } else {
      code = api?.desktopSessionRepair
        ? await api.desktopSessionRepair(plan, allowPreserve)
        : 'host_unavailable'
    }
  } catch {
    code = undo ? 'environment_undo_failed' : 'environment_repair_failed'
    message.error(t(`bootstrap.desktopSession.errors.${code}`))
  } finally {
    repairing.value = false
  }
  if (undo) emit('undo-finished', code)
  else emit('repair-finished', code)
}

async function exportLogs() {
  try {
    await api?.desktopSessionExportLogs?.()
  } catch {
    message.error(t('bootstrap.desktopSession.exportLogsFailed'))
  }
}
</script>

<template>
  <template v-if="!snapshot?.closing">
    <a-alert
      v-if="pendingReboot"
      :type="waitingForReboot ? 'warning' : 'error'"
      show-icon
      :message="
        t(
          interrupted
            ? 'bootstrap.desktopSession.pendingReboot.interruptedTitle'
            : waitingForReboot
              ? 'bootstrap.desktopSession.pendingReboot.waitingTitle'
              : 'bootstrap.desktopSession.pendingReboot.failedTitle'
        )
      "
      :description="
        t(
          interrupted
            ? 'bootstrap.desktopSession.errors.environment_repair_interrupted'
            : waitingForReboot
              ? 'bootstrap.desktopSession.pendingReboot.waitingHelp'
              : 'bootstrap.desktopSession.pendingReboot.failedHelp'
        )
      "
    />
    <a-alert
      v-if="waitingForReboot && pendingReboot?.undoNeedsServiceStop"
      type="warning"
      show-icon
      :message="t('bootstrap.desktopSession.pendingReboot.undoServiceLimited')"
    />
    <a-button
      :loading="checking"
      :disabled="starting || repairing || confirming"
      @click="emit('check')"
    >
      {{ t('bootstrap.desktopSession.recheck') }}</a-button
    >
    <a-button
      v-if="!pendingReboot && snapshot?.repairPlan?.length"
      type="primary"
      :loading="repairing"
      :disabled="checking || starting || confirming || snapshot?.busy"
      @click="requestRepair"
    >
      {{ t('bootstrap.desktopSession.tryRepair') }}
    </a-button>
    <a-button
      v-if="pendingReboot?.canUndo"
      danger
      :loading="repairing"
      :disabled="checking || starting || confirming || snapshot?.busy"
      @click="requestUndo"
    >
      {{ t('bootstrap.desktopSession.pendingReboot.undo') }}
    </a-button>
    <!-- TODO: 文档站发布环境修复指南后，在此提供链接。 -->
    <a-alert
      v-if="!pendingReboot && !checking && blocked && !snapshot?.repairPlan?.length"
      type="warning"
      show-icon
      :message="t('bootstrap.desktopSession.recheckHint')"
    />
    <a-button
      v-if="
        pendingReboot ||
        snapshot?.code === 'environment_recheck_failed' ||
        snapshot?.code === 'environment_restore_failed' ||
        snapshot?.code === 'environment_repair_failed' ||
        snapshot?.code === 'environment_undo_failed'
      "
      @click="exportLogs"
    >
      {{ t('bootstrap.desktopSession.exportLogs') }}
    </a-button>
    <template v-if="!checking">
      <a-flex v-for="group in diagnosticGroups" :key="group.title" vertical gap="small">
        <a-typography-text strong>{{
          t(`bootstrap.desktopSession.${group.title}`)
        }}</a-typography-text>
        <a-typography-text
          v-for="item in group.items"
          :key="item.code"
          :type="item.required || item.code === 'hello_only' ? 'danger' : 'secondary'"
        >
          {{
            te(`bootstrap.desktopSession.diagnostics.${item.code}`)
              ? t(`bootstrap.desktopSession.diagnostics.${item.code}`)
              : item.code
          }}
        </a-typography-text>
      </a-flex>
    </template>
  </template>
  <AppModal
    :open="confirming"
    size="sm"
    :icon="WarningOutlined"
    :title="
      t(
        undoConfirmation
          ? 'bootstrap.desktopSession.pendingReboot.undoTitle'
          : 'bootstrap.desktopSession.repairTitle'
      )
    "
    :ok-text="
      t(
        undoConfirmation
          ? 'bootstrap.desktopSession.pendingReboot.undo'
          : 'bootstrap.desktopSession.repairContinue'
      )
    "
    :cancel-text="t('bootstrap.desktopSession.cancel')"
    ok-danger
    @ok="changeEnvironment"
    @cancel="cancelRepair"
  >
    <a-alert
      type="warning"
      show-icon
      :message="
        t(
          undoConfirmation
            ? 'bootstrap.desktopSession.pendingReboot.undoConfirm'
            : 'bootstrap.desktopSession.repairConfirm'
        )
      "
      :description="
        undoConfirmation?.undoNeedsServiceStop
          ? t(
              undoConfirmation.status === 'pending_reboot'
                ? 'bootstrap.desktopSession.pendingReboot.undoServiceLimited'
                : 'bootstrap.desktopSession.diagnostics.term_service_not_restored'
            )
          : undefined
      "
    />
    <ul>
      <li v-for="item in confirmationChanges" :key="item">
        {{ t(`bootstrap.desktopSession.repairs.${item}`) }}
      </li>
    </ul>
    <a-checkbox v-if="repairConfirmation.length" v-model:checked="allowPreservePendingReboot">
      {{ t('bootstrap.desktopSession.pendingReboot.allowPreserve') }}
    </a-checkbox>
  </AppModal>
</template>
