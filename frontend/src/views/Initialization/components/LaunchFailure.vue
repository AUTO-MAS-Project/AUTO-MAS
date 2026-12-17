<template>
  <div class="launch-failure" aria-live="assertive">
    <div class="failure-body">
      <h2 class="failure-title">
        <i class="failure-dot" aria-hidden="true"></i>
        {{ t('bootstrap.init.step.failed', { title }) }}
      </h2>

      <PluginConflictPanel
        v-if="visibleReport"
        :report="visibleReport"
        :uninstall-choices="repairPreview?.choices"
        :request-preview="repairPreview && !repairUnsupported ? previewRepair : undefined"
        :busy="previewing || updating"
        :allow-empty-retry="canRetryQuery"
        @selection-change="selection = $event"
        :changes="repairPreview && 'changes' in repairPreview ? repairPreview.changes : undefined"
      />
      <p v-else-if="message" class="failure-message">{{ message }}</p>
      <p v-if="previewMessage" class="failure-message" role="status">{{ previewMessage }}</p>
      <p v-if="noticeText" class="failure-notice">{{ noticeText }}</p>
      <p v-if="updateHint" class="failure-message">{{ updateHint }}</p>

      <div class="failure-actions">
        <a-button
          v-if="storedReport?.backup"
          :disabled="updating || previewing"
          @click="restoreBackup"
        >
          {{
            t('bootstrap.pluginConflict.restoreBackup', {
              time: new Date(storedReport.backup.completedAt).toLocaleString(),
            })
          }}
        </a-button>
        <a-button v-if="storedReport || startupBlocked" @click="exitRepair">
          {{ t('bootstrap.pluginConflict.exitRepair') }}
        </a-button>
        <a-button
          v-if="
            storedReport && canRetryQuery && !repairUnsupported && !repairPreview?.choices.length
          "
          :loading="previewing"
          :disabled="updating"
          @click="previewRepair([])"
        >
          {{ t('bootstrap.pluginConflict.retryQuery') }}
        </a-button>
        <a-button
          v-for="(action, index) in availableActions"
          :key="action.kind"
          :type="index === 0 ? 'primary' : 'text'"
          :loading="action.kind === 'run-doctor' && doctorRunning"
          :disabled="(updating || previewing) && action.kind !== 'open-log'"
          @click="runAction(action.kind)"
        >
          {{
            t(
              action.kind === 'retry' && retryPlan
                ? 'bootstrap.pluginConflict.reviewPlan'
                : action.labelKey
            )
          }}
        </a-button>
        <a-button
          v-if="runtimeMode === 'managed' && canUpdateRuntime"
          :loading="updating"
          :disabled="doctorRunning || previewing"
          @click="updateRuntime"
        >
          {{ t('bootstrap.init.failure.updateRuntime') }}
        </a-button>
        <a-button v-if="docsUrl" type="text" @click="emit('open-docs')">
          {{ t('bootstrap.init.backend.viewDocs') }}
        </a-button>
      </div>

      <p v-if="updateMessage" class="failure-message" role="status">{{ updateMessage }}</p>
      <a-progress
        v-if="updating && updateProgress !== undefined"
        :percent="updateProgress"
        size="small"
      />

      <details
        v-if="hasDetails"
        class="failure-details"
        :open="detailsOpen"
        @toggle="detailsOpen = ($event.target as HTMLDetailsElement).open"
      >
        <summary>{{ t('bootstrap.init.failure.details') }}</summary>

        <div v-if="doctorRunning" class="details-line">
          {{ t('bootstrap.init.failure.doctorRunning') }}
        </div>
        <template v-else-if="doctorChecks">
          <div v-if="doctorChecks.length > 0" class="doctor-checks">
            <span v-for="check in doctorChecks" :key="check.id" class="doctor-check">
              {{ check.name }}
              <b :class="{ bad: check.status !== 'ok' }">{{ check.message || check.status }}</b>
            </span>
          </div>
          <div v-else class="details-line">{{ t('bootstrap.init.failure.doctorEmpty') }}</div>
        </template>

        <pre v-if="failureLogs" class="failure-log">{{ failureLogs }}</pre>
      </details>

      <div class="failure-support">
        <p class="support-hint">{{ t('bootstrap.init.failure.exportLogsHint') }}</p>
        <a-space wrap>
          <a-button :loading="exportingLogs" @click="packageLogs">
            <template #icon><FileZipOutlined /></template>
            {{ t('bootstrap.logs.package') }}
          </a-button>
          <a-button class="failure-help" @click="handleJoinGroup">
            <template #icon><TeamOutlined /></template>
            {{ t('bootstrap.init.failure.joinGroup') }}
          </a-button>
        </a-space>
      </div>

      <p v-if="showSkipButton && !storedReport" class="failure-skip">
        <button type="button" :disabled="updating" @click="emit('skip')">
          {{ t('bootstrap.init.step.skip') }}
        </button>
        {{ t('bootstrap.init.step.skipConsequence') }}
      </p>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { message as feedback } from 'ant-design-vue'
