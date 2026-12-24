<template>
  <section class="conflict-panel" :aria-label="title">
    <PackageChanges
      v-if="currentChanges"
      :changes="currentChanges"
      :choices="uninstallChoices"
      :temporary="temporary"
      :linked="linked"
    />
    <template v-else-if="report">
      <PluginFailureNotice :report="report" :batch="batch" :names="names" />
      <p v-if="report.recovery && report.recovery !== 'not_needed'">
        {{ t(`bootstrap.pluginConflict.recovery.${report.recovery}`) }}
      </p>
      <p v-if="report.recovery === 'retained_current' || report.recovery === 'repair_required'">
        {{
          t(
            report.dataRestored === true
              ? 'bootstrap.pluginConflict.dataRestored'
              : report.dataRestored === false
                ? 'bootstrap.pluginConflict.dataUnchanged'
                : 'bootstrap.pluginConflict.dataUnknown'
          )
        }}
      </p>
      <details class="failure-detail">
        <summary>{{ t('bootstrap.pluginBatch.details') }}</summary>
        <div v-if="report.operationId">
          {{ t('bootstrap.pluginBatch.operation', { id: report.operationId }) }}
        </div>
        <code v-if="report.code">{{ report.code }}</code>
        <p v-if="report.message">{{ report.message }}</p>
        <p v-if="report.initialFailure">
          {{
            t('bootstrap.pluginConflict.stage', { stage: stageName(report.initialFailure.stage) })
          }}
          <code>{{ report.initialFailure.code }}</code>
        </p>
        <p class="failure-stage">{{ t('bootstrap.pluginConflict.stage', { stage }) }}</p>
        <p v-if="report.lastSuccessfulStage">
          {{
            t('bootstrap.pluginConflict.lastSuccessful', {
              stage: stageName(report.lastSuccessfulStage),
            })
          }}
        </p>
        <ul v-if="report.conflicts.length" class="conflict-list">
          <li v-for="(row, index) in report.conflicts" :key="index" class="conflict-row">
            <strong>{{
              row.displayName || row.pluginName || row.packageName || row.message
            }}</strong>
            <code v-if="row.packageName && (row.displayName || row.pluginName)">{{
              row.packageName
            }}</code>
            <dl>
              <template v-if="row.reason === 'missing_version'">
                <dt>{{ t('bootstrap.pluginConflict.problem') }}</dt>
                <dd>{{ t('bootstrap.pluginConflict.missingVersion') }}</dd>
              </template>
              <template v-if="row.installedVersion">
                <dt>{{ t('bootstrap.pluginConflict.installed') }}</dt>
                <dd>{{ row.installedVersion }}</dd>
              </template>
              <template v-if="row.proposedVersion">
                <dt>{{ t('bootstrap.pluginConflict.proposed') }}</dt>
                <dd>{{ row.proposedVersion }}</dd>
              </template>
              <template v-if="row.revokedVersions?.length">
                <dt>{{ t('bootstrap.pluginConflict.revokedVersions') }}</dt>
                <dd>{{ row.revokedVersions.join('、') }}</dd>
              </template>
              <template v-if="row.requirements.length">
                <dt>{{ t('bootstrap.pluginConflict.requirements') }}</dt>
                <dd>
                  <code v-for="requirement in row.requirements" :key="requirement">{{
                    requirement
                  }}</code>
                </dd>
              </template>
              <template v-if="row.dependents.length">
                <dt>{{ t('bootstrap.pluginConflict.dependents') }}</dt>
                <dd>
                  <template v-if="row.dependencyPaths?.length">
                    <span v-for="(path, pathIndex) in row.dependencyPaths" :key="pathIndex">{{
                      path.join(' → ')
                    }}</span>
                  </template>
                  <template v-else>{{ row.dependents.join('、') }}</template>
                </dd>
              </template>
              <template v-if="row.affectedData">
                <dt>{{ t('bootstrap.pluginConflict.affected') }}</dt>
                <dd>{{ t('bootstrap.pluginConflict.affectedCounts', row.affectedData) }}</dd>
              </template>
            </dl>
            <p v-if="row.message && (row.displayName || row.pluginName || row.packageName)">
              {{ row.message }}
            </p>
          </li>
        </ul>
      </details>
    </template>
    <fieldset v-if="requestPreview && uninstallChoices.length" :disabled="busy">
      <legend>
        {{
          t(
            temporary
              ? 'bootstrap.pluginBatch.temporary'
              : 'bootstrap.pluginConflict.chooseUninstalls'
          )
        }}
      </legend>
      <p v-if="temporary">{{ t('bootstrap.pluginBatch.temporaryHint') }}</p>
      <p v-if="linked.size">{{ t('bootstrap.pluginBatch.mayRemove') }}</p>
      <label v-for="choice in uninstallChoices" :key="choice.pluginName">
        <input
          type="checkbox"
          :disabled="protectedChoice(choice)"
          :indeterminate="linked.has(choice.pluginName) && !selected.includes(choice.pluginName)"
          :checked="selected.includes(choice.pluginName)"
          @change="selectUninstall(choice.pluginName, ($event.target as HTMLInputElement).checked)"
        />
        <span>
          <strong>{{ choice.displayName }}</strong> <code>{{ choice.installedVersion }}</code>
          <small>{{ affectedCounts(choice) }}</small>
          <small v-if="protectedChoice(choice)">{{ t('bootstrap.pluginBatch.protected') }}</small>
          <small v-if="linked.has(choice.pluginName)"
            >{{ linked.get(choice.pluginName)?.join(', ') }} → {{ choice.displayName }}</small
          >
        </span>
      </label>
      <template v-if="temporary">
        <template v-for="choice in uninstallChoices" :key="'linked-' + choice.pluginName">
          <label v-if="linked.has(choice.pluginName) && !protectedChoice(choice)">
            <input v-model="allowed" type="checkbox" :value="choice.pluginName" />
            {{ t('bootstrap.pluginBatch.allowLinked') }} · {{ choice.displayName }}
          </label>
        </template>
      </template>
      <a-button
        type="primary"
        :loading="busy"
        :disabled="
          selected.length === 0 && !allowEmptyRetry && !(allowClearedSelection && selectionEdited)
        "
        @click="previewSelected"
      >
        {{ t('bootstrap.pluginConflict.previewAgain') }}
      </a-button>
    </fieldset>
  </section>
