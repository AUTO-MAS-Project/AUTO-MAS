import { isDevelopmentEnvironment as isDev } from '@/utils/environment'
import { useUpdateDownload } from './useUpdateDownload'
import { useUpdateModal } from './useUpdateChecker'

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

  const simulatePreparation = (phase: 'preparing' | 'resuming', verified = false) => {
    assertDevelopment()
    download.status.value = 'confirmed'
    download.modalVisible.value = true
    download.review.value = {
      operationId: '',
      revision: 'demo',
      policy: 'wait',
      appVersion: 'v9.9.9',
      originAppVersion: import.meta.env.VITE_APP_VERSION,
      pythonVersion: '3.12',
      sdkVersion: '9.9.9',
      changes: [],
      tasks: {
        instanceId: '',
        creatingCount: 0,
        runningCount: 1,
        finishingCount: 0,
        activeTriggerCount: 0,
        activeCommunitySignCount: 0,
      },
    }
    download.preparation.value = {
      phase,
      download: verified ? 'verified' : 'downloading',
      environmentReady: verified,
      drained: false,
      stopping: false,
    }
  }

  const simulateProgress = (
    source: 'GitHub' | 'CNB' | 'MirrorChyan' | 'AutoSite',
    percent: number,
    speedBytesPerSecond: number
  ) => {
    simulatePreparation('preparing')
    const fileSize = 100 * 1024 * 1024
    download.downloadedSize.value = Math.round((fileSize * percent) / 100)
    download.fileSize.value = fileSize
    download.speed.value = speedBytesPerSecond
    download.source.value = source
    download.checkLowSpeed()
  }

  const simulateFailure = (reason: string) => {
    assertDevelopment()
    download.preparation.value = undefined
    download.review.value = undefined
    download.failureReason.value = reason
    download.status.value = 'failed'
    download.modalVisible.value = true
  }

  const resetSimulation = () => {
    assertDevelopment()
    download.reset()
  }

  return {
    simulateUpdateAvailable,
    simulateProgress,
    simulateCancellation: () => simulatePreparation('resuming'),
    simulateFailure,
    simulateCompletion: () => simulatePreparation('preparing', true),
    resetSimulation,
  }
}
