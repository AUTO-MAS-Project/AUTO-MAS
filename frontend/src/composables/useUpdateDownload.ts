import { translate as t } from '@/i18n'
import { computed, ref } from 'vue'
import { message } from 'ant-design-vue'
import { openConfirm } from '@/composables/useConfirm'
import { connectionState, onConnected } from '@/services/websocket/connection'
import { createLowSpeedDetector } from '@/composables/updateDownloadSpeed'
import { formatBytes, formatSpeed } from '@/utils/byteFormat'
import { updateDownloadApi, type UpdateDownloadSnapshot } from '@/services/updateDownloadApi'
import type { ChangelogData } from '@/utils/changelog'
import { beginAnalyticsOperation } from '@/utils/analytics'
import { analyticsUpdateSource, beginDownloadAnalytics } from '@/utils/updateAnalytics'
import type { AnalyticsEventProps } from '@/types/analytics'

const logger = window.electronAPI.getLogger('更新下载状态')

const DOWNLOAD_TIMEOUT_MS = 2 * 60 * 60 * 1000
type UpdateDownloadStatus = Exclude<UpdateDownloadSnapshot['status'], 'cancelled'> | 'cancelling'

const status = ref<UpdateDownloadStatus>('idle')
const modalVisible = ref(false)
const installing = ref(false)
const source = ref('')
const downloadedSize = ref(0)
const fileSize = ref(0)
const speed = ref(0)
const failureReason = ref('')
const conflictReport = ref<UpdateDownloadSnapshot['conflictReport']>()
const conflictPreview = ref<UpdateDownloadSnapshot['conflictPreview']>()
const previewBusy = ref(false)
const review = ref<UpdateDownloadSnapshot['review']>()
const preparation = ref<UpdateDownloadSnapshot['preparation']>()
const latestVersion = ref('')
const updateData = ref<ChangelogData>({})

let disposeUpdateEvents: (() => void) | null = null
let disposeConnectedListener: (() => void) | null = null
let snapshotGeneration = 0
let mutationGeneration = 0
let downloadTimeout: ReturnType<typeof setTimeout> | null = null
const lowSpeedDetector = createLowSpeedDetector()
let downloadAnalytics: ReturnType<typeof beginDownloadAnalytics> | null = null

const finishDownloadAnalytics = (
  outcome: AnalyticsEventProps['update_download_finished']['outcome']
) => {
  const operation = downloadAnalytics
  downloadAnalytics = null
  operation?.finish(source.value, outcome)
}

const progressPercent = computed(() => {
  if (fileSize.value <= 0) return 0
  return Math.min((downloadedSize.value / fileSize.value) * 100, 100)
})

const sourceLabel = computed(() => {
  if (!source.value) return ''
  const labels: Record<string, string> = {
    GitHub: t('bootstrap.comp.sourceGithub'),
    CNB: t('bootstrap.comp.sourceCnb'),
    MirrorChyan: t('bootstrap.comp.sourceMirror'),
    AutoSite: t('bootstrap.comp.sourceCustom'),
  }
  return labels[source.value] || source.value
})

const downloadHint = computed(() => {
  if (status.value === 'prechecking') return t('bootstrap.upgrade.checking')
  if (status.value === 'awaiting_confirmation') return t('bootstrap.upgrade.title')
  if (status.value === 'confirmed') {
    switch (preparation.value?.phase) {
      case 'sealing':
        return t('bootstrap.upgrade.pending')
      case 'preparing':
        return t('bootstrap.upgrade.preparing')
      case 'closing':
        return t('bootstrap.upgrade.closing')
      case 'launching':
        return t('bootstrap.upgrade.launching')
      case 'resuming':
        return t('bootstrap.upgrade.resuming')
      default:
        return t('bootstrap.upgrade.confirmed')
    }
  }
  if (status.value === 'completed') return t('bootstrap.comp.downloadReady')
  if (status.value === 'switchingSource') return t('bootstrap.comp.downloadSwitching')
  if (status.value === 'cancelling') return t('bootstrap.comp.downloadCancelling')
  if (status.value === 'failed') return t('bootstrap.comp.downloadFailed')
  if (status.value === 'downloading') {
    const source = sourceLabel.value
      ? t('bootstrap.comp.downloadSource', { source: sourceLabel.value })
      : ''
    return t('bootstrap.comp.downloading', { source, progress: progressPercent.value.toFixed(1) })
  }
  return ''
})

