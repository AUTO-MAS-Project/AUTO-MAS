<script setup lang="ts">
import { useI18n } from 'vue-i18n'
import ExecutionSessionSelect from '@/components/ExecutionSessionSelect.vue'
import { SectionCard } from '@/components/ui'
import type { PluginPanelContext } from '@/host/usePluginUiRuntime'

const props = defineProps<{ panel: PluginPanelContext }>()
const { t } = useI18n()
async function save(value: string) {
  const panel = props.panel
  const result = await panel.saveConfig(
    [{ group: 'execution_session', field: 'target', value }],
    panel.editPhase ?? 'commit'
  )
  if (!result.ok) panel.notify('error', result.message || t('core.plugins.saveFailed'))
}
</script>

<template>
  <SectionCard
    v-if="panel.values.value.execution_session && !panel.target.userId"
    variant="plain"
    :title="t('bootstrap.desktopSession.defaultExecutionSession')"
  >
    <ExecutionSessionSelect
      scope="script"
      :script-id="panel.target.scriptId"
      :value="String(panel.values.value.execution_session.target)"
      :disabled="panel.locked.value || panel.busy.value"
      @change="save"
    />
    <small>{{ t('bootstrap.desktopSession.defaultSessionHint') }}</small>
  </SectionCard>
</template>
