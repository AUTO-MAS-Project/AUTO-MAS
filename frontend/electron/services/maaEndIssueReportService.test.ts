import { createServer } from 'node:http'
import { expect, it, vi } from 'vite-plus/test'
import { hasMaaEndIssueReport, openMaaEndLogBundles } from './maaEndIssueReportService'

it('静态规则不可用时打开旧分卷，打包错误不会重试', async () => {
  const currentRoute = '/api/plugin/issue-report-bundles/maaend'
  const legacyRoute = '/api/scripts/maaend/log-bundle'
  const archive = 'C:/fixture/maaend/project-logs-20261129-220000'
  const requests: string[] = []
  let ruleAvailable = false
  let legacyAvailable = true
  const server = createServer((request, response) => {
    requests.push(request.url ?? '')
    response.setHeader('Content-Type', 'application/json')
    if (request.url === currentRoute) {
      if (!ruleAvailable) {
        response.statusCode = 404
        return response.end('{}')
      }
      return response.end(JSON.stringify({ code: 500, message: '无法保存分卷' }))
    }
    if (request.method === 'GET' && request.url === legacyRoute) {
      response.statusCode = 405
      response.setHeader('Allow', legacyAvailable ? 'POST' : 'OPTIONS')
      return response.end('{}')
    }
    if (!legacyAvailable || request.url !== legacyRoute) {
      response.statusCode = 404
      return response.end('{}')
    }
    return response.end(
      JSON.stringify({
        code: 200,
        directories: [archive],
        needsDirectory: false,
        incompleteCount: 0,
      })
    )
  })
  await new Promise<void>(resolve => server.listen(0, '127.0.0.1', resolve))
  try {
    const address = server.address()
    if (!address || typeof address === 'string') throw new Error('测试服务器未监听')
    const endpoint = `http://127.0.0.1:${address.port}`
    const actions = {
      selectDirectory: vi.fn(async () => null),
      openDirectory: vi.fn(async () => ''),
    }
    await expect(hasMaaEndIssueReport(endpoint)).resolves.toBe(true)
    requests.length = 0
    const result = await openMaaEndLogBundles(endpoint, actions)
    expect(result).toMatchObject({ success: true, directoryPaths: [archive] })
    expect(actions.openDirectory).toHaveBeenCalledExactlyOnceWith(archive)
    expect(actions.selectDirectory).not.toHaveBeenCalled()
    expect(requests).toEqual([currentRoute, legacyRoute])

    requests.length = 0
    legacyAvailable = false
    await expect(hasMaaEndIssueReport(endpoint)).resolves.toBe(false)
    requests.length = 0
    actions.openDirectory.mockClear()
    await expect(openMaaEndLogBundles(endpoint, actions)).resolves.toEqual({
      success: false,
      errorCode: 'maaend-rules-unavailable',
    })
    expect(requests).toEqual([currentRoute, legacyRoute])
    expect(actions.openDirectory).not.toHaveBeenCalled()
    expect(actions.selectDirectory).not.toHaveBeenCalled()

    requests.length = 0
    ruleAvailable = true
    await expect(openMaaEndLogBundles(endpoint, actions)).rejects.toThrow('无法保存分卷')
    expect(requests).toEqual([currentRoute])
  } finally {
    server.close()
  }
})