const estimatedTimeRemaining = computed(() => {
  if (speed.value <= 0 || downloadedSize.value <= 0 || fileSize.value <= 0) return ''
  const remainingBytes = fileSize.value - downloadedSize.value
  const remainingSeconds = remainingBytes / speed.value

  if (remainingSeconds < 60) {
    return `${Math.ceil(remainingSeconds)}秒`
  }
  if (remainingSeconds < 3600) {
    const minutes = Math.floor(remainingSeconds / 60)
    const seconds = Math.ceil(remainingSeconds % 60)
    return `${minutes}分${seconds}秒`
  }

  const hours = Math.floor(remainingSeconds / 3600)
  const minutes = Math.floor((remainingSeconds % 3600) / 60)
  return `${hours}小时${minutes}分钟`
})

const stopRuntimeMonitoring = () => {
  if (downloadTimeout) {
    clearTimeout(downloadTimeout)
    downloadTimeout = null
  }
}

const startRuntimeMonitoring = () => {
  stopRuntimeMonitoring()

  downloadTimeout = setTimeout(() => {
    if (
      status.value === 'downloading' ||
      status.value === 'cancelling' ||
      status.value === 'switchingSource'
    ) {
      logger.warn('更新下载等待超时')
      finishDownloadAnalytics('observation_unknown')
      status.value = 'failed'
      failureReason.value = '下载超时，请检查网络连接；后台任务可能仍在运行'
      speed.value = 0
      stopRuntimeMonitoring()
    }
  }, DOWNLOAD_TIMEOUT_MS)
}

const ensureSubscription = () => {
  // 按需建立唯一的桌面更新事件订阅，避免多个调用者重复监听同一下载。
  if (disposeUpdateEvents) return
  disposeUpdateEvents = window.electronAPI.onAppUpdate(({ snapshot }) => {
    invalidateSnapshot()
    previewBusy.value = false
    applyDownloadSnapshot(snapshot, true)
  })
}

const clearSubscription = () => {
  // 解除桌面更新事件订阅并清空释放函数，允许后续重新订阅。
  disposeUpdateEvents?.()
  disposeUpdateEvents = null
}

const resetState = () => {
  stopRuntimeMonitoring()
  downloadAnalytics = null
  status.value = 'idle'
  source.value = ''
  downloadedSize.value = 0
  fileSize.value = 0
  speed.value = 0
  failureReason.value = ''
  conflictReport.value = undefined
  conflictPreview.value = undefined
  review.value = undefined
  preparation.value = undefined
  previewBusy.value = false
  lowSpeedDetector.reset()
}

// 主进程事件和本地操作使先前发出的快照请求失效。
const invalidateSnapshot = (): number => {
  snapshotGeneration++
  mutationGeneration++
  return mutationGeneration
}

const isCurrentOperation = (generation: number): boolean => generation === mutationGeneration

const getActionErrorMessage = (error: unknown, fallback: string): string => {
  if (typeof error === 'object' && error !== null && 'body' in error) {
    const body = (error as { body?: unknown }).body
    if (typeof body === 'object' && body !== null && 'message' in body) {
      const bodyMessage = (body as { message?: unknown }).message
      if (typeof bodyMessage === 'string' && bodyMessage.trim()) return bodyMessage
    }
  }
  if (error instanceof Error && error.message.trim()) return error.message
  return fallback
}

const checkLowSpeed = () => {
  if (lowSpeedDetector.update(source.value, speed.value)) {
    const id = review.value?.operationId
    void openConfirm({
      title: t('bootstrap.comp.downloadSlow', {
        source: sourceLabel.value || t('bootstrap.comp.currentSource'),
      }),
      description: t('bootstrap.misc.downloadHasBeenUnder'),
      okText: t('bootstrap.misc.switchCnbSource'),
      cancelText: t('bootstrap.misc.continueDownload'),
      zIndex: 10001,
      onOk: () => {
        if (id === review.value?.operationId) return switchDownloadSource('low_speed')
      },
    })
  }
}