import { FileZipOutlined, TeamOutlined } from '@ant-design/icons-vue'
import { useLogExport } from '@/composables/useLogExport'
import PluginConflictPanel, {
  type UninstallSelection,
} from '@/components/app/PluginConflictPanel.vue'
import { canPreviewStartup } from '../../../../electron/services/runtime/pluginConflictReport'
import type {
  OnlinePluginPreview,
  StartupRetry,
} from '../../../../electron/services/runtime/pluginConflictReport'
import type { RuntimeDoctorCheck, RuntimeFailureFields, RuntimeInitMode } from '@/types/electron'
import { useRuntimeBinaryUpdate } from '../useRuntimeBinaryUpdate'
import type {
  FailureAction,
  FailureActionKind,
  FailureNoticeKind,
} from '@/utils/initializationDecision'

defineOptions({ name: 'LaunchFailure' })

interface Props {
  /** 出问题的那一段，例如「安装依赖」。 */
  title: string
  /** 失败原因原文，来自 Runtime 或安装器。 */
  message?: string
  conflictReport?: NonNullable<RuntimeFailureFields['runtimeFailure']>['conflictReport']
  failureActions?: FailureAction[]
  failureNotice?: FailureNoticeKind | null
  failureLogs?: string
  doctorChecks?: RuntimeDoctorCheck[] | null
  doctorRunning?: boolean
  runtimeMode?: RuntimeInitMode
  startupBlocked?: boolean
  showSkipButton?: boolean
  /** 有排障文档可看时给出链接，目前只有后端启动段有。 */
  docsUrl?: string
}

const props = withDefaults(defineProps<Props>(), {
  message: '',
  conflictReport: undefined,
  failureActions: () => [],
  failureNotice: null,
  failureLogs: '',
  doctorChecks: null,
  doctorRunning: false,
  runtimeMode: 'managed',
  showSkipButton: false,
  docsUrl: '',
})

const emit = defineEmits<{
  action: [kind: FailureActionKind, repair?: StartupRetry]
  skip: []
  'open-docs': []
  'runtime-updated': []
}>()

