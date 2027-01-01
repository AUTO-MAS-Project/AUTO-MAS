import { expect, test } from './fixtures'
import { access } from 'node:fs/promises'
import path from 'node:path'

const backendUrl = `http://127.0.0.1:${process.env.AUTO_MAS_E2E_BACKEND_PORT ?? '36174'}`
const dataRoot = process.env.AUTO_MAS_E2E_DATA_ROOT
const inPlace = process.env.AUTO_MAS_E2E_IN_PLACE === '1'

test.describe('@init backend cold start', () => {
  test('reaches background ready with the local configuration', async ({ app, page }, testInfo) => {
    const startedAt = performance.now()
    await app.goto('/home')

    let health: Record<string, unknown> = {}
    await expect
      .poll(
        async () => {
          const response = await page.request.get(`${backendUrl}/api/core/health`)
          if (!response.ok()) return 'unavailable'
          health = (await response.json()) as Record<string, unknown>
          return health.backgroundStatus
        },
        { timeout: 60_000, intervals: [250, 500, 1000, 2000] }
      )
      .toBe('ready')

    expect(health.ready).toBe(true)
    expect(health.backgroundError).toBeNull()
    const warnings = Array.isArray(health.backgroundWarnings)
      ? health.backgroundWarnings.map(String)
      : []
    const toolsResponse = await page.request.get(`${backendUrl}/api/tool_config/list`)
    expect(toolsResponse.ok()).toBe(true)
    const tools = (await toolsResponse.json()) as {
      code?: number
      data: { toolType: string }[]
    }
    expect(tools.code).toBe(200)
    expect(Array.isArray(tools.data)).toBe(true)

    expect(dataRoot).toBeTruthy()
    if (!inPlace) {
      // 工具已插件化，隔离环境冷启动不应再初始化旧版 PC 工具或写入 MAA 配置。
      expect(warnings.some(warning => warning.startsWith('明日方舟 PC 工具初始化'))).toBe(false)
      await expect
        .poll(
          async () => {
            try {
              await access(path.join(dataRoot!, 'config', 'maa_option.json'))
              return true
            } catch {
              return false
            }
          },
          { timeout: 5_000 }
        )
        .toBe(false)
    }

    await testInfo.attach('backend-startup.json', {
      body: Buffer.from(
        JSON.stringify(
          {
            elapsedMs: Math.round(performance.now() - startedAt),
            ready: health.ready,
            backgroundStatus: health.backgroundStatus,
            backgroundWarnings: warnings,
            toolTypes: tools.data.map(tool => tool.toolType),
            maaOptionCreated: inPlace ? 'not-checked' : false,
          },
          null,
          2
        )
      ),
      contentType: 'application/json',
    })
  })
})
