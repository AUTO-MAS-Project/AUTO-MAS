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
        const initial = { enabled: true, remained_day: 7, notes: 'Temporary account note' }
        await post('/api/scripts/user/update', { ...target, data: { info: initial } })
        const saved = async () => (await post('/api/scripts/user/get', target)).data[userId].info
        expect(await saved()).toMatchObject(initial)
        await app.goto(`/scripts/${scriptId}/users/${userId}/edit/${segment}`)
        const days = page.getByRole('spinbutton', { name: /^Days (left|remaining)$/ })
        const fields = page.locator('.ui-section-card').filter({ has: days })
        const name = fields.getByRole('textbox').first()
        const enabled = (pressed: boolean) =>
          fields.getByRole('button', { name: /^(Enabled|Enable account)$/, pressed })
        const notes = fields.locator('textarea')
        const saveDraft = async () => {
          await page.keyboard.press('Control+s')
          await expect(page.locator('.save-status .saved')).toBeVisible()
        }
        await expect(days).toHaveValue('7')
        await expect(notes).toHaveValue(initial.notes)
        const accountName = `${type} account`
        await name.fill(accountName)
        // 连续编辑后整页提交，校验后一次输入没有被上一次保存的回读覆盖。
        await enabled(true).click()
        await days.fill('-1')
        await notes.clear()
        await notes.blur()
        await saveDraft()
        await expect.poll(saved).toMatchObject({
          name: accountName,
          enabled: false,
          remained_day: -1,
          notes: '',
        })
        await page.reload()
        await expect(name).toHaveValue(accountName)
        await expect(enabled(false)).toBeVisible()
        await expect(days).toHaveValue('-1')
        await expect(notes).toHaveValue('')
      } finally {
        await app.goto('/scripts')
        await post('/api/scripts/delete', { scriptId })
      }
    })
  }
})
