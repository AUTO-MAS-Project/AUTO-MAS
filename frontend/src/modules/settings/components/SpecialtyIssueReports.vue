<script setup lang="ts">
import { computed, onScopeDispose } from 'vue'
import { useQueryClient } from '@tanstack/vue-query'
import { useI18n } from 'vue-i18n'
import { FileZipOutlined } from '@ant-design/icons-vue'
import { Service } from '@/api'
import SectionCard from '@/shared/ui/SectionCard.vue'
import { useSpecialtyIssueReport } from '@/core/services/useSpecialtyIssueReport'
import { usePluginRegistry } from '@/core/plugins/usePluginScriptTypes'
import { useConfigQuery } from '@/core/config/configUiSync'
import { onConnected } from '@/core/websocket/connection'
import { subscribe, unsubscribe } from '@/core/websocket/subscriptions'
import { WS_ID_PLUGIN, WS_PLUGIN_CAPABILITIES_UPDATED } from '@/core/websocket/types'
import { requestApi } from '@/core/api/apiResult'
import { indexPluginScriptTypes } from '@/core/plugins/pluginScriptTypes'
import { queryRequest } from '@/core/api/queryRequest'

const { t } = useI18n()
const { reportOptions, exportingScriptId, exportSpecialtyIssueReport, reportLabel } =
  useSpecialtyIssueReport(window.electronAPI.getLogger('专项问题包'))
const hasRules = computed(() => Object.keys(reportOptions.data.value ?? {}).length > 0)
const registry = usePluginRegistry(hasRules)
// 高级设置可以独立于托管页打开，插件变更或重连后也要刷新桌面端的静态规则。
const client = useQueryClient()
const refreshRules = () => {
  void client.invalidateQueries({ queryKey: ['plugins', 'registry'] }, { cancelRefetch: false })
}
const subscription = subscribe(
  { id: WS_ID_PLUGIN, type: WS_PLUGIN_CAPABILITIES_UPDATED },
  refreshRules
)
const stopConnected = onConnected(refreshRules)
onScopeDispose(() => {
  unsubscribe(subscription)
  stopConnected()
})

const scripts = useConfigQuery({
  queryKey: ['config', 'specialty-report-targets'],
  enabled: hasRules,
  queryFn: async ({ signal }) => {
    const { uiSources, index, data } = await requestApi(
      () => queryRequest(signal, () => Service.getScriptApiScriptsGetPost({})),
      t('core.apiErrors.scriptListFailed')
    )
    // 缓存只保留定位问题包所需的托管标识、类型和显示名。
    const targets = index.map(({ uid, type }) => {
      const config = data[uid]
      const info = config && 'info' in config ? config.info : undefined
      const name =
        info?.name?.trim() || (config && 'Info' in config ? config.Info?.Name?.trim() : '')
      const project =
        info && 'project_label' in info && typeof info.project_label === 'string'
          ? info.project_label.trim()
          : ''
      const label = project && name && project !== name ? `${project} · ${name}` : project || name
      return { uid, type, name: label || uid }
    })
    return { uiSources, targets }
  },
})

const entries = computed(() => {
  const plugins = indexPluginScriptTypes(registry.data.value?.data)
  const seen = new Set<string>()
  return (scripts.data.value?.targets ?? []).flatMap(({ uid, type, name }) => {
    const rule = reportOptions.data.value?.[type]
    if (!rule) return []
    // 专项级入口会收集整个专项。项目归属由主进程按真实安装识别，不能按显示名合并。
    if (rule.scope === 'specialty') {
      if (seen.has(type)) return []
      seen.add(type)
    }
    const target = { scriptConfigType: type, projectLabel: `${rule.displayName} · ${name}` }
    const label = reportLabel(target)
    const icon = plugins.byScriptConfigType.get(type)?.iconSrc
    return label ? [{ uid, target, label, icon }] : []
  })
})
const failed = computed(
  () => reportOptions.isError.value || (hasRules.value && scripts.isError.value)
)
function retry() {
  if (reportOptions.isError.value) void reportOptions.refetch()
  else void scripts.refetch()
}
</script>

<template>
  <SectionCard
    v-if="failed || entries.length"
    :title="t('core.setting.advanced.specialtyReports')"
    :subtitle="t('core.setting.advanced.specialtyReportsDesc')"
    :icon="FileZipOutlined"
  >
    <a-alert v-if="failed" type="error" show-icon :message="t('core.apiErrors.requestFailed')">
      <template #action>
        <a-button
          size="small"
          :loading="reportOptions.isFetching.value || scripts.isFetching.value"
          @click="retry"
        >
          {{ t('core.common.retry') }}
        </a-button>
      </template>
    </a-alert>
    <div v-else class="report-actions">
      <a-button
        v-for="entry in entries"
        :key="entry.uid"
        :loading="exportingScriptId === entry.uid"
        :disabled="!!exportingScriptId"
        @click="exportSpecialtyIssueReport(entry.uid, entry.target)"
      >
        <img v-if="entry.icon" :src="entry.icon" width="18" height="18" alt="" />
        <FileZipOutlined v-else />
        {{ t('core.comp.exportSpecialtyIssueReport', { label: entry.label }) }}
      </a-button>
    </div>
  </SectionCard>
</template>

<style scoped>
.report-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 10px;
}

.report-actions .ant-btn {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  max-width: 100%;
  height: auto;
  min-height: 32px;
  white-space: normal;
  overflow-wrap: anywhere;
}
</style>
