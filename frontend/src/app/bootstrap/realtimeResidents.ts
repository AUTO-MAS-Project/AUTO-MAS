import {
  bootstrapUpdateDownloadSubscriptions,
  disposeUpdateDownloadSubscriptions,
} from '@/modules/update/public/useUpdateDownload'
import {
  bootstrapResidentResources,
  registerResidentResource,
} from '@/platform/websocket/residentResources'
import {
  bootstrapTaskRuntimeState,
  disposeTaskRuntimeState,
} from '@/platform/tasks/useTaskRuntimeState'
import { bootstrapSchedulerTabs, disposeSchedulerTabs } from '@/modules/scheduler/public/store'
import { bootstrapTaskFeedback, disposeTaskFeedback } from '@/modules/tasks/useTaskFeedback'
import { bootstrapSystemNotices, disposeSystemNotices } from '@/platform/services/systemNotices'
import { bootstrapTaskAnalytics, disposeTaskAnalytics } from '@/modules/tasks/taskAnalytics'
import { useBackendI18nStore } from '@/platform/i18n/backendI18n'
import { bootstrapConfigUiSync, disposeConfigUiSync } from '@/platform/config/configUiSync'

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
    registered = true
  }
  bootstrapResidentResources()
}
