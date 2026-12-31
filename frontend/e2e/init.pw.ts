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
    expect(dataRoot).toBeTruthy()
    const seeded = !inPlace && process.env.AUTO_MAS_E2E_REAL !== '1'
    if (seeded) {
      // 必须由另一个进程中的后端实际加载种子，只有注册表中持久化的启用意图还不够。
      const response = await page.request.post(`${backendUrl}/api/plugin_registry/get`, {
        data: {},
      })
      expect(response.ok()).toBe(true)
      const registry = (await response.json()) as {
        code: number
        data: Record<string, { info: { plugin_name: string; state: string } }>
      }
      expect(registry.code).toBe(200)
      const enabled = Object.values(registry.data)
        .filter(({ info }) => info.state === 'enabled')
        .map(({ info }) => info.plugin_name)
      expect(enabled).toEqual(
        expect.arrayContaining(['maa_adapter', 'src_adapter', 'okww_adapter'])
      )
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
            maaOptionCreated: seeded ? false : 'not-checked',
          },
          null,
          2
        )
      ),
      contentType: 'application/json',
    })
  })
})
