import { readonly, ref } from 'vue'
import { useQuery } from '@tanstack/vue-query'
import { useIssueReport, type ReportLogger } from '@/core/services/useIssueReport'
import { translate as t } from '@/core/i18n'

interface ReportTarget {
  scriptConfigType: string
  projectLabel?: string | null
}

const exportingScriptId = ref<string | null>(null)

export function useSpecialtyIssueReport(logger: ReportLogger) {
  const { exportIssueReport } = useIssueReport(logger)
  const { data: options } = useQuery({
    queryKey: ['plugins', 'registry', 'issue-report-options'],
    queryFn: async () => (await window.electronAPI?.specialtyIssueReportOptions?.()) ?? {},
    staleTime: 2_000,
  })

  const reportLabel = (target: ReportTarget) => {
    const option = options.value?.[target.scriptConfigType]
    return option?.scope === 'project'
      ? target.projectLabel?.trim() || option.displayName
      : option?.displayName
  }

  const exportSpecialtyIssueReport = async (scriptId: string, target: ReportTarget) => {
    const label = reportLabel(target)
    const option = options.value?.[target.scriptConfigType]
    if (!label || !option || exportingScriptId.value) return
    exportingScriptId.value = scriptId
    try {
      await exportIssueReport({
        label,
        fallbackName: `${option.displayName}-logs-*.zip`,
        exportFn: async () => {
          const result = await window.electronAPI?.exportSpecialtyIssueReport?.(scriptId, {
            title: t('core.comp.exportSpecialtyIssueReport', { label }),
            zipFilterName: t('core.misc.zipArchive'),
          })
          if (!result || result.error === '用户取消') return result
          if (result.errorCode === 'no-script')
            return { ...result, error: t('core.scripts.toast.scriptNotFound') }
          if (
            result.errorCode === 'unsupported-specialty' ||
            result.errorCode === 'segmented-rules-unavailable'
          )
            return { ...result, error: t('core.misc.specialtyIssueReportRulesUnavailable') }
          if (result.errorCode === 'no-installation')
            return { ...result, error: t('core.misc.specialtyIssueReportNoInstallation') }
          if (result.errorCode === 'no-files')
            return { ...result, error: t('core.misc.specialtyIssueReportNoFiles') }
          if (result.success && result.volumes && result.volumes.length > 1)
            return {
              ...result,
              message: t(
                result.incompleteCount
                  ? 'core.misc.specialtyIssueReportSplitIncomplete'
                  : 'core.misc.specialtyIssueReportSplit',
                { label, count: result.volumes.length, incompleteCount: result.incompleteCount }
              ),
            }
          if (option.segmented && result.success)
            return { ...result, message: t('core.misc.specialtyLogFoldersOpened', { label }) }
          if (result.success && result.collectedCount !== undefined)
            return {
              ...result,
              message: t(
                result.incompleteCount
                  ? 'core.misc.specialtyIssueReportIncomplete'
                  : 'core.misc.specialtyIssueReportSuccess',
                { label, count: result.collectedCount, incompleteCount: result.incompleteCount }
              ),
            }
          return result
        },
      })
    } finally {
      exportingScriptId.value = null
    }
  }

  return { exportingScriptId: readonly(exportingScriptId), exportSpecialtyIssueReport, reportLabel }
}
