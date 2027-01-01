import { expect, test } from './general-fixture'
const backend = `http://127.0.0.1:${process.env.AUTO_MAS_E2E_BACKEND_PORT ?? 36174}`

test.describe('@general-weekly', () => {
  test('persists rotation independently for one account', async ({ app, page }) => {
    const post = async (path: string, data: unknown) => {
      const response = await page.request.post(`${backend}${path}`, { data })
      const body = await response.json()
      expect(body.code).toBe(200)
      return body
    }
    const script = await post('/api/scripts/add', { type: 'General' })
    try {
      await post('/api/scripts/update', {
        scriptId: script.scriptId,
        data: { info: { name: 'Shared script' } },
      })
      const user = await post('/api/scripts/user/add', { scriptId: script.scriptId })
      const other = await post('/api/scripts/user/add', { scriptId: script.scriptId })
      const edit = (id: string) =>
        app.goto('/scripts/' + script.scriptId + '/users/' + id + '/edit/plugin/General')
      await edit(user.userId)
      const modes = page.locator('.rotation-mode .ant-radio-button-wrapper')
      const days = page.locator('.weekdays button')
      await expect(modes.first()).toHaveClass(/checked/)
      await modes.last().click()
      await days.nth(2).click()
      await expect(days.nth(2)).toHaveAttribute('aria-pressed', 'true')
      await page.reload()
      await expect(days.nth(2)).toHaveAttribute('aria-pressed', 'true')
      await app.evidence('general-weekly-account')
      await edit(other.userId)
      await expect(modes.first()).toHaveClass(/checked/)
      await expect(days).toHaveCount(0)
      await edit(user.userId)
      await modes.first().click()
      await expect(days).toHaveCount(0)
      await page.reload()
      await expect(modes.first()).toHaveClass(/checked/)
    } finally {
      await app.goto('/scripts')
      await post('/api/scripts/delete', { scriptId: script.scriptId })
    }
  })
})