const { t } = useI18n()
const storedReport = ref<Props['conflictReport']>()
const repairPreview = ref<OnlinePluginPreview>()
const lastSolveReport = ref<Props['conflictReport']>()
const repairUnsupported = computed(
  () => repairPreview.value && 'availability' in repairPreview.value
)
const previewing = ref(false)
const previewMessage = ref('')
const selection = ref<UninstallSelection>('empty')
const retryPlan = computed(() => {
  const preview = repairPreview.value
  return selection.value === 'matched' && preview && 'changes' in preview ? preview : undefined
})
let disposed = false
const visibleReport = computed(
  () => lastSolveReport.value ?? storedReport.value ?? props.conflictReport
)
const canRetryQuery = computed(() => {
  const result = repairPreview.value
  if (!result)
    return (
      storedReport.value?.outcome === 'query_incomplete' && canPreviewStartup(storedReport.value)
    )
  return (
    'report' in result &&
    (result.report?.outcome === 'query_incomplete' ||
      result.report?.outcome === 'uninstall_blocked' ||
      result.report?.code === 'UNINSTALL_BLOCKED')
  )
})
const availableActions = computed(() =>
  storedReport.value
    ? props.failureActions.filter(
        action =>
          action.kind === 'open-log' ||
          (action.kind === 'retry' &&
            (retryPlan.value ||
              (selection.value === 'empty' && storedReport.value?.outcome !== 'unsolvable')))
      )
    : props.failureActions
)
function restoreBackup() {
  const report = storedReport.value
  if (
    report?.operationId &&
    report.backup &&
    window.confirm(t('bootstrap.pluginConflict.restoreConfirm'))
  ) {
    emit('action', 'retry', {
      operationId: report.operationId,
      uninstalls: [],
      restoreBackupId: report.backup.id,
    })
  }
}
const exitRepair = () => window.electronAPI.appQuit()
function runAction(kind: FailureActionKind) {
  const preview = retryPlan.value
  if (kind === 'retry' && preview) {
    emit('action', kind, {
      operationId: preview.operationId,
      uninstalls: [...preview.changes.uninstalls],
    })
  } else emit('action', kind)
}
const { exportingLogs, packageLogs } = useLogExport()
const {
  updating,
  updateMessage,
  updateProgress,
  updateHint,
  canUpdateRuntime,
  checkForUpdate,
  updateRuntime,
} = useRuntimeBinaryUpdate(() => emit('runtime-updated'))
const SUPPORT_GROUP_URL = 'https://qm.qq.com/q/DEG4a3p0FG'

const noticeText = computed(() => {
  switch (props.failureNotice) {
    case 'internal-error':
      return t('bootstrap.init.failure.internalErrorNotice')
    case 'contact-support':
      return t('bootstrap.init.failure.contactSupportNotice')
    default:
      return ''
  }
})

// 诊断和日志合进同一个折叠，两者都没有时整块不出现。
const hasDetails = computed(
  () => Boolean(props.failureLogs) || props.doctorRunning || props.doctorChecks !== null
)

const detailsOpen = ref(false)

async function previewRepair(uninstalls?: string[]) {
  if (previewing.value || updating.value) return
  previewing.value = true
  previewMessage.value = ''
  try {
    const api = window.electronAPI
    const operationId = storedReport.value?.operationId
    // 新预检即使中断，也不能继续确认上一轮的结果。
    const previous = repairPreview.value
    if (previous && 'changes' in previous)
      repairPreview.value = { operationId: previous.operationId, choices: previous.choices }
    const result = await api.pluginStartupPreview?.(operationId, uninstalls)
    if (disposed || !result) return
    repairPreview.value = result
    if ('availability' in result) {
      previewMessage.value = t('bootstrap.pluginConflict.runtimeUnsupported')
    } else if ('report' in result && result.report) {
      const report = result.report
      if (report.outcome === 'unsolvable' || report.outcome === 'uninstall_blocked') {
        lastSolveReport.value = report
      } else if (report.message || report.code !== storedReport.value?.code) {
        // 预检查询失败时继续展示上一次有效报告；重试资格仍由最新预检结果决定。
        previewMessage.value = report.message || t('bootstrap.pluginConflict.retryFailed')
      }
    }
  } catch {
    if (!disposed) previewMessage.value = t('bootstrap.pluginConflict.retryFailed')
  } finally {
    previewing.value = false
  }
}

onMounted(async () => {
  if (props.runtimeMode === 'managed') void checkForUpdate()
  // 启动接管确认操作匹配后才传入修复报告，普通启动失败不读取旧记录。
  const report = props.conflictReport
  if (!report?.startupOutcome) return
  storedReport.value = report
  if (canPreviewStartup(report)) await previewRepair()
})

onUnmounted(() => {
  disposed = true
  if (storedReport.value && previewing.value)
    void window.electronAPI.pluginStartupPreviewCancel?.().catch(() => {})
})

async function handleJoinGroup() {
  const logger = window.electronAPI.getLogger('初始化求助')
  try {
    const result = await window.electronAPI.openUrl(SUPPORT_GROUP_URL)
    if (!result.success) throw new Error(String(result.error))
  } catch (error) {
    logger.error(`打开初始化求助群失败: ${error instanceof Error ? error.message : String(error)}`)
    feedback.error(t('bootstrap.comp.couldNotOpenLink'))
  }
}

