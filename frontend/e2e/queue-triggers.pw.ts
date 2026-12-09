import { expect, test } from './fixtures'

test.describe('@queue persistence', () => {
  test('keeps cycle and schedule settings independent after reload', async ({ app, page }) => {
    const backend = `http://127.0.0.1:${process.env.AUTO_MAS_E2E_BACKEND_PORT ?? '36174'}`
    const post = async (path: string, data: object = {}) => {
      const response = await page.request.post(`${backend}${path}`, { data })
      const body = await response.json()
      expect(body.code).toBe(200)
      return body
    }
    const { queueId } = await post('/api/queue/add')
    try {
      await post('/api/queue/update', {
        queueId,
        data: { Info: { Name: 'Independent triggers', TimeEnabled: true } },
      })
      const { timeSetId } = await post('/api/queue/time/add', { queueId })
      await post('/api/queue/time/update', {
        queueId,
        timeSetId,
        data: { Info: { Enabled: false } },
      })
      await app.goto('/queue')
      await page.getByRole('button', { name: 'Independent triggers', exact: true }).click()

      const save = async (edit: () => Promise<void>) => {
        const [response] = await Promise.all([
          page.waitForResponse(
            response =>
              response.url().endsWith('/api/queue/update') && response.request().method() === 'POST'
          ),
          edit(),
        ])
        expect((await response.json()).code).toBe(200)
      }

      const trigger = (name: string) =>
        page.locator('.queue-trigger-settings .ant-form-item').filter({ hasText: name })
      const startup = trigger('Run at startup').locator('.ant-select-selector')
      await startup.click()
      await save(() => page.getByText('Run every time', { exact: true }).click())

      const timed = trigger('Run on schedule').getByRole('button')
      const cycle = trigger('Cycle trigger').getByRole('button')
      const schedule = page.locator('.time-set-card')
      const cycleSettings = page.locator('.queue-cycle-settings')
      const interval = cycleSettings.getByRole('spinbutton')
      await save(() => cycle.click())
      await interval.fill('90')
      await save(() => interval.press('Tab'))
      await save(() => cycle.click())
      await expect(cycleSettings).toBeHidden()
      await expect(schedule).toBeVisible()
      await save(() => cycle.click())
      await expect(interval).toHaveValue('90')

      // 手动指定下次运行：写入 NextRunAtOverride，「恢复自动」随之出现。
      const nextRunInput = cycleSettings
        .locator('.ant-form-item')
        .filter({ hasText: 'Next run' })
        .getByRole('textbox')
      const [nextRunResponse] = await Promise.all([
        page.waitForResponse(
          response =>
            response.url().endsWith('/api/queue/update') &&
            typeof response.request().postDataJSON()?.data?.Cycle?.NextRunAtOverride === 'string'
        ),
        (async () => {
          await nextRunInput.click()
          await nextRunInput.fill('2030-06-01 12:00')
          await nextRunInput.press('Enter')
        })(),
      ])
      expect((await nextRunResponse.json()).code).toBe(200)
      const followInterval = page.getByRole('button', { name: 'Back to auto', exact: true })
      await expect(followInterval).toBeVisible()

      await page.reload()
      await page.getByRole('button', { name: 'Independent triggers', exact: true }).click()
      await expect(nextRunInput).toHaveValue('2030-06-01 12:00')

      // 恢复自动：清空手动值，回到按间隔推算。
      const [followResponse] = await Promise.all([
        page.waitForResponse(
          response =>
            response.url().endsWith('/api/queue/update') &&
            response.request().postDataJSON()?.data?.Cycle?.NextRunAtOverride === null
        ),
        followInterval.click(),
      ])
      expect((await followResponse.json()).code).toBe(200)
      await expect(followInterval).toHaveCount(0)
      // 手动值已清空：选择器留空，推算时间只作为占位提示。
      await expect(nextRunInput).toHaveValue('')

      const reset = page.getByRole('button', { name: 'Reset', exact: true })
      const [resetResponse] = await Promise.all([
        page.waitForResponse(
          response =>
            response.url().endsWith('/api/queue/update') &&
            response.request().postDataJSON()?.data?.Cycle?.ResetTimer === true
        ),
        reset.click(),
      ])
      expect((await resetResponse.json()).code).toBe(200)

      await save(() => timed.click())
      await page.reload()
      await page.getByRole('button', { name: 'Independent triggers', exact: true }).click()
      await expect(trigger('Run at startup')).toContainText('Run every time')
      await expect(schedule).toBeHidden()
      await expect(interval).toHaveValue('90')
      await save(() => timed.click())
      await expect(schedule.locator('.setting-toggle-button').first()).toHaveAttribute(
        'aria-pressed',
        'false'
      )
    } finally {
      await post('/api/queue/delete', { queueId })
    }
  })
})
