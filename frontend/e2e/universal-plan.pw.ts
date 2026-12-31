import { expect, test } from './fixtures'
const backend = `http://127.0.0.1:${process.env.AUTO_MAS_E2E_BACKEND_PORT ?? 36174}`

test.use({
  video: 'off',
  launchOptions: { executablePath: process.env.AUTO_MAS_E2E_CHROMIUM_PATH },
})

test.describe('@universal-plan', () => {
  test('creates a script-level plan and enables it from user configuration', async ({
    app,
    page,
  }) => {
    const post = async (path: string, data: unknown) => {
      const response = await page.request.post(`${backend}${path}`, { data })
      const body = await response.json()
      expect(body.code).toBe(200)
      return body
    }
    const script = await post('/api/scripts/add', { type: 'General' })
    await post('/api/scripts/update', {
      scriptId: script.scriptId,
      data: { info: { name: 'Shared script' } },
    })
    const user = await post('/api/scripts/user/add', { scriptId: script.scriptId })
    await app.goto('/plans')
    await page.locator('.header-actions .ant-dropdown-trigger').click()
    await page
      .getByRole('menuitem')
      .filter({ hasText: /general scripts/i })
      .click()
    const dialog = page.getByRole('dialog')
    await expect(dialog).toBeVisible()
    await dialog.locator('.ant-select').click()
    await page
      .locator('.ant-select-dropdown:visible')
      .getByText('Shared script', { exact: true })
      .click()
    await expect(dialog.getByRole('button', { name: 'OK', exact: true })).toBeEnabled()
    await expect(page.locator('.ant-select-dropdown:visible')).toHaveCount(0)
    await app.evidence('universal-plan-create-script')
    await dialog.getByRole('button', { name: 'OK', exact: true }).click()
    await expect(dialog).not.toBeVisible()
    await expect(page.getByText('Daily reset', { exact: true })).toBeVisible()
    const plans = await post('/api/plan/get', {})
    const plan = plans.index.find((item: { type: string }) => item.type === 'UniversalPlanConfig')
    expect(plan).toBeTruthy()
    expect(plans.data[plan.uid].info.script_id).toBe(script.scriptId)
    expect(plans.data[plan.uid].info.user_id).toBeUndefined()
    await expect(page.getByRole('button', { name: 'Mon · Go to configure' })).toBeEnabled()
    const hour = page.getByRole('spinbutton', { name: 'Reset hour' })
    const changed = page.waitForResponse(response => response.url().endsWith('/api/plan/update'))
    await hour.fill('0')
    await hour.blur()
    expect((await (await changed).json()).code).toBe(200)
    await page.reload()
    await expect(hour).toHaveValue('0')
    const selectedMode = page
      .locator('.ant-segmented-item-selected')
      .filter({ hasText: /Weekly|Rotation|Global/ })
    await expect(selectedMode).toHaveText('Weekly')
    await page.getByText('Rotation', { exact: true }).click()
    await expect(page.getByRole('button', { name: 'Day 1 · Go to configure' })).toBeEnabled()
    const rotateDays = page.locator('.rotate-days-input input')
    await rotateDays.fill('11')
    const lastDay = page.getByRole('button', { name: 'Day 11 · Go to configure' })
    await expect(lastDay).toBeEnabled()
    await page.reload()
    await expect(selectedMode).toHaveText('Rotation')
    await expect(rotateDays).toHaveValue('11')
    await expect(lastDay).toBeEnabled()
    await post('/api/plan/update', {
      planId: plan.uid,
      data: { info: { name: 'Shared universal plan' } },
    })
    await app.goto(`/scripts/${script.scriptId}/users/${user.userId}/edit/general`)
    // 账号面板只列出属于本托管的计划。
    const planSelect = page.locator('.universal-plan-select')
    await expect(planSelect).toContainText('Fixed configuration')
    await planSelect.click()
    await page
      .locator('.ant-select-dropdown:visible')
      .getByText('Shared universal plan', { exact: true })
      .click()
    await expect(page.getByRole('button', { name: /Go to the plan$/ })).toHaveCount(0)
    await app.evidence('universal-plan-enabled-user')
    await page.reload()
    await expect(planSelect).toContainText('Shared universal plan')
    await app.goto('/plans?planId=' + plan.uid)
    await expect(page.getByText('Daily reset', { exact: true })).toBeVisible()
    await expect(selectedMode).toHaveText('Rotation')
    await expect(rotateDays).toHaveValue('11')
    await expect(page.getByRole('button', { name: 'Day 1 · Go to configure' })).toBeEnabled()
    await page.getByRole('button', { name: 'Day 1 · Go to configure' }).click()
    await expect(
      page.getByText('Editing native settings by day is not yet available.')
    ).toBeVisible()
    await app.evidence('universal-plan-table')
    await app.goto(`/scripts/${script.scriptId}/users/${user.userId}/edit/general`)
    await planSelect.click()
    await page
      .locator('.ant-select-dropdown:visible')
      .getByText('Fixed configuration', { exact: true })
      .click()
    await expect(planSelect).toContainText('Fixed configuration')
    await page.reload()
    await expect(planSelect).toContainText('Fixed configuration')
    await planSelect.click()
    await page
      .locator('.ant-select-dropdown:visible')
      .getByText('Shared universal plan', { exact: true })
      .click()
    await expect(planSelect).toContainText('Shared universal plan')
    await app.goto('/settings')
    await page.locator('.theme-mode-control').getByText('Dark', { exact: true }).click()
    await app.goto(`/scripts/${script.scriptId}/users/${user.userId}/edit/general`)
    await expect(planSelect).toContainText('Shared universal plan')
    await expect(page.getByRole('button', { name: /Go to the plan$/ })).toHaveCount(0)
    await app.evidence('universal-plan-enabled-dark')
  })
})