const applyDownloadSnapshot = (snapshot: UpdateDownloadSnapshot, live = false): void => {
  if (snapshot.status === 'idle' || snapshot.status === 'cancelled') {
    if (live && snapshot.status === 'cancelled') finishDownloadAnalytics('cancelled')
    resetState()
    modalVisible.value = false
    return
  }
  const legacyDownload = snapshot.status === 'downloading' || snapshot.status === 'switchingSource'
  if (legacyDownload) {
    if (!downloadTimeout) startRuntimeMonitoring()
  } else stopRuntimeMonitoring()
  if (!snapshot.preparation && !legacyDownload) lowSpeedDetector.reset()
  const stayHidden =
    !modalVisible.value &&
    ((preparation.value && snapshot.preparation?.phase === 'preparing') ||
      (live && (legacyDownload || snapshot.status === 'completed') && status.value !== 'idle'))
  preparation.value = snapshot.preparation
  source.value = snapshot.source ?? ''
  downloadedSize.value = snapshot.downloaded_size ?? 0
  fileSize.value = snapshot.file_size ?? 0
  speed.value = snapshot.speed ?? 0
  if (snapshot.version) latestVersion.value = snapshot.version
  failureReason.value = snapshot.message ?? ''
  review.value = snapshot.review
  conflictReport.value = snapshot.status === 'failed' ? snapshot.conflictReport : undefined
  conflictPreview.value = snapshot.conflictPreview

  status.value = snapshot.status
  modalVisible.value = !stayHidden
  if (snapshot.status === 'failed') {
    speed.value = 0
    failureReason.value ||= '下载失败'
  }

  // 重连快照只恢复界面，下载统计和低速提醒仅跟踪实时事件。
  if (!live) {
    if (!legacyDownload && !snapshot.preparation) downloadAnalytics = null
    return
  }
  if (snapshot.status === 'failed') finishDownloadAnalytics('failed')
  else if (snapshot.status === 'completed' || snapshot.preparation?.download === 'verified')
    finishDownloadAnalytics('completed')
  else if (
    snapshot.status === 'downloading' ||
    (snapshot.preparation?.phase === 'preparing' && snapshot.preparation.download === 'downloading')
  ) {
    if (!downloadAnalytics) {
      downloadAnalytics = beginDownloadAnalytics(latestVersion.value)
      downloadAnalytics.started(source.value)
    }
    checkLowSpeed()
  }
}

async function refreshUpdateDownloadSnapshot(): Promise<void> {
  const generation = ++snapshotGeneration
  try {
    const snapshot = await updateDownloadApi.status()
    if (generation !== snapshotGeneration) return
    applyDownloadSnapshot(snapshot)
  } catch (error) {
    const errorMessage = error instanceof Error ? error.message : String(error)
    logger.warn(`读取更新下载快照失败: ${errorMessage}`)
  }
}

/** 在主连接建立前注册更新下载常驻订阅；幂等。 */
export function bootstrapUpdateDownloadSubscriptions(): void {
  ensureSubscription()
  if (!disposeConnectedListener) {
    disposeConnectedListener = onConnected(refreshUpdateDownloadSnapshot)
  }
  if (connectionState().value === 'open') void refreshUpdateDownloadSnapshot()
}

/** 应用最终退出时释放更新下载常驻资源；幂等。 */
export function disposeUpdateDownloadSubscriptions(): void {
  downloadAnalytics = null
  invalidateSnapshot()
  disposeConnectedListener?.()
  disposeConnectedListener = null
  clearSubscription()
  stopRuntimeMonitoring()
}

