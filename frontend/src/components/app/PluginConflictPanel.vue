<template>
  <section class="conflict-panel" :aria-label="title">
    <a-alert
      v-if="currentChanges"
      type="success"
      show-icon
      :message="t('bootstrap.pluginConflict.previewReady')"
    />
    <template v-else-if="report">
      <a-alert type="warning" show-icon :message="title" :description="description" />
      <p v-if="report.initialFailure">
        {{ t('bootstrap.pluginConflict.stage', { stage: stageName(report.initialFailure.stage) }) }}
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
    </template>

    <ul
      v-if="currentChanges"
      class="resolved-list"
      :aria-label="t('bootstrap.pluginConflict.resolvedPackages')"
    >
      <li v-if="currentChanges.sourceCommit">
        {{ t('bootstrap.pluginConflict.source') }} <code>{{ currentChanges.sourceCommit }}</code>
      </li>
      <li v-if="currentChanges.lockSha256">
        SHA-256 <code>{{ currentChanges.lockSha256 }}</code>
      </li>
      <li v-for="choice in pendingUninstalls" :key="choice.pluginName">
        <strong>{{ choice.displayName }}</strong>
        <span>
          {{ t('bootstrap.pluginConflict.uninstallPreview') }} ·
          {{ affectedCounts(choice) }}
        </span>
      </li>
      <li v-for="item in pluginChanges" :key="item.packageName">
        <code
          ><template v-if="item.installedVersion || item.choice.installedVersion"
            >{{ item.installedVersion ?? item.choice.installedVersion }} → </template
          >{{ item.packageName }}=={{ item.version }}</code
        >
        <span>{{ affectedCounts(item.choice) }}</span>
      </li>
      <li v-if="dependencyCount">
        <details>
          <summary>
            {{ t('bootstrap.pluginConflict.dependencyChanges', { count: dependencyCount }) }}
          </summary>
          <ul>
            <li v-for="item in currentChanges.removed" :key="item.packageName">
              {{ t('bootstrap.pluginConflict.uninstallPreview') }} ·
              <code>{{ item.packageName }}=={{ item.version }}</code>
            </li>
            <li v-for="item in dependencies" :key="item.packageName">
              <code
                ><template v-if="item.installedVersion">{{ item.installedVersion }} → </template
                >{{ item.packageName }}=={{ item.version }}</code
              >
            </li>
          </ul>
        </details>
      </li>
    </ul>
    <ul v-else-if="report?.conflicts.length" class="conflict-list">
      <li v-for="(row, index) in report.conflicts" :key="index" class="conflict-row">
        <strong>{{ row.displayName || row.pluginName || row.packageName || row.message }}</strong>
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

    <fieldset v-if="requestPreview && uninstallChoices.length" :disabled="busy">
      <legend>{{ t('bootstrap.pluginConflict.chooseUninstalls') }}</legend>
      <label v-for="choice in uninstallChoices" :key="choice.pluginName">
        <input
          type="checkbox"
          :checked="selected.includes(choice.pluginName)"
          @change="selectUninstall(choice.pluginName, ($event.target as HTMLInputElement).checked)"
        />
        <span>
          <strong>{{ choice.displayName }}</strong> <code>{{ choice.installedVersion }}</code>
          <small>{{ affectedCounts(choice) }}</small>
        </span>
      </label>
      <a-button
        type="primary"
        :loading="busy"
        :disabled="
          selected.length === 0 && !allowEmptyRetry && !(allowClearedSelection && selectionEdited)
        "
        @click="requestPreview([...selected])"
      >
        {{ t('bootstrap.pluginConflict.previewAgain') }}
      </a-button>
    </fieldset>
  </section>
</template>

<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { canonicalPackage } from '../../../electron/services/runtime/pluginConflictReport'
import type {
  ConflictPlugin,
  OnlinePluginPreview,
  PluginConflictReport,
} from '../../../electron/services/runtime/pluginConflictReport'

const props = withDefaults(
  defineProps<{
    report?: PluginConflictReport
    uninstallChoices?: readonly ConflictPlugin[]
    selectedUninstalls?: readonly string[]
    requestPreview?: (uninstalls: string[]) => void
    busy?: boolean
    allowEmptyRetry?: boolean
    allowClearedSelection?: boolean
    changes?: Extract<OnlinePluginPreview, { changes: unknown }>['changes']
  }>(),
  {
    report: undefined,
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
    ? t('bootstrap.pluginConflict.affectedCounts', choice.affectedData)
    : t('bootstrap.pluginConflict.affectedUnknown')
}
const localSelection = ref<string[]>([])
const selected = computed(() => props.selectedUninstalls ?? localSelection.value)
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
const pendingUninstalls = computed(() =>
  props.uninstallChoices.filter(choice =>
    currentChanges.value?.uninstalls.includes(choice.pluginName)
  )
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

const choicesByPackage = computed(
  () => new Map(props.uninstallChoices.map(p => [canonicalPackage(p.packageName), p]))
)
const pluginChanges = computed(
  () =>
    currentChanges.value?.resolved.flatMap(item => {
      const choice = choicesByPackage.value.get(canonicalPackage(item.packageName))
      return choice ? [{ ...item, choice }] : []
    }) ?? []
)
const dependencies = computed(
  () =>
    currentChanges.value?.resolved.filter(
      p => !choicesByPackage.value.has(canonicalPackage(p.packageName))
    ) ?? []
)
const dependencyCount = computed(
  () => dependencies.value.length + (currentChanges.value?.removed?.length ?? 0)
)
const title = computed(() =>
  t(`bootstrap.pluginConflict.${props.report?.outcome ?? 'previewReady'}`)
)
const description = computed(
  () =>
    props.report?.message ||
    (props.report?.startupOutcome
      ? t(`bootstrap.pluginConflict.startup.${props.report.startupOutcome}`)
      : props.report?.code)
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
summary {
  cursor: pointer;
}
.resolved-list {
  margin: 8px 0;
  padding-inline-start: 20px;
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
