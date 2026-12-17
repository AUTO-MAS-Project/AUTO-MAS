import { desktopSessionControlToken } from './desktopSessionControl'

interface LogBundleResponse {
  code: number
  message: string
  directories: string[]
  needsDirectory: boolean
  incompleteCount: number
}

interface LogBundleActions {
  selectDirectory: () => Promise<string | null>
  openDirectory: (directory: string) => Promise<string>
}

/** 已有的分卷可直接打开，其余安装在用户选定目录后打包。 */
export async function openSegmentedIssueReport(
  apiEndpoint: string,
  scriptId: string,
  actions: LogBundleActions
) {
  const rulesUnavailable = { success: false, errorCode: 'segmented-rules-unavailable' } as const
  const resolve = async (outputDirectory?: string): Promise<LogBundleResponse | null> => {
    const response = await fetch(`${apiEndpoint}/api/plugin/issue-report-bundles`, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        'X-Mas-Desktop-Session': desktopSessionControlToken,
      },
      body: JSON.stringify({ scriptId, outputDirectory }),
    })
    if (response.status === 404) return null
    if (!response.ok) throw new Error(`分卷问题包请求失败: ${response.status}`)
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
