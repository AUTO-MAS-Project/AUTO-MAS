<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { message } from 'ant-design-vue'
import { OpenAPI } from '@/api'
import PluginUiMount from '@/host/PluginUiMount.vue'
import { usePluginRegistry } from '@/composables/usePluginScriptTypes'
import { onConnected } from '@/services/websocket/connection'
import { subscribe, unsubscribe } from '@/services/websocket/subscriptions'
import { WS_ID_PLUGIN, WS_PLUGIN_CAPABILITIES_UPDATED } from '@/services/websocket/types'
import type { PluginUiEditor } from '@/host/usePluginUiRuntime'
import { compatibleWheel, indexPluginScriptTypes } from '@/utils/pluginScriptTypes'
import { useMcpApi } from '@/composables/useMcpApi'
import { isRemoteWeb } from '@/utils/environment'
import { AppPage, PageHeader, PageSurface, StateView } from '@/components/ui'
import McpStartupSwitch from './components/McpStartupSwitch.vue'
import McpAgentPrompt from './components/McpAgentPrompt.vue'
import VirtualDisplayTool from './components/VirtualDisplayTool.vue'
import FailureReplayTool from './components/FailureReplayTool.vue'
import CdkNoticeTool from './components/CdkNoticeTool.vue'

const { t, locale } = useI18n()
const registry = usePluginRegistry()
const tools = computed(() =>
  [...indexPluginScriptTypes(registry.data.value?.data).toolsPanels].flatMap(([uid, panel]) => {
    const mount = compatibleWheel(panel.mount)
    return mount ? [{ key: 'plugin:' + uid, uid, title: panel.title, mount }] : []
  })
)
const editor = computed<PluginUiEditor>(() => ({
  locale: locale.value,
  locked: true,
  busy: false,
  groups: [],
  values: {},
  configRevision: 0,
  save: async () => ({ ok: false, code: 'read_only', message: t('core.plugins.saveFailed') }),
  runAction: async () => 'error',
  notify: (severity, text) => void message[severity](text),
}))
async function refreshTool(key: string) {
  return (await registry.refetch()).isSuccess && tools.value.some(tool => tool.key === key)
}
const activeTab = ref('mcp')
// 插件页签自行处理刷新和卸载；停留在内置工具时也要能看到新启用的插件。
const refreshInactiveRegistry = () => {
  if (!activeTab.value.startsWith('plugin:')) void registry.refetch()
}
const subscription = subscribe(
  { id: WS_ID_PLUGIN, type: WS_PLUGIN_CAPABILITIES_UPDATED },
  refreshInactiveRegistry
)
const offConnected = onConnected(refreshInactiveRegistry)
onUnmounted(() => {
  unsubscribe(subscription)
  offConnected()
})
watch(tools, panels => {
  if (activeTab.value.startsWith('plugin:') && !panels.some(tool => tool.key === activeTab.value))
    activeTab.value = 'mcp'
})
const { status, loading, retrying, error, refresh, retry, dispose } = useMcpApi()
const tick = ref(0)
const observedAt = ref(performance.now())
let timer: ReturnType<typeof setInterval> | undefined
const running = computed(() => status.value?.state === 'running')
const description = computed(() => {
  const snapshot = status.value
  if (!snapshot) return ''
  return t(`core.tools.mcp.${snapshot.state === 'running' ? snapshot.stage : snapshot.state}`)
})
const elapsed = computed(() => {
  const snapshot = status.value
  if (!snapshot) return '—'
  const extra = running.value ? Math.max(0, tick.value - observedAt.value) : 0
  return `${((snapshot.elapsedMs + extra) / 1000).toFixed(1)} s`
})
const address = computed(() => `${OpenAPI.BASE.replace(/\/+$/, '')}/mcp`)
const statusColor = computed(() => {
  if (status.value?.state === 'ready') return 'success'
  if (status.value?.state === 'failed') return 'error'
  return running.value ? 'processing' : 'default'
})

// 用浏览器单调时钟累计收到快照后的时长，不受两端墙钟偏差影响。
watch(status, () => {
  observedAt.value = performance.now()
  tick.value = observedAt.value
})
onMounted(() => {
  void refresh()
  timer = setInterval(() => {
    tick.value = performance.now()
  }, 250)
})
onUnmounted(() => {
  clearInterval(timer)
  dispose()
})
</script>

