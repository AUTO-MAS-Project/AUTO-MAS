import { expect, test } from './fixtures'
import type { GameOverviewApi, OverviewTarget } from '../electron/services/gameOverviewProtocol'

test('@game-overview each visible target owns its preview lifetime', async ({ app, page }) => {
  await app.goto('/games')
  await page.evaluate(() => {
    const counters = { desktop: 0, device: 0 }
    const desktop: OverviewTarget = { kind: 'desktop', sessionId: 2 }
    const device: OverviewTarget = {
      kind: 'device',
      gameId: 'test-install',
      deviceId: 'one',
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
  const management = page.getByRole('tab', { name: 'Device management', exact: true })
  const overview = page.getByRole('tab', { name: 'Running overview', exact: true })
  await expect(management).toHaveAttribute('aria-selected', 'true')
  await expect.poll(counts).toEqual({ desktop: 0, device: 0 })
  await overview.click()
  await expect(page.getByRole('img', { name: 'Desktop Session', exact: true })).toBeVisible()
  await expect.poll(counts).toEqual({ desktop: 1, device: 1 })
  await app.evidence('running-overview')
  await page.getByRole('button', { name: 'Preview targets' }).click()
  await page.getByRole('checkbox', { name: 'LDPlayer · Test device' }).uncheck()
  await expect.poll(counts).toEqual({ desktop: 1, device: 0 })
  await management.click()
  await expect.poll(counts).toEqual({ desktop: 0, device: 0 })
  await overview.click()
  await expect.poll(counts).toEqual({ desktop: 1, device: 0 })
  await page.evaluate(() => Reflect.get(window, 'disconnectOverview')())
  await expect(page.getByRole('img', { name: 'Desktop Session' })).toHaveCount(0)
  await expect.poll(counts).toEqual({ desktop: 0, device: 0 })
})
