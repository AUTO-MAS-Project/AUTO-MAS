import { translate as t } from '@/platform/i18n'
import { useIssueReport } from './useIssueReport'
import type { ReportLogger } from './useIssueReport'

export function useMaaEndIssueReport(logger: ReportLogger) {
  const { exporting, exportIssueReport } = useIssueReport(logger)
  const exportMaaEndIssueReport = () =>
    exportIssueReport({
      label: 'MaaEnd',
      fallbackName: 'MaaEnd-logs-*.zip',
      exportFn: async () => {
        const result = await window.electronAPI?.exportSpecialtyIssueReport?.({
          configType: 'MaaEndConfig',
        })
        if (
          result?.errorCode === 'unsupported-specialty' ||
          result?.errorCode === 'segmented-rules-unavailable'
        )
          return { ...result, error: t('core.misc.specialtyIssueReportRulesUnavailable') }
        return result?.success
          ? { ...result, message: t('core.misc.specialtyLogFoldersOpened', { label: 'MaaEnd' }) }
          : result
      },
    })
  return { exporting, exportMaaEndIssueReport }
}
