<script setup lang="ts">
import { computed, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import {
  ArrowRightOutlined,
  ClockCircleOutlined,
  InfoCircleOutlined,
  RightOutlined,
} from '@ant-design/icons-vue'
import type { ConflictPlugin } from '../../../../electron/services/runtime/pluginConflictReport'
import {
  packageIndexSources,
  isPackageIndexSource,
} from '../../../../electron/services/runtime/packageSourcePreference'
import { pluginBatchRows, type BatchRow } from '../pluginBatchModel'
import { usePluginCenter } from '../usePluginCenter'
import type { PluginBatchController } from '../usePluginBatch'
import PluginAvatar from './PluginAvatar.vue'

const { batch } = defineProps<{ batch: PluginBatchController }>()
const policy = defineModel<'wait' | 'stop'>('policy', { required: true })
const { t } = useI18n()
const { data } = usePluginCenter()
const state = batch.state
const confirming = computed(() => state.value.phase === 'confirm')
const sourceLabel = (source?: string) =>
  !source || source === 'auto'
    ? t('bootstrap.pluginBatch.sourceNames.auto')
    : isPackageIndexSource(source)
      ? t(`bootstrap.pluginBatch.sourceNames.${source}`)
      : source
const sourceOptions = computed(() =>
  ['auto', ...packageIndexSources].map(value => ({ value, label: sourceLabel(value) }))
)
function selectSource(value: unknown) {
  batch.setPreferredPackageSource(isPackageIndexSource(value) ? value : undefined)
}
const rows = computed(() =>
  pluginBatchRows(
    [...data.market.value, ...data.installed.value],
    batch.draft.value,
    confirming.value ? state.value.plan : undefined,
    state.value.phase === 'failed' ? state.value.report : undefined
  )
)
const expanded = ref(false)
const extraCount = computed(() => rows.value.optional.length - rows.value.related.length)
const visibleOptions = computed(() => {
  const { optional, related } = rows.value
  if (!related.length) return optional
  return expanded.value ? [...related, ...optional.filter(row => !related.includes(row))] : related
})
const dependencyCount = computed(() => rows.value.dependencies.length + rows.value.removed.length)
const showTasks = computed(
  () => confirming.value && (state.value.taskCount !== 0 || state.value.hasBackgroundWork)
)

function affected(counts: ConflictPlugin['affectedData'] | undefined) {
  if (!counts) return t('bootstrap.pluginConflict.affectedUnknown')
  return (
    (['scripts', 'plans', 'games', 'tools'] as const)
      .flatMap(key =>
        counts[key] ? [t(`bootstrap.pluginBatch.${key}`, { count: counts[key] })] : []
      )
      .join(' · ') || t('bootstrap.pluginBatch.noImpact')
  )
}

function summary(row: BatchRow) {
  if (row.protected) return t('bootstrap.pluginBatch.restricted')
  const issue = row.issue
  if (issue?.reason === 'missing_version') return t('bootstrap.pluginConflict.missingVersion')
  if (issue?.requirements.length) return issue.requirements.join(' · ')
  if (issue?.message) return issue.message
  if (issue?.dependents.length)
    return t('bootstrap.pluginConflict.dependents') + ' · ' + issue.dependents.join(', ')
  return confirming.value ? affected(row.affectedData) : row.packageName
}

const names = computed(
  () =>
    new Map([...data.market.value, ...data.installed.value].map(view => [view.pluginId, view.name]))
)
const nameOf = (name: string) => names.value.get(name) || name
const linked = batch.linked
const eligible = computed(() =>
  [...linked.value.keys()].filter(
    name =>
      !batch.graph.value.some(p => p.pluginName === name && p.protected) &&
      !batch.draft.value.installs.some(item => item.pluginName === name)
  )
)
function allow(name: string, checked: boolean) {
  const draft = batch.draft.value
  const allowed = new Set(draft.allowedCascade)
  if (checked) allowed.add(name)
  else allowed.delete(name)
  batch.draft.value = {
    ...draft,
    allowedCascade: [...allowed].filter(n => eligible.value.includes(n)),
  }
}
function toggleRemoval(name: string, checked: boolean) {
  if (!checked) return batch.remove(name)
  const draft = batch.draft.value
  batch.updateDraft({ ...draft, uninstalls: [...draft.uninstalls, name] })
}
</script>
<template>
  <div v-if="batch.count.value" class="notice">
    <label for="plugin-batch-package-source">{{
      t('bootstrap.pluginBatch.preferredSource')
    }}</label>
    <a-select
      v-if="!confirming"
      id="plugin-batch-package-source"
      :value="batch.draft.value.preferredPackageSource ?? 'auto'"
      :options="sourceOptions"
      style="min-width: 170px; margin-inline-start: 12px"
      @change="selectSource"
    />
    <b v-else>{{ ' · ' + sourceLabel(state.selection?.preferredPackageSource) }}</b>
    <p class="hint">{{ t('bootstrap.pluginBatch.preferredSourceHint') }}</p>
    <p v-if="confirming && state.solverSource" class="hint">
      {{
        t('bootstrap.pluginBatch.actualSolverSource', { source: sourceLabel(state.solverSource) })
      }}
    </p>
  </div>
  <div v-if="rows.items.length" class="line">
    <b
      >{{ t('bootstrap.pluginBatch.changes') }}<span class="num">{{ rows.items.length }}</span></b
    >
    <span v-if="!state.report" class="hint">{{
      t(confirming ? 'bootstrap.pluginBatch.finalHint' : 'bootstrap.pluginBatch.draftHint')
    }}</span>
  </div>
  <ul v-if="rows.items.length" class="list">
    <li v-for="row in rows.items" :key="row.pluginName" class="item">
      <PluginAvatar :icon="row.icon" :size="36" />
      <div class="desc">
        <b>{{ row.name }}</b
        ><span>{{ summary(row) }}</span>
      </div>
      <div class="version">
        <span v-if="row.previous" :class="{ muted: row.next }">{{ row.previous }}</span
        ><ArrowRightOutlined v-if="row.previous && row.next" /><span v-if="row.next">{{
          row.next
        }}</span>
      </div>
      <span class="badge" :class="row.action">{{ t(`bootstrap.pluginBatch.${row.action}`) }}</span>
      <a-button
        v-if="!confirming"
        type="text"
        size="small"
        class="withdraw"
        :aria-label="t('bootstrap.pluginBatch.remove') + ' ' + row.name"
        @click="batch.remove(row.pluginName)"
        >{{ t('bootstrap.pluginBatch.remove') }}</a-button
      >
    </li>
  </ul>
  <p v-else-if="!rows.optional.length" class="hint">{{ t('bootstrap.pluginBatch.empty') }}</p>
  <div v-if="linked.size" class="notice related">
    <p v-if="!confirming">{{ t('bootstrap.pluginBatch.mayRemove') }}</p>
    <div v-for="[name, roots] in linked" :key="name">
      <a-checkbox
        v-if="!confirming"
        :disabled="!eligible.includes(name)"
        :checked="batch.draft.value.allowedCascade?.includes(name) ?? false"
        @change="allow(name, $event.target.checked)"
      >
        {{ t('bootstrap.pluginBatch.allowLinked') }} · {{ roots.map(nameOf).join(', ') }} →
        {{ nameOf(name) }}
        <span v-if="batch.graph.value.some(p => p.pluginName === name && p.protected)">
          · {{ t('bootstrap.pluginBatch.restricted') }}</span
        >
      </a-checkbox>
      <span v-else
        >{{
          t(
            rows.uninstalls.includes(name)
              ? 'bootstrap.pluginBatch.linked'
              : 'bootstrap.pluginBatch.retained'
          )
        }}
        · {{ roots.map(nameOf).join(', ') }} → {{ nameOf(name) }}</span
      >
    </div>
  </div>
  <template v-if="confirming">
    <p v-for="(issue, index) in state.plan?.lifecycle?.blockers" :key="index" class="notice">
      {{ issue.plugin }} · {{ issue.reason }}
    </p>
  </template>
  <template v-if="confirming">
    <template v-for="step in state.plan?.lifecycle?.items" :key="step.name">
      <p v-if="step.action === 'unload' && !step.mounted">
        {{ t('bootstrap.pluginBatch.noInstance') }} · {{ nameOf(step.name) }}
      </p>
      <p v-if="step.action === 'cascade'">
        {{ t('bootstrap.pluginBatch.paused') }} · {{ nameOf(step.name) }}
      </p>
      <div v-if="step.cleanup.length" class="notice related">
        <b>{{ t('bootstrap.pluginBatch.cleanup') }} · {{ nameOf(step.name) }}</b>
        <div v-for="item in step.cleanup" :key="item.type + item.uid">
          {{ item.type }} · {{ item.uid }}
        </div>
      </div>
    </template>
  </template>
  <template v-if="rows.optional.length">
    <div class="line second">
      <b>{{ t('bootstrap.pluginBatch.optional') }}</b
      ><span class="hint">{{ t('bootstrap.pluginBatch.optionalHint') }}</span>
    </div>
    <ul class="list">
      <li v-for="row in visibleOptions" :key="row.pluginName" class="item">
        <a-checkbox
          :aria-label="t('bootstrap.pluginBatch.uninstall') + ' ' + row.name"
          :indeterminate="linked.has(row.pluginName) && !rows.uninstalls.includes(row.pluginName)"
          :disabled="
            row.protected ||
            !row.affectedData ||
            !!row.affectedData?.scripts ||
            !!row.affectedData?.plans
          "
          :checked="rows.uninstalls.includes(row.pluginName)"
          @change="toggleRemoval(row.pluginName, $event.target.checked)"
        />
        <PluginAvatar :icon="row.icon" :size="36" />
        <div class="desc">
          <b
            >{{ row.name }} <span v-if="row.previous">{{ row.previous }}</span></b
          ><span>{{ summary(row) }}</span>
        </div>
        <span class="hint impact">{{ affected(row.affectedData) }}</span>
      </li>
    </ul>
    <a-button
      v-if="extraCount && rows.related.length"
      type="link"
      :aria-expanded="expanded"
      @click="expanded = !expanded"
    >
      {{
        t(expanded ? 'bootstrap.failure.collapse' : 'bootstrap.failure.more', { count: extraCount })
      }}
    </a-button>
  </template>
  <div v-if="rows.uninstalls.length || rows.optional.length" class="notice">
    <InfoCircleOutlined />{{ t('bootstrap.pluginBatch.preserveData') }}
  </div>
  <div v-if="showTasks" class="tasks">
    <div>
      <ClockCircleOutlined />{{
        t('bootstrap.pluginBatch.taskCount', { count: state.taskCount ?? '?' })
      }}
    </div>
    <a-radio-group v-model:value="policy">
      <a-radio value="wait">{{ t('bootstrap.pluginBatch.wait') }}</a-radio>
      <a-radio value="stop">{{ t('bootstrap.pluginBatch.stop') }}</a-radio>
    </a-radio-group>
    <span v-if="state.hasBackgroundWork" class="hint background">{{
      t('bootstrap.pluginBatch.background')
    }}</span>
  </div>
  <details v-if="dependencyCount" class="dependencies">
    <summary>
      <RightOutlined />{{
        t('bootstrap.pluginConflict.dependencyChanges', { count: dependencyCount })
      }}
    </summary>
    <div v-for="dep in rows.removed" :key="dep.packageName" class="dep">
      {{ dep.packageName
      }}<span>{{ dep.version }} · {{ t('bootstrap.pluginBatch.uninstall') }}</span>
    </div>
    <div v-for="dep in rows.dependencies" :key="dep.packageName" class="dep">
      {{ dep.packageName
      }}<span>{{ dep.installedVersion ? dep.installedVersion + ' → ' : '' }}{{ dep.version }}</span>
    </div>
  </details>
</template>
<style scoped>
.line,
.item,
.version,
.notice,
.tasks,
.tasks > div,
.dep {
  display: flex;
  align-items: center;
}
.line,
.tasks,
.dep {
  justify-content: space-between;
  gap: 8px;
  flex-wrap: wrap;
}
.line {
  margin: 0 0 10px;
}
.num {
  margin-left: 8px;
  background: var(--ant-color-fill-tertiary);
  padding: 1px 7px;
  border-radius: var(--ant-border-radius-sm);
  font-size: 12px;
}
.second {
  margin-top: 18px;
}
.list {
  border: 1px solid var(--ant-color-border-secondary);
  border-radius: var(--ant-border-radius-lg);
  padding: 0;
  margin: 0;
  list-style: none;
}
.item {
  padding: 12px 16px;
  gap: 14px;
  flex-wrap: wrap;
}
.item + .item {
  border-top: 1px solid var(--ant-color-border-secondary);
}
.desc {
  flex: 1 1 135px;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 2px;
}
.hint,
.muted,
.desc span,
.notice,
.version .anticon {
  color: var(--ant-color-text-secondary);
}
.hint,
.desc span {
  font-size: 12px;
  font-weight: 400;
}
.impact {
  max-width: 45%;
}
.version {
  font-size: 13px;
  font-variant-numeric: tabular-nums;
  gap: 9px;
  flex-wrap: wrap;
  justify-content: flex-end;
  max-width: 45%;
}
.version .anticon {
  font-size: 12px;
}
.badge {
  font-size: 12px;
  border-radius: var(--ant-border-radius-sm);
  padding: 2px 9px;
}
.update {
  background: var(--ant-color-primary-bg);
}
.install {
  background: var(--ant-color-success-bg);
}
.uninstall {
  background: var(--ant-color-error-bg);
}
.withdraw {
  color: var(--ant-color-text-secondary);
  font-size: 13px;
}
.notice,
.tasks > div {
  gap: 8px;
}
.notice {
  margin: 10px 0 0;
  font-size: 13px;
}
.notice .anticon,
.tasks .anticon {
  color: var(--ant-color-primary);
}
.tasks {
  padding: 13px 14px;
  background: var(--ant-color-fill-quaternary);
  border-radius: var(--ant-border-radius);
  margin-top: 18px;
}
.tasks :deep(.ant-radio-wrapper:last-child) {
  margin: 0;
}
.notice.related {
  display: grid;
  gap: 6px;
  overflow-wrap: anywhere;
}
.related p {
  margin: 0;
}
.background {
  width: 100%;
}
.dep {
  font-size: 12px;
  padding: 4px 18px;
}
</style>
