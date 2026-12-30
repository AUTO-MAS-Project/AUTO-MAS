<script setup lang="ts">
import { computed, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { CheckCircleFilled, LoadingOutlined, WarningFilled } from '@ant-design/icons-vue'
import AppModal from '@/shared/ui/AppModal.vue'
import PluginConflictPanel from '@/core/plugins/PluginConflictPanel.vue'
import { useNavigateTo } from '@/core/navigation/navigateTo'
import type { PluginBatchController } from '../usePluginBatch'

const navigateTo = useNavigateTo()
const { batch } = defineProps<{ batch: PluginBatchController }>()
const emit = defineEmits<{ showInstalled: [] }>()
const { t } = useI18n()
const policy = ref<'wait' | 'stop'>('wait')

const phase = computed(() => batch.state.value.phase)
const editable = computed(() => ['idle', 'cancelled', 'failed'].includes(phase.value))
const inProgress = computed(() => ['planning', 'applying', 'handoff'].includes(phase.value))
const canCancel = computed(() => ['applying', 'planning'].includes(phase.value))
const changes = computed(() =>
  phase.value === 'confirm' ? batch.state.value.plan?.changes : undefined
)
const choices = computed(
  () => batch.state.value.plan?.choices ?? batch.state.value.report?.choices ?? []
)
const uninstallChoices = computed(
  () => new Map(choices.value.map(choice => [choice.pluginName, choice] as const))
)

const title = computed(() => {
  switch (phase.value) {
    case 'confirm':
      return t('bootstrap.pluginBatch.titleConfirm')
    case 'planning':
    case 'applying':
    case 'handoff':
      return t('bootstrap.pluginBatch.titleProgress')
    case 'done':
      return t('bootstrap.pluginBatch.titleDone')
    case 'rolled_back':
      return t('bootstrap.pluginBatch.titleRolledBack')
    case 'repair':
      return t('bootstrap.pluginBatch.titleRepair')
    default:
      return t('bootstrap.pluginBatch.titleDraft')
  }
})

const progressText = computed(() => {
  if (phase.value === 'planning') return t('bootstrap.pluginBatch.progress.planning')
  if (phase.value === 'applying') return t('bootstrap.pluginBatch.progress.applying')
  if (phase.value === 'handoff') return t('bootstrap.pluginBatch.progress.handoff')
  return t('bootstrap.pluginBatch.progress.generic')
})

const totalChanges = computed(
  () =>
    batch.count.value ||
    (changes.value?.resolved.length ?? 0) + (changes.value?.uninstalls.length ?? 0)
)

/** 计划里除明确点选之外还会被联动调整的依赖数量。 */
const dependencyCount = computed(() => {
  if (!changes.value) return 0
  const selected = new Set<string>()
  for (const item of batch.draft.value.installs) selected.add(item.packageName)
  for (const name of batch.draft.value.uninstalls) {
    selected.add(uninstallChoices.value.get(name)?.packageName ?? name)
  }
  return [...changes.value.resolved, ...(changes.value.removed ?? [])].filter(
    item => !selected.has(item.packageName)
  ).length
})

const showTaskChoice = computed(
  () =>
    phase.value === 'confirm' &&
    (Boolean(batch.state.value.taskCount) || Boolean(batch.state.value.hasBackgroundWork))
)

const techRows = computed(() => {
  const rows: { label: string; value: string }[] = []
  if (batch.state.value.operationId) {
    rows.push({
      label: t('bootstrap.pluginBatch.operationLabel'),
      value: batch.state.value.operationId,
    })
  }
  if (changes.value?.sourceCommit) {
    rows.push({
      label: t('bootstrap.pluginBatch.sourceCommit'),
      value: changes.value.sourceCommit,
    })
  }
  if (changes.value?.lockSha256) {
    rows.push({
      label: t('bootstrap.pluginBatch.changeDigest'),
      value: changes.value.lockSha256,
    })
  }
  if (inProgress.value && batch.state.value.message) {
    rows.push({
      label: t('bootstrap.pluginBatch.statusDetail'),
      value: batch.state.value.message,
    })
  }
  return rows
})

function showInstalled() {
  batch.edit()
  emit('showInstalled')
}
function openRepair() {
  if (batch.state.value.canEnterRepair)
    void navigateTo('/initialization', {
      query: { pluginBatchRepair: batch.state.value.operationId },
    })
  else void window.electronAPI.appRestart()
}
</script>

<template>
  <AppModal
    :open="batch.open.value"
    :title="title"
    footer="none"
    wrap-class-name="plugin-batch-modal-wrap"
    :mask-closable="false"
    :closable="!batch.running.value"
    :keyboard="!batch.running.value"
    @cancel="batch.edit"
  >
    <div class="batch-dialog">
      <!-- 第一步：确认要变更的插件 -->
      <template v-if="editable">
        <div v-if="batch.count.value" class="batch-list">
          <div
            v-for="item in batch.draft.value.installs"
            :key="`install-${item.pluginName}`"
            class="batch-item"
          >
            <span class="batch-badge is-install">{{
              t('bootstrap.pluginBatch.installLabel')
            }}</span>
            <div class="batch-item-main">
              <span class="batch-item-name">{{ item.pluginName }}</span>
              <span class="batch-item-meta">{{ item.version }}</span>
            </div>
            <a-button type="text" size="small" @click="batch.remove(item.pluginName)">
              {{ t('bootstrap.pluginBatch.remove') }}
            </a-button>
          </div>
          <div
            v-for="name in batch.draft.value.uninstalls"
            :key="`uninstall-${name}`"
            class="batch-item"
          >
            <span class="batch-badge is-uninstall">
              {{ t('bootstrap.pluginBatch.uninstallLabel') }}
            </span>
            <div class="batch-item-main">
              <span class="batch-item-name">
                {{ uninstallChoices.get(name)?.displayName || name }}
              </span>
              <span class="batch-item-meta">{{ t('bootstrap.pluginBatch.keepData') }}</span>
            </div>
            <a-button type="text" size="small" @click="batch.remove(name)">
              {{ t('bootstrap.pluginBatch.remove') }}
            </a-button>
          </div>
        </div>
        <div v-else class="batch-empty">{{ t('bootstrap.pluginBatch.draftEmpty') }}</div>

        <PluginConflictPanel
          v-if="batch.state.value.report"
          class="batch-conflict"
          :report="batch.state.value.report"
          :uninstall-choices="batch.state.value.report.choices"
          v-model:selected-uninstalls="batch.draft.value.uninstalls"
          :request-preview="batch.preview"
          allow-cleared-selection
        />
        <a-alert
          v-else-if="phase === 'failed'"
          type="error"
          show-icon
          class="batch-alert"
          :message="batch.state.value.message"
        />

        <div class="batch-footer">
          <a-button v-if="!batch.count.value" @click="batch.edit">
            {{ t('core.common.close') }}
          </a-button>
          <a-button v-else type="primary" :disabled="!batch.count.value" @click="batch.preview()">
            {{ t('bootstrap.pluginBatch.preview') }}
          </a-button>
        </div>
      </template>

      <!-- 第二步：核对变更 -->
      <template v-else-if="phase === 'confirm'">
        <div class="batch-summary">
          <div class="batch-summary-text">
            <h3>{{ t('bootstrap.pluginBatch.confirmSummary', { count: totalChanges }) }}</h3>
            <p class="batch-hint">{{ t('bootstrap.pluginBatch.confirmHint') }}</p>
          </div>
        </div>

        <div v-if="batch.count.value" class="batch-list">
          <div
            v-for="item in batch.draft.value.installs"
            :key="`confirm-install-${item.pluginName}`"
            class="batch-item"
          >
            <span class="batch-badge is-install">{{
              t('bootstrap.pluginBatch.installLabel')
            }}</span>
            <div class="batch-item-main">
              <span class="batch-item-name">{{ item.pluginName }}</span>
              <span class="batch-item-meta">{{ item.version }}</span>
            </div>
          </div>
          <div
            v-for="name in batch.draft.value.uninstalls"
            :key="`confirm-uninstall-${name}`"
            class="batch-item"
          >
            <span class="batch-badge is-uninstall">
              {{ t('bootstrap.pluginBatch.uninstallLabel') }}
            </span>
            <div class="batch-item-main">
              <span class="batch-item-name">
                {{ uninstallChoices.get(name)?.displayName || name }}
              </span>
            </div>
          </div>
        </div>

        <p v-if="dependencyCount" class="batch-note">
          {{ t('bootstrap.pluginBatch.dependencies', { count: dependencyCount }) }}
        </p>
        <a-alert
          v-if="batch.draft.value.uninstalls.length"
          type="info"
          show-icon
          class="batch-alert"
          :message="t('bootstrap.pluginBatch.preserveData')"
        />

        <div v-if="showTaskChoice" class="batch-task-box">
          <div class="batch-task-title">
            {{
              batch.state.value.hasBackgroundWork && !batch.state.value.taskCount
                ? t('bootstrap.pluginBatch.background')
                : t('bootstrap.pluginBatch.taskTitle', {
                    count: batch.state.value.taskCount ?? 0,
                  })
            }}
          </div>
          <p class="batch-hint">{{ t('bootstrap.pluginBatch.taskHint') }}</p>
          <a-radio-group v-model:value="policy" class="batch-policy">
            <a-radio value="wait">{{ t('bootstrap.pluginBatch.wait') }}</a-radio>
            <a-radio value="stop">{{ t('bootstrap.pluginBatch.stop') }}</a-radio>
          </a-radio-group>
        </div>

        <div class="batch-footer">
          <a-button @click="batch.edit">{{ t('bootstrap.pluginBatch.edit') }}</a-button>
          <a-button type="primary" @click="batch.confirm(policy)">
            {{ t('bootstrap.pluginBatch.apply') }}
          </a-button>
        </div>
      </template>

      <!-- 应用过程中 -->
      <template v-else-if="inProgress">
        <div class="batch-status">
          <LoadingOutlined spin class="batch-status-icon is-primary" />
          <p class="batch-status-text">{{ progressText }}</p>
          <p v-if="batch.state.value.taskCount" class="batch-hint">
            {{ t('bootstrap.pluginBatch.taskTitle', { count: batch.state.value.taskCount }) }}
          </p>
        </div>
        <div v-if="canCancel" class="batch-footer is-center">
          <a-button @click="batch.cancel">{{ t('core.common.cancel') }}</a-button>
        </div>
      </template>

      <!-- 完成 -->
      <template v-else-if="phase === 'done'">
        <div class="batch-status">
          <CheckCircleFilled class="batch-status-icon is-success" />
          <p class="batch-status-text">{{ t('bootstrap.pluginBatch.done') }}</p>
        </div>
        <div class="batch-footer is-center">
          <a-button type="primary" @click="showInstalled">
            {{ t('core.plugins.tab.installed') }}
          </a-button>
        </div>
      </template>

      <!-- 已回滚 -->
      <template v-else-if="phase === 'rolled_back'">
        <div class="batch-status">
          <WarningFilled class="batch-status-icon is-warning" />
          <p class="batch-status-text">{{ t('bootstrap.pluginBatch.rolledBack') }}</p>
          <p v-if="batch.state.value.message" class="batch-hint">
            {{ batch.state.value.message }}
          </p>
        </div>
        <div class="batch-footer is-center">
          <a-button @click="batch.edit">{{ t('core.common.close') }}</a-button>
        </div>
      </template>

      <!-- 需要修复 -->
      <template v-else-if="phase === 'repair'">
        <a-alert
          type="error"
          show-icon
          class="batch-alert"
          :message="t('bootstrap.pluginBatch.repair')"
          :description="batch.state.value.message"
        />
        <PluginConflictPanel class="batch-conflict" :report="batch.state.value.report" />
        <div class="batch-footer">
          <a-button type="primary" @click="openRepair">
            {{
              t(
                batch.state.value.canEnterRepair
                  ? 'bootstrap.pluginBatch.openRepair'
                  : 'bootstrap.misc.restartApp'
              )
            }}
          </a-button>
        </div>
      </template>

      <!-- 兜底状态 -->
      <template v-else>
        <div class="batch-status">
          <LoadingOutlined class="batch-status-icon is-primary" />
          <p class="batch-status-text">
            {{ batch.state.value.message || t('bootstrap.pluginBatch.progress.generic') }}
          </p>
        </div>
        <div v-if="canCancel" class="batch-footer is-center">
          <a-button @click="batch.cancel">
            {{ t('core.common.cancel') }}
          </a-button>
        </div>
      </template>

      <details v-if="techRows.length" class="batch-tech">
        <summary>{{ t('bootstrap.pluginBatch.techDetails') }}</summary>
        <dl>
          <template v-for="row in techRows" :key="row.label">
            <dt>{{ row.label }}</dt>
            <dd>{{ row.value }}</dd>
          </template>
        </dl>
      </details>
    </div>
  </AppModal>
</template>

<style scoped>
.batch-dialog {
  display: flex;
  flex-direction: column;
  gap: var(--space-4);
}

.batch-summary-text h3 {
  margin: 0;
  color: var(--ant-color-text);
  font-size: 16px;
  font-weight: 600;
  line-height: 24px;
}

.batch-hint {
  margin: var(--space-1) 0 0;
  color: var(--ant-color-text-secondary);
  font-size: 13px;
  line-height: 20px;
}

.batch-list {
  display: flex;
  flex-direction: column;
  gap: var(--space-2);
  max-height: 280px;
  overflow-y: auto;
}

.batch-item {
  display: flex;
  align-items: center;
  gap: var(--space-3);
  padding: var(--space-3) var(--space-4);
  border: 1px solid var(--ant-color-border-secondary);
  border-radius: 10px;
  background: var(--ant-color-fill-quaternary);
}

.batch-badge {
  flex: none;
  min-width: 40px;
  padding: 2px 8px;
  border-radius: 999px;
  font-size: 12px;
  font-weight: 600;
  line-height: 18px;
  text-align: center;
}

.batch-badge.is-install {
  color: var(--ant-color-primary);
  background: var(--ant-color-primary-bg);
}

.batch-badge.is-uninstall {
  color: var(--ant-color-warning-text);
  background: var(--ant-color-warning-bg);
}

.batch-item-main {
  display: flex;
  flex: 1;
  min-width: 0;
  align-items: baseline;
  gap: var(--space-2);
}

.batch-item-name {
  overflow: hidden;
  color: var(--ant-color-text);
  font-weight: 500;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.batch-item-meta {
  flex: none;
  color: var(--ant-color-text-secondary);
  font-size: 12px;
}

.batch-empty {
  padding: var(--space-8) var(--space-4);
  border: 1px dashed var(--ant-color-border);
  border-radius: 10px;
  color: var(--ant-color-text-secondary);
  text-align: center;
}

.batch-note {
  margin: 0;
  color: var(--ant-color-text-secondary);
  font-size: 13px;
  line-height: 20px;
}

.batch-alert,
.batch-conflict {
  margin: 0;
}

.batch-task-box {
  padding: var(--space-4);
  border: 1px solid var(--ant-color-border-secondary);
  border-radius: 10px;
  background: var(--ant-color-fill-quaternary);
}

.batch-task-title {
  color: var(--ant-color-text);
  font-weight: 600;
  line-height: 22px;
}

.batch-policy {
  display: flex;
  flex-direction: column;
  gap: var(--space-2);
  margin-top: var(--space-3);
}

.batch-status {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: var(--space-2);
  padding: var(--space-6) var(--space-4);
  text-align: center;
}

.batch-status-icon {
  font-size: 40px;
  line-height: 1;
}

.batch-status-icon.is-primary {
  color: var(--ant-color-primary);
}

.batch-status-icon.is-success {
  color: var(--ant-color-success);
}

.batch-status-icon.is-warning {
  color: var(--ant-color-warning);
}

.batch-status-text {
  margin: 0;
  color: var(--ant-color-text);
  font-size: 15px;
  font-weight: 500;
  line-height: 24px;
}

.batch-footer {
  display: flex;
  justify-content: flex-end;
  gap: var(--space-2);
}

.batch-footer.is-center {
  justify-content: center;
}

.batch-tech {
  padding-top: var(--space-2);
  border-top: 1px solid var(--ant-color-border-secondary);
  color: var(--ant-color-text-secondary);
  font-size: 12px;
}

.batch-tech summary {
  cursor: pointer;
  user-select: none;
}

.batch-tech dl {
  display: grid;
  grid-template-columns: auto 1fr;
  gap: var(--space-1) var(--space-3);
  margin: var(--space-2) 0 0;
}

.batch-tech dt {
  flex: none;
}

.batch-tech dd {
  margin: 0;
  overflow-wrap: anywhere;
  word-break: break-all;
}
</style>