// 「检查运行环境」的结果就落在这个折叠里，跑完不自动展开的话点了等于没反应。
watch(
  () => props.doctorRunning || props.doctorChecks !== null,
  hasDoctorResult => {
    if (hasDoctorResult) detailsOpen.value = true
  }
)
</script>

<style scoped>
.launch-failure {
  display: flex;
  inline-size: 100%;
  height: 100%;
  min-height: 0;
  justify-content: center;
  overflow-y: auto;
  padding: 44px 32px;
}

/* 与等待态同一个视觉锚点：内容放得下就上下居中，放不下时自动外边距归零，
   从顶部开始滚动（`align-items: center` 在溢出时会把顶部裁掉，不能用）。 */
.failure-body {
  inline-size: min(100%, 520px);
  margin-block: auto;
}

.failure-title {
  display: flex;
  align-items: center;
  gap: 10px;
  margin: 0;
  color: var(--ant-color-text);
  font-size: 20px;
  font-weight: 500;
  line-height: 1.5;
}

.failure-dot {
  flex: none;
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: var(--ant-color-error);
}

.failure-message {
  margin: 12px 0 0;
  color: var(--ant-color-text-secondary);
  font-size: 14px;
  line-height: 1.75;
  white-space: pre-wrap;
  word-break: break-word;
}

.failure-notice {
  margin: 10px 0 0;
  color: var(--ant-color-warning-text, var(--ant-color-text-secondary));
  font-size: 13px;
  line-height: 1.7;
}

.failure-actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  margin-top: 22px;
}

.launch-failure .failure-help {
  color: var(--ant-color-primary);
  background: var(--ant-color-primary-bg);
  border-color: var(--ant-color-primary-border);
}

.failure-support {
  margin-top: 24px;
  padding-top: 16px;
  border-top: 1px solid var(--ant-color-border-secondary);
}

.support-hint {
  margin: 0 0 12px;
  color: var(--ant-color-text-secondary);
  font-size: 13px;
  line-height: 1.75;
}

.launch-failure .failure-help:hover,
.launch-failure .failure-help:focus-visible {
  color: var(--ant-color-primary-hover);
  background: var(--ant-color-primary-bg-hover);
  border-color: var(--ant-color-primary-hover);
}

:global(html.dark .launch-failure .failure-help) {
  color: var(--ant-color-primary-hover);
  border-color: var(--ant-color-primary);
}

.failure-skip button:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}

.failure-details {
  margin-top: 16px;
  font-size: 13px;
}

.failure-details summary {
  color: var(--ant-color-text-secondary);
  cursor: pointer;
}

.details-line {
  margin-top: 10px;
  color: var(--ant-color-text-tertiary);
  font-size: 12px;
}

.doctor-checks {
  display: flex;
  flex-wrap: wrap;
  gap: 6px 16px;
  margin-top: 10px;
  color: var(--ant-color-text-tertiary);
  font-size: 12px;
}

.doctor-check b {
  font-weight: 500;
  color: var(--ant-color-text-secondary);
}

.doctor-check b.bad {
  color: var(--ant-color-error);
}

.failure-log {
  max-height: 240px;
  margin: 10px 0 0;
  padding: 11px 13px;
  border: 1px solid var(--ant-color-border-secondary);
  border-radius: 8px;
  background: var(--ant-color-fill-quaternary);
  color: var(--ant-color-text-secondary);
  font-family: Consolas, 'Courier New', monospace;
  font-size: 11.5px;
  line-height: 1.75;
  overflow: auto;
  white-space: pre-wrap;
  word-break: break-word;
}

.failure-skip {
  margin: 26px 0 0;
  color: var(--ant-color-text-tertiary);
  font-size: 12.5px;
}

.failure-skip button {
  padding: 0;
  border: 0;
  background: none;
  color: var(--ant-color-text-tertiary);
  font: inherit;
  text-decoration: underline;
  text-underline-offset: 3px;
  cursor: pointer;
}

.failure-skip button:hover {
  color: var(--ant-color-text-secondary);
}

@media (max-width: 720px) {
  .launch-failure {
    padding: 28px 20px;
  }
}
</style>