<template>
  <AppPage layout="scroll" class="tools-page">
    <PageHeader :title="t('core.tools.title')" />
    <PageSurface padding="none" :scrollable="false">
      <a-tabs v-model:active-key="activeTab" type="card" class="tools-tabs">
        <a-tab-pane key="mcp" :tab="t('core.tools.mcp.title')">
          <div class="tools-panel">
            <a-alert v-if="error" type="error" show-icon :message="error" class="tools-error">
              <template #action>
                <a-button size="small" :loading="loading" @click="refresh">{{
                  t('core.tools.mcp.refresh')
                }}</a-button>
              </template>
            </a-alert>
            <StateView
              :loading="loading && !status"
              :empty="!status"
              :empty-description="t('core.tools.mcp.noStatus')"
              :min-height="160"
            >
              <template v-if="status">
                <McpStartupSwitch :status="status" />
                <div class="tools-service-header">
                  <a-space>
                    <a-spin v-if="running" size="small" />
                    <a-tag :color="statusColor">{{ description }}</a-tag>
                  </a-space>
                  <!-- 重启 MCP 服务只在主机桌面进行，远程网关不转发 -->
                  <a-button
                    v-if="status.state === 'failed' && !isRemoteWeb"
                    type="primary"
                    :loading="retrying"
                    :disabled="retrying || status.error === 'cleanup_failed'"
                    @click="retry"
                    >{{ t('core.tools.mcp.retry') }}</a-button
                  >
                </div>
                <a-descriptions :column="1" size="small">
                  <a-descriptions-item :label="t('core.tools.mcp.elapsed')">{{
                    elapsed
                  }}</a-descriptions-item>
                  <a-descriptions-item
                    v-if="status.state === 'ready'"
                    :label="t('core.tools.mcp.toolCount')"
                  >
                    {{ status.toolCount }}
                  </a-descriptions-item>
                  <a-descriptions-item
                    v-if="status.state === 'ready'"
                    :label="t('core.tools.mcp.address')"
                  >
                    <a-typography-text copyable>{{ address }}</a-typography-text>
                  </a-descriptions-item>
                </a-descriptions>
                <a-alert
                  v-if="status.error"
                  type="error"
                  show-icon
                  :message="t(`core.tools.mcp.errors.${status.error}`)"
                  :description="t('core.tools.mcp.seeLogs')"
                />
                <McpAgentPrompt :address="address" />
              </template>
            </StateView>
          </div>
        </a-tab-pane>
        <!-- 虚拟显示器操作主机的显示设备，远程网关不转发 -->
        <a-tab-pane
          v-if="!isRemoteWeb"
          key="virtualDisplay"
          :tab="t('core.setting.display.section')"
        >
          <div class="tools-panel">
            <VirtualDisplayTool />
          </div>
        </a-tab-pane>
        <a-tab-pane key="failureReplay" :tab="t('core.setting.replay.section')">
          <div class="tools-panel">
            <FailureReplayTool />
          </div>
        </a-tab-pane>
        <a-tab-pane key="cdk-notice" :tab="t('core.setting.others.cdkNoticeTitle')">
          <div class="tools-panel">
            <CdkNoticeTool />
          </div>
        </a-tab-pane>
        <a-tab-pane v-for="tool in tools" :key="tool.key" :tab="tool.title">
          <div v-if="activeTab === tool.key" class="tools-panel">
            <PluginUiMount
              :mount="tool.mount"
              :target="{
                kind: 'tools',
                pluginId: tool.uid,
                configUid: tool.uid,
                scriptId: null,
                userId: null,
                planId: null,
              }"
              :editor="editor"
              :refresh="() => refreshTool(tool.key)"
            >
              <template #fallback
                ><a-alert type="error" show-icon :message="t('core.plugins.loadFailed')"
              /></template>
            </PluginUiMount>
          </div>
        </a-tab-pane>
      </a-tabs>
    </PageSurface>
  </AppPage>
</template>

<style scoped>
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

.tools-service-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 16px;
  margin-bottom: 24px;
}

.tools-error {
  margin-bottom: 16px;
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