const start = async (version: string, data: ChangelogData, downloader?: 'builtin' | 'fluxdown') => {
  logger.info(`检查升级影响: ${version}`)
  const operationGeneration = invalidateSnapshot()
  resetState()
  latestVersion.value = version
  updateData.value = data

  ensureSubscription()
  status.value = 'prechecking'
  modalVisible.value = true
  try {
    const response = await updateDownloadApi.start(version, downloader, () =>
      isCurrentOperation(operationGeneration)
    )
    if (!isCurrentOperation(operationGeneration)) return
    if (response.code !== 200) throw new Error(response.message || '预检请求失败')
    if (response.snapshot) applyDownloadSnapshot(response.snapshot)
    else {
      status.value = 'downloading'
      startRuntimeMonitoring()
    }
  } catch (error) {
    if (!isCurrentOperation(operationGeneration)) return
    const errorMessage = getActionErrorMessage(error, '网络请求失败，请检查网络连接')
    logger.error(`发起升级预检失败: ${errorMessage}`)
    status.value = 'failed'
    failureReason.value = errorMessage
  }
}

const stopTasks = async () => {
  const current = review.value
  if (
    !current?.operationId ||
    preparation.value?.phase !== 'preparing' ||
    preparation.value.stopping ||
    preparation.value.drained
  )
    return
  try {
    await updateDownloadApi.stopTasks(current.operationId)
  } catch (error) {
    message.error(getActionErrorMessage(error, t('bootstrap.pluginConflict.retryFailed')))
  }
}

const cancel = async () => {
  const checking = status.value === 'prechecking'
  const downloading = status.value === 'downloading' || status.value === 'switchingSource'
  if (
    !checking &&
    !downloading &&
    (!preparation.value ||
      preparation.value.phase === 'resuming' ||
      preparation.value.phase === 'launching')
  )
    return
  if (preparation.value && !review.value?.operationId) return reset()
  const generation = invalidateSnapshot()
  if (checking) previewBusy.value = true
  if (downloading) status.value = 'cancelling'
  try {
    const response = await updateDownloadApi.cancel()
    if (!isCurrentOperation(generation)) return
    if (response.code !== 200) throw new Error(response.message || '取消下载失败')
    if (downloading) finishDownloadAnalytics('cancelled')
    if (checking || downloading) reset()
    else await refreshUpdateDownloadSnapshot()
  } catch (error) {
    if (!isCurrentOperation(generation)) return
    previewBusy.value = false
    message.error(getActionErrorMessage(error, '取消下载失败'))
    await refreshUpdateDownloadSnapshot()
    if (status.value === 'cancelling') status.value = 'downloading'
  }
}

const background = () => {
  modalVisible.value = false
}

const open = () => {
  if (status.value !== 'idle') {
    modalVisible.value = true
  }
}

const switchToCnb = () => switchDownloadSource('manual')

const switchDownloadSource = async (trigger_kind: 'manual' | 'low_speed') => {
  const legacy = status.value === 'downloading'
  if (
    source.value !== 'GitHub' ||
    (!legacy &&
      (!review.value?.operationId ||
        preparation.value?.phase !== 'preparing' ||
        preparation.value.download !== 'downloading'))
  )
    return
  const operation = beginAnalyticsOperation('update_source_changed')
  const dimensions = {
    from_kind: analyticsUpdateSource(source.value),
    to_kind: 'cnb' as const,
    trigger_kind,
  }

  const operationGeneration = invalidateSnapshot()
  if (legacy) status.value = 'switchingSource'
  try {
    const response = await updateDownloadApi.switchToCnb()
    operation.finish({ ...dimensions, outcome: response.code === 200 ? 'success' : 'failure' })
    if (!isCurrentOperation(operationGeneration)) return
    if (response.code !== 200) message.error(response.message || '切换下载源失败')
    if (legacy) await refreshUpdateDownloadSnapshot()
  } catch (error) {
    operation.finish({ ...dimensions, outcome: 'unknown' })
    if (!isCurrentOperation(operationGeneration)) return
    message.error(getActionErrorMessage(error, '切换下载源失败'))
    if (legacy) await refreshUpdateDownloadSnapshot()
  }
}

const retry = async () => {
  await start(latestVersion.value, updateData.value)
}

