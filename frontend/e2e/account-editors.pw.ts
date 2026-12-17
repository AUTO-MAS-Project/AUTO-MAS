import type { Page } from '@playwright/test'
import { expect, test } from './fixtures'

const backend = `http://127.0.0.1:${process.env.AUTO_MAS_E2E_BACKEND_PORT ?? 36174}`
const adapters = [
  ['General', 'general'],
  ['Whimbox', 'whimbox'],
]

const postTo = (page: Page) => async (path: string, data: unknown) => {
  const response = await page.request.post(`${backend}${path}`, { data })
  const body = await response.json()
  expect(body.code).toBe(200)
  return body
}

test.describe('@account-editors', () => {
  test('SRC plugin persists account fields without logging the password', async ({ app, page }) => {
    const post = postTo(page)
    const { scriptId } = await post('/api/scripts/add', { type: 'SRC' })
    try {
      const { userId } = await post('/api/scripts/user/add', { scriptId })
      const target = { scriptId, userId }
      await post('/api/scripts/user/update', {
        ...target,
        data: { info: { enabled: true, remained_day: 7, notes: 'Temporary account note' } },
      })
      const saved = async () => (await post('/api/scripts/user/get', target)).data[userId].info
      await app.goto(`/scripts/${scriptId}/users/${userId}/edit/plugin/SRC`)
      const fields = page.locator('.account-info-preset')
      const name = fields.locator('[aria-label="Account name"] input')
      const enabled = page.getByRole('button', { name: 'Enabled', exact: true })
      const days = fields.getByRole('spinbutton', { name: 'Days left' })
      const notes = fields.locator('textarea')
      const savedStatus = page.getByRole('status').filter({ hasText: 'Saved' })
      await name.fill('SRC account')
      await name.blur()
      await expect.poll(async () => (await saved()).name).toBe('SRC account')
      await expect(savedStatus).toBeVisible()
      await enabled.click()
      await expect.poll(async () => (await saved()).enabled).toBe(false)
      await expect(savedStatus).toBeVisible()
      await days.click()
      await days.press('ControlOrMeta+a')
      await days.pressSequentially('-1')
      await days.press('Tab')
      await expect.poll(async () => (await saved()).remained_day).toBe(-1)
      await expect(savedStatus).toBeVisible()
      await notes.clear()
      await notes.blur()
      await expect.poll(async () => (await saved()).notes).toBe('')
      await expect(savedStatus).toBeVisible()

      // 以插件保存后的真实回读为准，不能等待旧编辑页的成功日志。
      const password = 'synthetic password for log regression'
      let loggedPassword = false
      page.on('console', message => {
        loggedPassword ||= message.text().includes(password)
      })
      const passwordField = fields.locator('input[type="password"]')
      await passwordField.fill(password)
      await passwordField.blur()
      await expect.poll(async () => (await saved()).password === password).toBe(true)
      await expect(savedStatus).toBeVisible()
      await page.reload()
      await expect(passwordField).toHaveValue(password)
      await expect(name).toHaveValue('SRC account')
      await expect(enabled).toHaveAttribute('aria-pressed', 'false')
      await expect(days).toHaveValue('-1')
      await expect(notes).toHaveValue('')
      expect(loggedPassword, '保存或回读账号密码时，前端日志不应包含输入值').toBe(false)
    } finally {
      await app.goto('/scripts')
      await post('/api/scripts/delete', { scriptId })
    }
  })

  for (const [type, segment] of adapters) {
    test(`${type} persists shared account fields`, async ({ app, page }) => {
      const post = postTo(page)
      const { scriptId } = await post('/api/scripts/add', { type })
      try {
        const { userId } = await post('/api/scripts/user/add', { scriptId })
        const target = { scriptId, userId }
        await post('/api/scripts/user/update', {
          ...target,
          data: { Info: { Status: true, RemainedDay: 7, Notes: 'Temporary account note' } },
        })
        const saved = async () => (await post('/api/scripts/user/get', target)).data[userId].Info
        await app.goto(`/scripts/${scriptId}/users/${userId}/edit/${segment}`)
        const fields = page.locator('.user-basic-info-fields')
        const name = fields.getByRole('textbox', { name: /Account name/ })
        const accountName = `${type} account`
        await name.fill(accountName)
        await name.blur()
        await expect.poll(async () => (await saved()).Name).toBe(accountName)
        await fields.getByText('Enabled', { exact: true }).last().click()
        await page
          .locator('.ant-select-dropdown:visible')
          .getByText('Disabled', { exact: true })
          .click()
        await expect.poll(async () => (await saved()).Status).toBe(false)
        const days = fields.getByRole('spinbutton')
        await days.fill('-1')
        await days.blur()
        await expect.poll(async () => (await saved()).RemainedDay).toBe(-1)
        const notes = fields.getByPlaceholder('Enter a note')
        await notes.clear()
        await notes.blur()
        await expect.poll(async () => (await saved()).Notes).toBe('')
        await page.reload()
        await expect(name).toHaveValue(accountName)
        await expect(fields.getByText('Disabled', { exact: true })).toBeVisible()
        await expect(days).toHaveValue('-1')
        await expect(notes).toHaveValue('')
      } finally {
        await app.goto('/scripts')
        await post('/api/scripts/delete', { scriptId })
      }
    })
  }
})