</template>

<script setup lang="ts">
import { linkedRemovals } from '../../../electron/services/runtime/pluginCascade'
import { computed, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import PluginFailureNotice from './PluginFailureNotice.vue'
import PackageChanges from './PackageChanges.vue'
import type {
  ConflictPlugin,
  OnlinePluginPreview,
  PluginConflictReport,
} from '../../../electron/services/runtime/pluginConflictReport'

const props = withDefaults(
  defineProps<{
    batch?: boolean
    names?: ReadonlyMap<string, string>
    report?: PluginConflictReport
    uninstallChoices?: readonly ConflictPlugin[]
    selectedUninstalls?: readonly string[]
    temporary?: boolean
    requestPreview?: (uninstalls: string[], allowedCascade?: string[]) => void
    busy?: boolean
    allowEmptyRetry?: boolean
    allowClearedSelection?: boolean
    changes?: Extract<OnlinePluginPreview, { changes: unknown }>['changes']
  }>(),
  {
    report: undefined,
    names: undefined,
    uninstallChoices: () => [],
    selectedUninstalls: undefined,
    requestPreview: undefined,
    busy: false,
    changes: undefined,
  }
)

export type UninstallSelection = 'empty' | 'pending' | 'matched'
const emit = defineEmits<{
  'selection-change': [selection: UninstallSelection]
  'update:selectedUninstalls': [names: string[]]
}>()
const { t, te } = useI18n()
function affectedCounts(choice: ConflictPlugin) {
  return choice.affectedData
    ? [
        t('bootstrap.pluginConflict.affectedCounts', choice.affectedData),
        ...(choice.affectedData.tools
          ? [t('bootstrap.pluginBatch.tools', { count: choice.affectedData.tools })]
          : []),
      ].join(' · ')
    : t('bootstrap.pluginConflict.affectedUnknown')
}
const localSelection = ref<string[]>([])
const selected = computed(() => props.selectedUninstalls ?? localSelection.value)
const linked = computed(() =>
  linkedRemovals(props.uninstallChoices, props.changes?.explicitUninstalls ?? selected.value)
)
const allowed = ref<string[]>([])
function protectedChoice(choice: ConflictPlugin) {
  const counts = choice.affectedData
  return (
    !!choice.protected ||
    !!(
      props.temporary &&
      (!counts || counts.games || counts.scripts || counts.plans || counts.tools)
    )
  )
}
function previewSelected() {
  const linkedChoices = allowed.value.filter(name => linked.value.has(name))
  if (linkedChoices.length) props.requestPreview?.([...selected.value], linkedChoices)
  else props.requestPreview?.([...selected.value])
}
const selectionEdited = ref(false)
const currentChanges = computed(() => {
  const changes = props.changes
  return changes?.uninstalls.length === selected.value.length &&
    selected.value.every(name => changes.uninstalls.includes(name))
    ? changes
    : undefined
})
watch(
  () => (currentChanges.value ? 'matched' : selected.value.length ? 'pending' : 'empty'),
  selection => emit('selection-change', selection),
  { immediate: true }
)
function selectUninstall(pluginName: string, checked: boolean) {
  selectionEdited.value = true
  const names = checked
    ? [...selected.value, pluginName]
    : selected.value.filter(name => name !== pluginName)
  if (props.selectedUninstalls !== undefined) emit('update:selectedUninstalls', names)
  else localSelection.value = names
}
watch(
  [() => props.report?.operationId, () => props.report?.confirmedUninstalls],
  () => {
    allowed.value = []
    localSelection.value = props.uninstallChoices
      .filter(choice => props.report?.confirmedUninstalls?.includes(choice.pluginName))
      .map(choice => choice.pluginName)
    selectionEdited.value = false
  },
  { immediate: true }
)
watch(
  () => props.uninstallChoices,
  choices => {
    const available = new Set(choices.map(choice => choice.pluginName))
    localSelection.value = localSelection.value.filter(name => available.has(name))
  }
)
watch(
  () => props.changes,
  changes => {
    if (!changes) return
    localSelection.value = [...changes.uninstalls]
    selectionEdited.value = changes.uninstalls.length > 0
  },
  { immediate: true }
)

const title = computed(() =>
  t(`bootstrap.pluginConflict.${props.report?.outcome ?? 'previewReady'}`)
)
function stageName(value: string) {
  const key = `bootstrap.pluginConflict.stages.${value.replace(/[^a-z0-9_]/gi, '_')}`
  return te(key) ? t(key) : value
}
const stage = computed(() => (props.report ? stageName(props.report.stage) : ''))
</script>

<style scoped>
.conflict-panel {
  text-align: start;
  overflow-wrap: anywhere;
}
.failure-detail {
  margin: 8px 0 14px;
  color: var(--ant-color-text-secondary);
  font-size: 13px;
}
.failure-detail summary {
  cursor: pointer;
  margin-bottom: 6px;
}
.failure-detail p {
  margin: 4px 0;
}
.failure-stage {
  color: var(--ant-color-text-secondary);
  margin: 8px 0 12px;
}
.conflict-list {
  display: grid;
  gap: 8px;
  margin: 0;
  padding: 0;
  list-style: none;
}
.conflict-row,
fieldset {
  border: 1px solid var(--ant-color-border-secondary);
  border-radius: 8px;
  padding: 10px 12px;
}
.conflict-row > code {
  margin-inline-start: 8px;
  color: var(--ant-color-text-secondary);
}
.conflict-row p {
  margin: 6px 0 0;
}
dl {
  display: grid;
  grid-template-columns: minmax(0, 1fr) minmax(0, 3fr);
  gap: 4px 10px;
  margin: 6px 0 0;
}
dl:empty {
  display: none;
}
dt,
small {
  color: var(--ant-color-text-secondary);
}
dd {
  margin: 0;
}
dd code,
dd span,
small {
  display: block;
}
fieldset {
  min-width: 0;
  margin: 12px 0 0;
}
legend {
  width: auto;
  margin: 0;
  padding: 0 4px;
  font-size: inherit;
}
label {
  display: flex;
  align-items: start;
  gap: 8px;
  margin-bottom: 8px;
  cursor: pointer;
}
input {
  accent-color: var(--ant-color-primary);
  margin-top: 4px;
}
</style>
