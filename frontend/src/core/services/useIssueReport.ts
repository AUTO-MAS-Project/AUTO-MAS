import { message } from 'ant-design-vue'
import { ref } from 'vue'

import { translate as t } from '@/core/i18n'

import { showIssueReportGuide } from '@/core/services/issueReportGuide'

export interface ReportLogger {
  info: (message: string) => void | Promise<void>
  error: (message: string) => void | Promise<void>
}

interface IssueReportResult {
  success: boolean
  message?: string
  zipPath?: string
  directoryPaths?: string[]
  /** 自动分卷后的全部 ZIP 路径，单卷时等于 [zipPath] */
  volumes?: string[]
  error?: string
  incompleteCount?: number
}

interface IssueReportOptions {
  /** 产品展示名，如 'OK-WW' / 'MaaEnd' */
  label: string
  /** 问题包文件名兜底前缀，如 'OK-WW-logs-*.zip' */
  fallbackName: string
  exportFn: () => Promise<IssueReportResult | undefined> | undefined
}

export function useIssueReport(logger: ReportLogger) {
  const exporting = ref(false)

  const exportIssueReport = async (options: IssueReportOptions) => {
    if (exporting.value) return
    exporting.value = true
    try {
      const result = await options.exportFn()

      if (!result) {
        message.error(t('core.misc.exportDidNotRespond'))
        logger.error(`导出 ${options.label} 问题包失败: 未收到响应`)
        return
      }

      if (result.success) {
        const successMessage =
          result.message || t('core.misc.issueReportSuccess', { label: options.label })
        if (result.incompleteCount) message.warning(successMessage)
        else message.success(successMessage)
        logger.info(
          `导出 ${options.label} 问题包成功: ${result.zipPath || result.directoryPaths?.join('、') || '路径未知'}`
        )
        if (result.directoryPaths) return
        if (result.zipPath) {
          await window.electronAPI?.showItemInFolder?.(result.zipPath)
        }
        showIssueReportGuide(result.zipPath, options.fallbackName)
        return
      }

      if (result.error === '用户取消') {
        return
      }

      const errorMsg = result.error || t('core.misc.issueReportFailed', { label: options.label })
      logger.error(`导出 ${options.label} 问题包失败: ${errorMsg}`)
      message.error(errorMsg)
    } catch (error) {
      const errorMsg = error instanceof Error ? error.message : String(error)
      logger.error(`导出 ${options.label} 问题包失败: ${errorMsg}`)
      message.error(t('core.misc.couldNotExportIssue', { p0: errorMsg }))
    } finally {
      exporting.value = false
    }
  }

  return { exporting, exportIssueReport }
}
