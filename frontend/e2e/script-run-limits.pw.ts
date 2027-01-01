import type { Page } from '@playwright/test'
import { expect, test } from './general-fixture'

const backend = `http://127.0.0.1:${process.env.AUTO_MAS_E2E_BACKEND_PORT ?? 36174}`
const responseFor = (page: Page, path: string, scriptId: string) =>
  page.waitForResponse(
    response =>
      response.request().method() === 'POST' &&
      new URL(response.url()).pathname === path &&
      response.request().postDataJSON()?.scriptId === scriptId
  )

test.describe('@script-run-limits', () => {
  test('persists clamped retry and restored hard limit after input blur', async ({ app, page }) => {
    const post = async (path: string, data: unknown) => {
      const response = await page.request.post(`${backend}${path}`, { data })
      expect(response.ok()).toBe(true)
      const body = await response.json()
      expect(body.code).toBe(200)
      return body
    }
    const created = await post('/api/scripts/add', { type: 'General' })
    const scriptId: string = created.scriptId

    try {
      await app.goto(`/scripts/${scriptId}/edit/general`)
      const section = page.locator('.form-section').filter({
        has: page.getByRole('heading', { name: 'Run configuration', exact: true }),
      })
      const itemFor = (label: string) =>
        section.locator('.ant-form-item').filter({ has: page.getByText(label, { exact: true }) })
      const retryLabel = 'Retry limit'
      const hardLabel = 'Per-account total run limit (minutes)'

      // 失焦会修正输入；回归曾把修正前的旧草稿保存，而界面显示新值。
      for (const edit of [
        { label: retryLabel, key: 'run_times_limit', input: '4', value: 4, stepper: true },
        { label: retryLabel, key: 'run_times_limit', input: '0', value: 1, stepper: true },
        { label: hardLabel, key: 'hard_time_limit', input: '145', value: 145, stepper: false },
        { label: hardLabel, key: 'hard_time_limit', input: '', value: 120, stepper: false },
      ]) {
        const item = itemFor(edit.label)
        if (edit.stepper) {
          await item.locator('.stepper-display').click()
        }
        const input = item.getByRole('spinbutton')
        await input.fill(edit.input)
        const saving = responseFor(page, '/api/scripts/update', scriptId)
        await input.blur()
        const response = await saving
        expect(response.request().postDataJSON()).toEqual({
          scriptId,
          data: { run: { [edit.key]: edit.value } },
        })
        expect((await response.json()).code).toBe(200)
        if (edit.stepper) {
          await expect(item.locator('.stepper-num')).toHaveText(String(edit.value))
        } else {
          await expect(input).toHaveValue(String(edit.value))
        }
      }

      const expected = { ...created.data.run, run_times_limit: 1, hard_time_limit: 120 }
      expect((await post('/api/scripts/get', { scriptId })).data[scriptId].run).toEqual(expected)
      await page.reload()
      await expect(itemFor(retryLabel).locator('.stepper-num')).toHaveText('1')
      await expect(itemFor(hardLabel).getByRole('spinbutton')).toHaveValue('120')
      await section.scrollIntoViewIfNeeded()
      await app.evidence('run-limits-blur-regression')
    } finally {
      await app.goto('/scripts')
      await post('/api/scripts/delete', { scriptId })
    }
  })
})