const runPreview = async (request: () => Promise<UpdateDownloadSnapshot>) => {
  if (previewBusy.value) return
  const generation = invalidateSnapshot()
  previewBusy.value = true
  try {
    const snapshot = await request()
    if (isCurrentOperation(generation)) applyDownloadSnapshot(snapshot)
  } catch (error) {
    if (isCurrentOperation(generation))
      message.error(getActionErrorMessage(error, t('bootstrap.pluginConflict.retryFailed')))
  } finally {
    if (isCurrentOperation(generation)) previewBusy.value = false
  }
}

const confirmUpgrade = (policy: 'wait' | 'stop') => {
  const current = review.value
  if (!current || status.value !== 'awaiting_confirmation') return
  return runPreview(async () => {
    const operation = beginAnalyticsOperation('update_install_requested')
    try {
      const snapshot = await updateDownloadApi.confirm({
        operationId: current.operationId,
        revision: current.revision,
        policy,
      })
      operation.finish({
        choice: 'install_now',
        request_outcome: snapshot.status === 'confirmed' ? 'accepted' : 'rejected',
      })
      return snapshot
    } catch (error) {
      operation.finish({ choice: 'install_now', request_outcome: 'unknown' })
      throw error
    }
  })
}

const previewUninstalls = (uninstalls?: string[]) => {
  const operationId = conflictPreview.value?.operationId
  if (!operationId || !['failed', 'awaiting_confirmation'].includes(status.value)) return
  return runPreview(() => updateDownloadApi.recalculate(operationId, uninstalls))
}

/** 多次失败后在失败弹窗里给用户的显式选择：改用内置 httpx 重新下载 */
const retryWithBuiltin = async () => {
  await start(latestVersion.value, updateData.value, 'builtin')
}

const install = async () => {
  // 请求桌面主进程安装已准备更新包，记录请求是否受理并在成功启动安装器后关闭下载界面。
  if (installing.value || status.value !== 'completed') return
  installing.value = true
  const operation = beginAnalyticsOperation('update_install_requested')
  try {
    const response = await updateDownloadApi.install()
    operation.finish({
      choice: 'install_now',
      request_outcome: response.code === 200 ? 'accepted' : 'rejected',
    })
    if (response.code === 200) {
      message.success(t('bootstrap.misc.installerStarted'))
      resetState()
      modalVisible.value = false
    } else {
      message.error(response.message || '启动安装失败')
    }
  } catch (error) {
    operation.finish({ choice: 'install_now', request_outcome: 'unknown' })
    const errorMessage = error instanceof Error ? error.message : String(error)
    logger.error(`安装失败: ${errorMessage}`)
    message.error(t('bootstrap.misc.couldNotStartInstaller'))
  } finally {
    installing.value = false
  }
}

const installLater = () => {
  beginAnalyticsOperation('update_install_requested').finish({
    choice: 'later',
    request_outcome: 'not_requested',
  })
  modalVisible.value = false
}

const declineUpgrade = () => {
  installLater()
  reset()
}

const reset = () => {
  const operationId = conflictPreview.value?.operationId
  if (operationId) {
    void updateDownloadApi.cancelPreview(operationId).catch((error: unknown) => {
      logger.error(getActionErrorMessage(error, '取消升级预检失败'))
    })
  }
  invalidateSnapshot()
  resetState()
  modalVisible.value = false
}

export function useUpdateDownload() {
  return {
    status,
    modalVisible,
    installing,
    estimatedTimeRemaining,
    install,
    installLater,
    source,
    sourceLabel,
    downloadHint,
    downloadedSize,
    fileSize,
    speed,
    progressPercent,
    failureReason,
    conflictReport,
    conflictPreview,
    review,
    preparation,
    stopTasks,
    confirmUpgrade,
    previewBusy,
    previewUninstalls,
    latestVersion,
    updateData,
    formatBytes,
    formatSpeed,
    start,
    cancel,
    background,
    open,
    switchToCnb,
    retry,
    retryWithBuiltin,
    declineUpgrade,
    reset,
    bootstrapUpdateDownloadSubscriptions,
    refreshUpdateDownloadSnapshot,
    disposeUpdateDownloadSubscriptions,
    checkLowSpeed,
  }
}
