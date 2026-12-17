<script setup lang="ts">
import { computed, onUnmounted, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { onBeforeRouteLeave } from 'vue-router'
import { AppPage, PageHeader, PageSurface, StateView } from '@/components/ui'
import { onConnected } from '@/services/websocket/connection'
import { subscribe, unsubscribe } from '@/services/websocket/subscriptions'
import { WS_ID_PLUGIN, WS_PLUGIN_CAPABILITIES_UPDATED } from '@/services/websocket/types'
import { compatibleWheel } from '@/utils/pluginScriptTypes'
import { useToolList } from '@/composables/useToolConfig'
import ToolPanel from './ToolPanel.vue'

const { t } = useI18n()
const list = useToolList()
const activeTab = ref('')
const panel = ref<InstanceType<typeof ToolPanel>>()
const tools = computed(() =>
  (list.data.value?.data ?? []).flatMap(item => {
    const mount = compatibleWheel(item.legacyPanel)
    return item.configUid || mount ? [{ ...item, configUid: item.configUid ?? '', mount }] : []
  })
)
const active = computed(() => tools.value.find(tool => tool.pluginId === activeTab.value))
watch(
  tools,
  entries => {
    if (!active.value) activeTab.value = entries[0]?.pluginId ?? ''
  },
  { immediate: true }
)

async function refresh() {
  const current = active.value
  const result = await list.refetch({ cancelRefetch: false })
  return (
    result.isSuccess &&
    !!current &&
    active.value?.pluginId === current.pluginId &&
    active.value?.configUid === current.configUid
  )
}
const refreshTools = () => {
  void refresh()
}
const subscription = subscribe(
  { id: WS_ID_PLUGIN, type: WS_PLUGIN_CAPABILITIES_UPDATED },
  refreshTools
)
const offConnected = onConnected(refreshTools)
onUnmounted(() => {
  unsubscribe(subscription)
  offConnected()
})
async function selectTab(key: string | number) {
  if (panel.value && !(await panel.value.canLeave())) return
  if (tools.value.some(tool => tool.pluginId === key)) activeTab.value = String(key)
}
onBeforeRouteLeave(() => panel.value?.canLeave() ?? true)
</script>

<template>
  <AppPage layout="scroll" class="tools-page">
    <PageHeader :title="t('core.tools.title')" />
    <PageSurface class="tools-surface" padding="none" :scrollable="false">
      <StateView
        :loading="list.isPending.value"
        :empty="!tools.length"
        :min-height="320"
        empty-size="lg"
        :empty-description="t('core.tools.empty')"
        :error="list.isError.value ? t('core.plugins.loadFailed') : undefined"
        @retry="refresh"
      >
        <a-tabs :active-key="activeTab" type="card" class="tools-tabs" @change="selectTab">
          <a-tab-pane v-for="tool in tools" :key="tool.pluginId">
            <template #tab>
              <a-space>
                {{ tool.title }}
                <a-tag v-if="tool.tag?.text.trim()" :color="tool.tag.color">{{
                  tool.tag.text
                }}</a-tag>
              </a-space>
            </template>
            <div v-if="activeTab === tool.pluginId" class="tools-panel">
              <ToolPanel
                :key="tool.configUid || tool.pluginId"
                :ref="instance => (panel = instance as InstanceType<typeof ToolPanel> | undefined)"
                :plugin-id="tool.pluginId"
                :config-uid="tool.configUid"
                :legacy="tool.mount"
                :refresh="refresh"
              />
            </div>
          </a-tab-pane>
        </a-tabs>
      </StateView>
    </PageSurface>
  </AppPage>
</template>

<style scoped>
.tools-surface {
  display: flex;
  flex-direction: column;
}

.tools-tabs {
  margin: 0;
  padding: 12px;
}

.tools-tabs :deep(.ant-tabs-nav) {
  margin: 0;
  padding: 0;
}

.tools-tabs :deep(.ant-tabs-content-holder) {
  overflow: visible;
}

.tools-tabs :deep(.ant-tabs-nav .ant-tabs-tab) {
  margin-right: 8px;
  background: transparent;
  border: 1px solid var(--ant-color-border);
  border-radius: 8px 8px 0 0;
}

.tools-tabs :deep(.ant-tabs-nav .ant-tabs-tab-active) {
  background: var(--ant-color-bg-container);
  border-bottom-color: var(--ant-color-bg-container);
}

.tools-panel {
  width: 100%;
  padding: 24px;
}

@media (max-width: 860px) {
  .tools-tabs {
    padding: 8px;
  }

  .tools-panel {
    padding: 16px;
  }
}
</style>
