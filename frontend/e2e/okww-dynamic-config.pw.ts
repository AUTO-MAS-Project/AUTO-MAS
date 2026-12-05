import fs from 'node:fs/promises'
import path from 'node:path'
import { expect, test } from './fixtures'
const backend = `http://127.0.0.1:${process.env.AUTO_MAS_E2E_BACKEND_PORT ?? 36174}`
test.describe('@okww-dynamic-config', () => {
  test.skip(process.env.AUTO_MAS_E2E_OKWW_READY !== '1', '需要启用 Okww 插件')
  test('edits an unknown native field and preserves it after reload', async ({
    app,
    page,
  }, testInfo) => {
    async function post(endpoint: string, data: unknown) {
      const response = await page.request.post(`${backend}${endpoint}`, { data })
      const body = await response.json()
      expect(body.code, body.message).toBe(200)
      return body
    }
    const install = testInfo.outputPath('okww-install')
    const appDir = path.join(install, 'data/apps/ok-ww')
    const configs = path.join(appDir, 'working/configs')
    await fs.mkdir(configs, { recursive: true })
    await fs.writeFile(path.join(install, 'ok-ww.exe'), '')
    await fs.writeFile(path.join(appDir, 'app.json'), '{"current_version":"v3.8.0"}')
    await fs.writeFile(path.join(configs, 'DailyTask.json'), '{}')
    await fs.writeFile(
      path.join(configs, 'FarmEchoTask.json'),
      JSON.stringify({
        'New native limit': 17,
        'Teleport to Boss': 'Weekly Challenge',
        'Exit After Task': true,
        _hidden: true,
      })
    )
    const { scriptId } = await post('/api/scripts/add', { type: 'Okww' })
    await post('/api/scripts/update', { scriptId, data: { Info: { RootPath: install } } })
    const { userId } = await post('/api/scripts/user/add', { scriptId })
    await post('/api/scripts/user/update', {
      scriptId,
      userId,
      data: { Info: { Name: 'Maintenance account', Base: 'shared', IfQuickConfig: true } },
    })
    await post('/api/scripts/config/import', { scriptId, userId })
    await app.goto(`/scripts/${scriptId}/users/${userId}/edit/okww`)
    await expect(page).toHaveURL(/\/edit\/plugin\/Okww$/)
    const panel = page.locator('.okww-panel')
    const echo = panel.getByRole('tab', { name: '4C Echo settings' })
    await echo.click()
    const field = (label: string) =>
      panel.locator('.ant-form-item').filter({ has: page.getByText(label, { exact: true }) })
    const limit = field('New native limit').getByRole('spinbutton')
    await expect(limit).toHaveValue('17')
    await expect(panel.getByText('Exit After Task', { exact: true })).toHaveCount(0)
    const updateUrl = '/api/plugin/okww_adapter/task-config'
    await page.route(
      '**' + updateUrl,
      route =>
        route.request().method() === 'POST'
          ? route.fulfill({ json: { code: 400, message: 'Busy' } })
          : route.continue(),
      { times: 1 }
    )
    await limit.fill('31')
    await limit.blur()
    await expect(panel.getByRole('alert')).toContainText('Busy')
    await panel.getByRole('button', { name: 'Retry' }).click()
    const read = async () =>
      (await post('/api/scripts/user/get', { scriptId, userId })).data[userId]
    await expect.poll(async () => (await read()).Task.FarmEchoConfig['New native limit']).toBe(31)
    await page.reload()
    await echo.click()
    await expect(limit).toHaveValue('31')
    // 修改启动参数不能冲掉另一个面板已落盘的未知键。
    await post('/api/scripts/user/update', {
      scriptId,
      userId,
      data: { Task: { CustomArguments: '-t DailyTask -e' } },
    })
    expect((await read()).Task.FarmEchoConfig['New native limit']).toBe(31)
    await app.evidence('okww-dynamic-config')
    const { planId } = await post('/api/plan/add', { type: 'OkwwPlan' })
    await post('/api/scripts/user/update', {
      scriptId,
      userId,
      data: { Info: { PlanMode: planId } },
    })
    await page.reload()
    await expect(page.getByRole('link', { name: 'Go to the plan' })).toHaveAttribute(
      'href',
      new RegExp(planId)
    )
    await page.getByRole('button', { name: 'Edit the managed script settings' }).click()
    await expect(page).toHaveURL(/\/edit\/plugin\/Okww$/)
    await expect(field('Managed script name').getByRole('textbox')).toBeVisible()
    await expect(field('ok-ww path').getByRole('textbox')).toHaveValue(install)
    // SDK 账号可以只提供公共 info；调度请求在浏览器边界截获。
    await page.route(
      '**/api/scripts/user/get',
      async route => {
        const response = await route.fetch()
        const body = await response.json()
        delete body.data[userId].Info
        await route.fulfill({ response, json: body })
      },
      { times: 1 }
    )
    await page.route('**/api/scripts/operations/start', route =>
      route.fulfill({ json: { code: 400, message: 'Fixture stopped before launch' } })
    )
    await page.getByRole('button', { name: 'Check for updates' }).click()
    const dialog = page.getByRole('dialog')
    await expect(dialog.getByText('Maintenance account', { exact: true })).toBeVisible()
    const started = page.waitForRequest('**/api/scripts/operations/start')
    await dialog.getByRole('button', { name: 'Check for updates' }).click()
    expect((await started).postDataJSON().targetId).toBe(userId)
    await expect(dialog.getByRole('alert')).toContainText('Fixture stopped before launch')
  })
})
