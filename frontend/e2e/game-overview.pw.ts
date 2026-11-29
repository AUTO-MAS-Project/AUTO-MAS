import { expect, test } from './fixtures'
import type { GameOverviewApi, OverviewTarget } from '../electron/services/gameOverviewProtocol'

test('@game-overview each visible target owns its preview lifetime', async ({ app, page }) => {
  test.skip(
    !process.env.AUTO_MAS_E2E_OVERVIEW_WHEEL ||
      process.env.AUTO_MAS_E2E_IN_PLACE === '1' ||
      process.env.AUTO_MAS_E2E_REAL === '1',
    'Requires the optional overview wheel and an isolated profile'
  )
  const backend = 'http://127.0.0.1:' + (process.env.AUTO_MAS_E2E_BACKEND_PORT ?? '36174')
  const post = async (path: string, data: object) => {
    const response = await page.request.post(backend + path, { data })
    expect(response.ok()).toBe(true)
    const body = await response.json()
    expect(body.code, body.message).toBe(200)
    return body.data
  }
  await app.goto('/tools')
  const records = await post('/api/plugin_registry/get', {})
  const record = Object.values(records).find(
    (row): row is { uid: string; info: { state: string } } =>
      (row as { info?: { plugin_name?: string } }).info?.plugin_name === 'running_overview'
  )
  expect(record?.info.state).toBe('disabled')
  const command = async (field: 'enable' | 'disable') => {
    const taskId = await post('/api/config/triggers/write', {
      configUid: record!.uid,
      group: 'info',
      field,
      value: true,
    })
    await expect
      .poll(async () => (await post('/api/config/triggers/result', { taskId })).state)
      .toBe('succeeded')
  }
  await page.evaluate(() => {
    const counters = { desktop: 0, device: 0 }
    const desktop: OverviewTarget = { kind: 'desktop', sessionId: 2 }
    const device: OverviewTarget = {
      kind: 'device',
      gameId: '00000000-0000-4000-8000-000000000001',
      deviceId: '00000000-0000-4000-8000-000000000002',
      installation: 'LDPlayer',
      name: 'Test device',
      preview: true,
    }
    let desktopId: number | null = desktop.sessionId
    let changed: ((reason: 'desktop' | 'visibility') => void) | undefined
    const api: GameOverviewApi = {
      targets: async () => ({ devices: [device], desktopId, available: true }),
      watch(target, update) {
        counters[target.kind]++
        const canvas = document.createElement('canvas')
        const ctx = canvas.getContext('2d')!
        ctx.fillStyle = target.kind === 'desktop' ? '#335577' : '#556633'
        ctx.fillRect(0, 0, canvas.width, canvas.height)
        update(canvas.toDataURL('image/jpeg').split(',')[1]!)
        return () => {
          counters[target.kind]--
        }
      },
      onChanged(fn) {
        changed = fn
        return () => {
          changed = undefined
        }
      },
      showDesktop() {},
    }
    Object.defineProperty(window, 'electronAPI', {
      configurable: true,
      value: { ...window.electronAPI, gameOverview: api },
    })
    Object.assign(window, {
      overviewCounts: counters,
      disconnectOverview: () => {
        desktopId = null
        changed?.('desktop')
      },
    })
  })
  const counts = () =>
    page.evaluate(
      () => Reflect.get(window, 'overviewCounts') as { desktop: number; device: number }
    )
  const management = page.getByRole('tab', { name: 'MCP service', exact: true })
  const overview = page.getByRole('tab', { name: 'Running overview', exact: true })
  const panel = page.frameLocator('iframe[title="running_overview"]')
  await expect(management).toHaveAttribute('aria-selected', 'true')
  await expect(overview).toHaveCount(0)
  await command('enable')
  try {
    await expect(overview).toBeVisible()
    await expect.poll(counts).toEqual({ desktop: 0, device: 0 })
    await overview.click()
    await expect(panel.getByRole('img', { name: 'Desktop Session', exact: true })).toBeVisible()
    await expect(
      panel.getByRole('img', { name: 'LDPlayer · Test device', exact: true })
    ).toBeVisible()
    await expect.poll(counts).toEqual({ desktop: 1, device: 1 })
    await app.evidence('tools-running-overview')
    await panel.locator('summary').click()
    await panel.getByRole('checkbox', { name: 'LDPlayer · Test device' }).uncheck()
    await expect(panel.locator('fieldset')).toBeEnabled()
    await expect.poll(counts).toEqual({ desktop: 1, device: 0 })
    await management.click()
    await expect.poll(counts).toEqual({ desktop: 0, device: 0 })
    await overview.click()
    await expect.poll(counts).toEqual({ desktop: 1, device: 0 })
    await page.evaluate(() => Reflect.get(window, 'disconnectOverview')())
    await expect(panel.getByRole('img', { name: 'Desktop Session' })).toHaveCount(0)
    await panel.locator('summary').click()
    await panel.getByRole('checkbox', { name: 'LDPlayer · Test device' }).check()
    await expect.poll(counts).toEqual({ desktop: 0, device: 1 })
  } finally {
    await command('disable')
  }
  await expect(overview).toHaveCount(0)
  await expect(management).toHaveAttribute('aria-selected', 'true')
  await expect.poll(counts).toEqual({ desktop: 0, device: 0 })
})
