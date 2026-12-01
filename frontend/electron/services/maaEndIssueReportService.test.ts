import { createServer } from 'node:http'
import { expect, it, vi } from 'vite-plus/test'
import { openSegmentedIssueReport } from './maaEndIssueReportService'

it('先查已有分卷，仅在需要时选择保存目录并以同一个托管重试', async () => {
  const scriptId = '49d13f2d-9a86-401b-95df-34076245bd7c'
  const outputDirectory = 'C:/fixture/output'
  const archive = outputDirectory + '/project-logs-20261129-220000'
  const selections: unknown[] = []
  const server = createServer(async (request, response) => {
    if (request.method !== 'POST' || request.url !== '/api/plugin/issue-report-bundles') {
      response.statusCode = 404
      return response.end()
    }
    const chunks: Buffer[] = []
    for await (const chunk of request) chunks.push(chunk)
    const selection = JSON.parse(Buffer.concat(chunks).toString('utf-8'))
    selections.push(selection)
    response.setHeader('Content-Type', 'application/json')
    return response.end(
      JSON.stringify({
        code: 200,
        directories: selection.outputDirectory ? [archive] : [],
        needsDirectory: !selection.outputDirectory,
        incompleteCount: 0,
      })
    )
  })
  await new Promise<void>(resolve => server.listen(0, '127.0.0.1', resolve))
  try {
    const address = server.address()
    if (!address || typeof address === 'string') throw new Error('测试服务器未监听')
    const actions = {
      selectDirectory: vi.fn(async () => outputDirectory),
      openDirectory: vi.fn(async () => ''),
    }
    const result = await openSegmentedIssueReport(
      `http://127.0.0.1:${address.port}`,
      scriptId,
      actions
    )
    expect(result).toMatchObject({ success: true, directoryPaths: [archive] })
    expect(actions.openDirectory).toHaveBeenCalledExactlyOnceWith(archive)
    expect(selections).toEqual([{ scriptId }, { scriptId, outputDirectory }])
  } finally {
    server.close()
  }
})
