import { expect, test } from './fixtures'

test.describe('@queue boolean controls', () => {
  test('keeps button saves, disabled states, keyboard actions and error rollback', async ({
    app,
    page,
  }) => {
    const backend = `http://127.0.0.1:${process.env.AUTO_MAS_E2E_BACKEND_PORT ?? '36174'}`
    const post = async (url: string, data: unknown = {}) => {
      const response = await page.request.post(`${backend}${url}`, { data })
      const result = (await response.json()) as { code: number; queueId: string }
      expect(result.code).toBe(200)
      return result
    }
    const { queueId } = await post('/api/queue/add')
    try {
      await post('/api/queue/update', {
        queueId,
        data: { Info: { Name: 'Bool feedback', TimeEnabled: true, AfterAccomplishDelay: 7 } },
      })
      await post('/api/queue/time/add', { queueId })
      await post('/api/queue/update', { queueId, data: { Info: { TimeEnabled: false } } })
      await app.goto('/queue')
      await page.locator('.queue-button').filter({ hasText: 'Bool feedback' }).click()
      const timed = page
        .locator('.queue-trigger-settings .ant-form-item')
        .filter({ hasText: 'Run on schedule' })
        .getByRole('button')
      const status = page.locator('.time-set-card .setting-toggle-button').first()
      await expect(timed).toHaveAttribute('aria-pressed', 'false')
      await expect(page.locator('.time-set-card')).toHaveCount(0)
      await page.route('**/api/queue/update', async route => {
        if (route.request().method() === 'OPTIONS') return route.continue()
        await route.fulfill({
          status: 200,
          headers: { 'Access-Control-Allow-Origin': '*' },
          contentType: 'application/json',
          body: JSON.stringify({ code: 400, message: 'Rejected preview setting' }),
        })
      })
      await timed.click()
      await expect(page.locator('.ant-message-error')).toContainText('Rejected preview setting')
      await expect(timed).toHaveAttribute('aria-pressed', 'false')
      await expect(page.locator('.time-set-card')).toHaveCount(0)
      await page.unroute('**/api/queue/update')

      let release = () => {}
      const gate = new Promise<void>(resolve => {
        release = resolve
      })
      let requests = 0
      await page.route('**/api/queue/update', async route => {
        if (route.request().method() === 'OPTIONS') return route.continue()
        requests += 1
        await gate
        await route.continue()
      })
      await timed.click()
      await expect.poll(() => requests).toBe(1)
      await timed.dispatchEvent('click')
      expect(requests).toBe(1)
      release()
      await expect(status).toBeEnabled()
      expect(requests).toBe(1)
      await page.unroute('**/api/queue/update')
      await page.route('**/api/queue/time/update', async route => {
        if (route.request().method() === 'OPTIONS') return route.continue()
        await route.fulfill({
          status: 200,
          headers: { 'Access-Control-Allow-Origin': '*' },
          contentType: 'application/json',
          body: JSON.stringify({ code: 400, message: 'Rejected preview status' }),
        })
      })
      await status.click()
      await expect(
        page.locator('.ant-message-error').filter({ hasText: 'Rejected preview status' })
      ).toBeVisible()
      await expect(status).toHaveAttribute('aria-pressed', 'true')
      await page.unroute('**/api/queue/time/update')
      await status.focus()
      await status.press('Space')
      await expect(status).toHaveAttribute('aria-pressed', 'false')
      await page.reload()
      await page.locator('.queue-button').filter({ hasText: 'Bool feedback' }).click()
      await expect(status).toHaveAttribute('aria-pressed', 'false')
      await expect(page.locator('.after-action-delay input')).toHaveCount(0)
      await expect(page.locator('.queue-cycle-settings')).toHaveCount(0)
    } finally {
      await post('/api/queue/delete', { queueId })
    }
  })
})
