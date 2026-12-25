import { isDevelopmentEnvironment as isDev } from '@/platform/runtime/environment'
import { useUpdateDownload, type UpdateDownloadStatus } from '../update/public/useUpdateDownload'
import { useUpdateModal } from '../../platform/update/useUpdateChecker'

const assertDevelopment = () => {
  if (!isDev) {
    throw new Error('更新下载调试工具仅可在开发模式使用')
  }
}

export function useUpdateDownloadDevtools() {
  assertDevelopment()

  const download = useUpdateDownload()
  const updateModal = useUpdateModal()

  const simulateUpdateAvailable = (version: string) => {
    assertDevelopment()
    updateModal.showUpdateModal(
      {
        [version]: {
          破坏性变更: ['更新下载测试页模拟的破坏性变更条目'],
          本次亮点: ['更新下载测试页模拟的亮点条目'],
          新增: ['更新下载测试页模拟的版本更新'],
          修复: ['取消、后台下载、失败恢复与切源状态'],
        },
      },
      version
    )
  }

  const simulateProgress = (
    source: 'GitHub' | 'CNB' | 'MirrorChyan' | 'AutoSite',
    percent: number,
    speedBytesPerSecond: number
  ) => {
    assertDevelopment()
    const fileSize = 100 * 1024 * 1024
    download.status.value = 'downloading'
    download.modalVisible.value = true
    download.receiveProgress({
      downloaded_size: Math.round((fileSize * percent) / 100),
      file_size: fileSize,
      speed: speedBytesPerSecond,
      source,
    })
  }

  const simulateStatus = (nextStatus: UpdateDownloadStatus, reason = '') => {
    assertDevelopment()
    download.status.value = nextStatus
    download.failureReason.value = reason
    download.modalVisible.value = nextStatus !== 'idle'
  }

  const simulateFailure = (reason: string) => {
    assertDevelopment()
    download.receiveFailed(reason)
  }

  const simulateCompletion = () => {
    assertDevelopment()
    download.receiveCompleted()
  }

  const resetSimulation = () => {
    assertDevelopment()
    download.reset()
  }

  return {
    simulateUpdateAvailable,
    simulateProgress,
    simulateStatus,
    simulateFailure,
    simulateCompletion,
    resetSimulation,
  }
}
