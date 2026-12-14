import {
  bootstrapUpdateDownloadSubscriptions,
  disposeUpdateDownloadSubscriptions,
} from '@/composables/useUpdateDownload'
import {
  bootstrapResidentResources,
  registerResidentResource,
} from '@/services/websocket/residentResources'
import {
  bootstrapTaskRuntimeState,
  disposeTaskRuntimeState,
} from '@/composables/useTaskRuntimeState'
import { bootstrapSchedulerTabs, disposeSchedulerTabs } from '@/stores/scheduler'
import { bootstrapTaskFeedback, disposeTaskFeedback } from '@/composables/useTaskFeedback'
import { bootstrapSystemNotices, disposeSystemNotices } from '@/services/systemNotices'
import { bootstrapTaskAnalytics, disposeTaskAnalytics } from '@/services/taskAnalytics'
import { useBackendI18nStore } from '@/stores/backendI18n'
import { bootstrapMcpStatus, disposeMcpStatus } from '@/composables/useMcpApi'
import { bootstrapConfigUiSync, disposeConfigUiSync } from '@/services/configUiSync'
import {
  bootstrapVirtualDisplayPrompt,
  disposeVirtualDisplayPrompt,
} from '@/services/virtualDisplayPrompt'
import { isRemoteWeb } from '@/utils/environment'

let registered = false

/**
 * 在首个主 WebSocket 连接前注册并启动所有应用级常驻业务订阅。
 *
 * 这是组合根：业务模块间不互相依赖，应用生命周期只依赖通用资源注册表。
 */
export function bootstrapRealtimeResidents(): void {
  if (!registered) {
    registerResidentResource('config-ui', {
      bootstrap: bootstrapConfigUiSync,
      dispose: disposeConfigUiSync,
    })
    registerResidentResource('mcp-status', {
      bootstrap: bootstrapMcpStatus,
      dispose: disposeMcpStatus,
    })
    registerResidentResource('backend-i18n', {
      bootstrap: () => useBackendI18nStore().bootstrap(),
      dispose: () => useBackendI18nStore().dispose(),
    })
    registerResidentResource('task-analytics', {
      bootstrap: bootstrapTaskAnalytics,
      dispose: disposeTaskAnalytics,
    })
    registerResidentResource('task-runtime', {
      bootstrap: bootstrapTaskRuntimeState,
      dispose: disposeTaskRuntimeState,
    })
    registerResidentResource('task-feedback', {
      bootstrap: bootstrapTaskFeedback,
      dispose: disposeTaskFeedback,
    })
    registerResidentResource('scheduler', {
      bootstrap: bootstrapSchedulerTabs,
      dispose: disposeSchedulerTabs,
    })
    registerResidentResource('update-download', {
      bootstrap: bootstrapUpdateDownloadSubscriptions,
      dispose: disposeUpdateDownloadSubscriptions,
    })
    registerResidentResource('system-notices', {
      bootstrap: bootstrapSystemNotices,
      dispose: disposeSystemNotices,
    })
    // 询问是否拆除虚拟屏的弹窗属于主机桌面，网页端无法处理
    if (!isRemoteWeb) {
      registerResidentResource('virtual-display-prompt', {
        bootstrap: bootstrapVirtualDisplayPrompt,
        dispose: disposeVirtualDisplayPrompt,
      })
    }
    registered = true
  }
  bootstrapResidentResources()
}
