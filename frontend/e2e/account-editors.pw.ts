import { expect, test } from './fixtures'

const backend = `http://127.0.0.1:${process.env.AUTO_MAS_E2E_BACKEND_PORT ?? 36174}`
const adapters = [
  ['SRC', 'src'],
  ['General', 'general'],
  ['Whimbox', 'whimbox'],
]

test.describe('@account-editors', () => {
  for (const [type, segment] of adapters) {
    test(`${type} persists shared account fields`, async ({ app, page }) => {
      const post = async (path: string, data: unknown) => {
        const response = await page.request.post(`${backend}${path}`, { data })
        const body = await response.json()
        expect(body.code).toBe(200)
        return body
      }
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
