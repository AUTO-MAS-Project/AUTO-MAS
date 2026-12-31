<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import { ExclamationCircleFilled, CloseCircleFilled, BulbOutlined } from '@ant-design/icons-vue'
import type { PluginConflictReport } from '../../../electron/services/runtime/pluginConflictReport'
import { failureKind, isPreviewFailure } from './pluginFailure'

const props = defineProps<{
  report: PluginConflictReport
  batch?: boolean
  names?: ReadonlyMap<string, string>
}>()
const { t, te } = useI18n()
const kind = computed(() => failureKind(props.report))
const severe = computed(() =>
  ['repair', 'lifecycle', 'startup', 'swap', 'backup', 'backupTimeout', 'verify'].includes(
    kind.value
  )
)
const sources = computed(() => props.report.diagnostics?.sources ?? [])
const label = (name: string) => {
  const key = 'bootstrap.environment.plugins.' + name
  return (
    props.names?.get(name) ||
    props.report.choices?.find(c => c.pluginName === name)?.displayName ||
    (te(key) ? t(key) : name)
  )
}
const preflight = computed(() => props.batch && isPreviewFailure(props.report))
const showMessage = computed(
  () =>
    props.report.code === 'INSUFFICIENT_DISK_SPACE' ||
    ['used', 'changed', 'missing', 'lifecycle', 'other', 'protected', 'legacyHandoff'].includes(
      kind.value
    ) ||
    (kind.value === 'linked' && !props.report.diagnostics?.references.length)
)
const queryDetails = computed(() => {
  if (kind.value !== 'catalog' && kind.value !== 'yanks') return []
  return props.report.queryIssues?.map(issue => {
    const label = [issue.packageName, issue.version].filter(Boolean).join(' ')
    const reason = t(`bootstrap.failure.queryReason.${issue.reason}`)
    return [label, reason, issue.httpStatus && 'HTTP ' + issue.httpStatus]
      .filter(Boolean)
      .join(' · ')
  })
})
const affected = computed(() =>
  [
    ...new Set(
      props.report.conflicts
        .map(c => c.displayName || c.pluginName || c.packageName)
        .filter(Boolean)
    ),
  ].join(' · ')
)
const sourceLabel = (key: string) => {
  const name = `bootstrap.failure.sources.${key}`
  return te(name) ? t(name) : t('bootstrap.failure.sources.other')
}
</script>
<template>
  <section class="notice" :class="{ severe }" role="alert">
    <div class="lead">
      <CloseCircleFilled v-if="severe" /><ExclamationCircleFilled v-else />
      <strong>{{ t(`bootstrap.failure.${kind}`) }}</strong>
    </div>
    <p v-if="showMessage && report.message">{{ report.message }}</p>
    <div v-if="queryDetails?.length" class="query-details">
      <p v-for="detail in queryDetails" :key="detail">{{ detail }}</p>
    </div>
    <p v-if="affected">{{ affected }}</p>
    <p
      v-for="pair in report.diagnostics?.references"
      :key="pair.dependent + '-' + pair.plugin"
      class="reference"
    >
      {{
        t('bootstrap.failure.references', {
          dependent: label(pair.dependent),
          plugin: label(pair.plugin),
        })
      }}
    </p>
    <div class="next">
      <BulbOutlined /><span>{{ t(`bootstrap.failure.${kind}Next`) }}</span>
    </div>
    <p v-if="preflight" class="impact">{{ t('bootstrap.failure.unchanged') }}</p>
    <details v-if="sources.length" class="sources">
      <summary>{{ t('bootstrap.failure.index') }} · {{ sources.length }}</summary>
      <div v-for="(s, i) in sources" :key="i" class="source">
        <b>{{ sourceLabel(s.source) }}</b>
        <span :class="{ denied: s.reason === 'access' || s.reason === 'limited' }"
          >{{ t(`bootstrap.failure.source.${s.reason}`)
          }}<template v-if="s.httpStatus"> · HTTP {{ s.httpStatus }}</template></span
        >
      </div>
    </details>
  </section>
</template>
<style scoped>
.notice {
  --tone: var(--ant-color-warning);
  --outline: var(--ant-color-warning-border);
  --wash: var(--ant-color-warning-bg);
  color: var(--ant-color-text);
  background: var(--wash);
  border: 1px solid var(--outline);
  border-inline-start: 4px solid var(--tone);
  border-radius: 10px;
  padding: 14px 16px;
  line-height: 1.6;
  font-size: 14px;
  margin: 0 0 14px;
  text-align: start;
  overflow-wrap: anywhere;
}
.severe {
  --tone: var(--ant-color-error);
  --outline: var(--ant-color-error-border);
  --wash: var(--ant-color-error-bg);
}
.lead,
.next {
  display: flex;
  gap: 9px;
  align-items: flex-start;
}
.lead {
  font-size: 15px;
}
.lead .anticon {
  color: var(--tone);
  margin-top: 4px;
  font-size: 16px;
}
.next {
  margin-top: 9px;
}
.next .anticon {
  margin-top: 4px;
}
.query-details {
  max-height: 25vh;
  overflow-y: auto;
}
p {
  margin: 6px 0 0;
}
.impact {
  font-size: 13px;
  color: var(--ant-color-text-secondary);
}
.sources {
  border-top: 1px solid var(--outline);
  padding-top: 8px;
  margin-top: 10px;
  font-size: 13px;
}
summary {
  cursor: pointer;
}
.source {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  justify-content: space-between;
  gap: 3px 12px;
  padding: 5px 0;
}
.source b {
  font-weight: 500;
}
.source span {
  background: var(--ant-color-fill-tertiary);
  border: 1px solid transparent;
  border-radius: 6px;
  padding: 1px 7px;
}
.source .denied {
  background: var(--ant-color-error-bg);
  border-color: var(--ant-color-error-border);
}
</style>
