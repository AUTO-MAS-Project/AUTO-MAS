<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import { BulbOutlined } from '@ant-design/icons-vue'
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
    const item = [issue.packageName, issue.version].filter(Boolean).join(' ')
    const reason = t(`bootstrap.failure.queryReason.${issue.reason}`)
    return [item, reason, issue.httpStatus && 'HTTP ' + issue.httpStatus].filter(Boolean).join(' · ')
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
  <a-alert
    class="plugin-failure-notice"
    :type="severe ? 'error' : 'warning'"
    show-icon
    :message="t(`bootstrap.failure.${kind}`)"
  >
    <template #description>
      <div class="notice-body">
        <p v-if="showMessage && report.message">{{ report.message }}</p>
        <div v-if="queryDetails?.length" class="query-details">
          <p v-for="detail in queryDetails" :key="detail">{{ detail }}</p>
        </div>
        <p v-if="affected">{{ affected }}</p>
        <p v-for="pair in report.diagnostics?.references" :key="pair.dependent + '-' + pair.plugin">
          {{
            t('bootstrap.failure.references', {
              dependent: label(pair.dependent),
              plugin: label(pair.plugin),
            })
          }}
        </p>
        <div class="next-step">
          <BulbOutlined />
          <span>{{ t(`bootstrap.failure.${kind}Next`) }}</span>
        </div>
        <p v-if="preflight" class="impact">{{ t('bootstrap.failure.unchanged') }}</p>
        <a-collapse v-if="sources.length" ghost size="small" class="sources-collapse">
          <a-collapse-panel key="sources" :header="`${t('bootstrap.failure.index')} · ${sources.length}`">
            <div v-for="(s, i) in sources" :key="i" class="source-row">
              <span class="source-name">{{ sourceLabel(s.source) }}</span>
              <a-tag
                :color="s.reason === 'access' || s.reason === 'limited' ? 'error' : 'default'"
                :bordered="false"
                class="source-tag"
              >
                {{ t(`bootstrap.failure.source.${s.reason}`) }}
                <template v-if="s.httpStatus"> · HTTP {{ s.httpStatus }}</template>
              </a-tag>
            </div>
          </a-collapse-panel>
        </a-collapse>
      </div>
    </template>
  </a-alert>
</template>

<style scoped>
.plugin-failure-notice {
  margin: 0 0 14px;
  text-align: start;
  overflow-wrap: anywhere;
}

.notice-body p {
  margin: 4px 0 0;
}

.next-step {
  display: flex;
  align-items: flex-start;
  gap: 8px;
  margin-top: 8px;
}

.next-step .anticon {
  margin-top: 4px;
}

.query-details {
  max-height: 25vh;
  overflow-y: auto;
}

.impact {
  color: var(--ant-color-text-secondary);
}

.sources-collapse {
  margin-top: 8px;
  border-top: 1px solid var(--ant-color-border-secondary);
}

.sources-collapse :deep(.ant-collapse-header) {
  padding-inline: 0 !important;
}

.sources-collapse :deep(.ant-collapse-content-box) {
  padding-inline: 0 !important;
  padding-block: 4px !important;
}

.source-row {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  justify-content: space-between;
  gap: 4px 12px;
  padding: 4px 0;
}

.source-name {
  font-weight: 500;
}

.source-tag {
  margin-inline-end: 0;
}
</style>
