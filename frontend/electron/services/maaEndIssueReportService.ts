import { desktopSessionControlToken } from './desktopSessionControl'
import { fetchIssueReportDeclaration } from './issueReportRules'

// Electron 独立编译，不能依赖 renderer 生成客户端的运行时模块。
interface LogBundleResponse {
  code: number
  message: string
  directories: string[]
  needsDirectory: boolean
  incompleteCount: number
}

const LEGACY_LOG_BUNDLE_PATH = '/api/scripts/maaend/log-bundle'

export async function hasMaaEndIssueReport(apiEndpoint: string): Promise<boolean> {
  const rule = await fetchIssueReportDeclaration(apiEndpoint, 'maaend_adapter', {
    configType: 'MaaEndConfig',
    archivePrefix: 'maaend',
  }).catch(() => undefined)
  if (rule?.segmentedArchive) return true

  // 旧宿主的导出接口只收 POST。确认该方法存在，不运行导出。
  const legacy = await fetch(`${apiEndpoint}${LEGACY_LOG_BUNDLE_PATH}`, {
    signal: AbortSignal.timeout(3000),
  }).catch(() => undefined)
  return (
    legacy?.status === 405 && (legacy.headers.get('allow')?.split(/,\s*/).includes('POST') ?? false)
  )
}

interface LogBundleActions {
  selectDirectory: () => Promise<string | null>
  openDirectory: (directory: string) => Promise<string>
}

/** 自动保存已有结果时直接打开；其余安装通过同一后端导出器保存。 */
export async function openMaaEndLogBundles(apiEndpoint: string, actions: LogBundleActions) {
  const rulesUnavailable = { success: false, errorCode: 'maaend-rules-unavailable' } as const
  let useLegacyRoute = false
  let ruleUnavailable = false
  const resolve = async (outputDirectory?: string): Promise<LogBundleResponse | null> => {
    const body = JSON.stringify({ outputDirectory })
    let response: Response | undefined
    if (!useLegacyRoute) {
      response = await fetch(`${apiEndpoint}/api/plugin/issue-report-bundles/maaend`, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          'X-Mas-Desktop-Session': desktopSessionControlToken,
        },
        body,
      })
      ruleUnavailable = response.status === 404
      useLegacyRoute = ruleUnavailable || response.status === 403
    }
    if (useLegacyRoute) {
      response = await fetch(`${apiEndpoint}${LEGACY_LOG_BUNDLE_PATH}`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body,
      })
    }
    if (ruleUnavailable && (response?.status === 404 || response?.status === 405)) return null
    if (!response) throw new Error('未能读取 MaaEnd 日志包')
    if (!response.ok) throw new Error(`MaaEnd 日志请求失败: ${response.status}`)
    const result: LogBundleResponse = await response.json()
    if (result.code !== 200) throw new Error(result.message)
    return result
  }

  let result = await resolve()
  if (!result) return rulesUnavailable
  const reusedArchive = (result.directories?.length ?? 0) > 0
  if (result.needsDirectory) {
    const directory = await actions.selectDirectory()
    if (!directory) return { success: false, error: '用户取消' }
    result = await resolve(directory)
    if (!result) return rulesUnavailable
  }
  for (const directory of result.directories ?? []) {
    const error = await actions.openDirectory(directory)
    if (error) throw new Error(error)
  }
  return {
    success: true,
    directoryPaths: result.directories,
    incompleteCount: result.incompleteCount || (reusedArchive ? undefined : 0),
  }
}
