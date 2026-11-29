import { readonly, ref, type ComputedRef } from 'vue'
import { useQuery } from '@tanstack/vue-query'
import { useIssueReport, type ReportLogger } from '@/composables/useIssueReport'
import { translate as t } from '@/i18n'

// 故障卡片只有磁盘上的配置类型，入口不能依赖插件的运行时注册表。
const REPORT_LABELS: Partial<Record<string, string>> = {
  MaaConfig: 'MAA',
  MaaEndConfig: 'MaaEnd',
  OkwwConfig: 'OK-WW',
  OkNteConfig: 'OK-NTE',
  ZzzOdConfig: 'ZZZ-OD',
  WhimboxConfig: 'Whimbox',
  BetterGIConfig: 'BetterGI',
  MaaFWConfig: 'MFW',
  M9AConfig: 'M9A',
  MSSConfig: 'MSS',
  HSRConfig: 'HSR',
}

const MAA_ERROR_KEYS = {
  'no-installation': 'core.misc.maaIssueReportNoInstallation',
  'no-files': 'core.misc.maaIssueReportNoFiles',
  'export-failed': 'core.misc.maaIssueReportFailed',
} as const

interface ReportTarget {
  scriptConfigType: string
  projectLabel?: string | null
}

function getSpecialtyReportLabel(target: ReportTarget): string | undefined {
  if (target.scriptConfigType === 'MaaFWConfig' && target.projectLabel?.trim())
    return target.projectLabel.trim()
  if (Object.prototype.hasOwnProperty.call(REPORT_LABELS, target.scriptConfigType))
    return REPORT_LABELS[target.scriptConfigType]
}

const exportingScriptId = ref<string | null>(null)

export function useSpecialtyIssueReport(logger: ReportLogger, hasMaaEnd: ComputedRef<boolean>) {
  const { exportIssueReport } = useIssueReport(logger)
  const { data: maaEndAvailable } = useQuery({
    queryKey: ['diagnostics', 'maaend-issue-report'],
    enabled: hasMaaEnd,
    queryFn: async () => (await window.electronAPI?.hasMaaEndIssueReport?.()) === true,
  })
  const reportLabel = (target: ReportTarget) =>
    target.scriptConfigType === 'MaaEndConfig' && !maaEndAvailable.value
      ? undefined
      : getSpecialtyReportLabel(target)

  const exportSpecialtyIssueReport = async (scriptId: string, target: ReportTarget) => {
    const label = getSpecialtyReportLabel(target)
    if (!label || exportingScriptId.value) return
    exportingScriptId.value = scriptId
    try {
      await exportIssueReport({
        label,
        fallbackName: `${REPORT_LABELS[target.scriptConfigType]}-logs-*.zip`,
        exportFn: async () => {
          const result = await window.electronAPI?.exportSpecialtyIssueReport?.(scriptId, {
            title: t('core.comp.exportSpecialtyIssueReport', { label }),
            zipFilterName: t('core.misc.zipArchive'),
          })
          if (!result || result.error === '用户取消') return result
          if (result.errorCode === 'no-script')
            return { ...result, error: t('core.scripts.toast.scriptNotFound') }
          if (result.errorCode === 'maaend-rules-unavailable')
            return { ...result, error: t('core.misc.maaendIssueReportRulesUnavailable') }
          if (!result.success) {
            const error =
              target.scriptConfigType === 'MaaConfig' &&
              result.errorCode !== 'unsupported-specialty'
                ? t(MAA_ERROR_KEYS[result.errorCode ?? 'export-failed'])
                : result.error
            return { ...result, error }
          }
          if (target.scriptConfigType === 'MaaConfig')
            return {
              ...result,
              message: t(
                result.incompleteCount
                  ? 'core.misc.maaIssueReportIncomplete'
                  : 'core.misc.maaIssueReportSuccess',
                { count: result.collectedCount, incompleteCount: result.incompleteCount }
              ),
            }
          if (target.scriptConfigType === 'MaaEndConfig')
            return { ...result, message: t('core.misc.maaendLogFoldersOpened') }
          return result
        },
      })
    } finally {
      exportingScriptId.value = null
    }
  }

  return { exportingScriptId: readonly(exportingScriptId), exportSpecialtyIssueReport, reportLabel }
}
