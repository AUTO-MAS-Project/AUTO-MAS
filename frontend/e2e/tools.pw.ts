import { expect, test } from './fixtures'

const backend = `http://127.0.0.1:${process.env.AUTO_MAS_E2E_BACKEND_PORT ?? 36174}`

test('@tools edits a tool, refreshes its tab and removes it on disable', async ({ app, page }) => {
  test.skip(
    process.env.AUTO_MAS_E2E_IN_PLACE === '1' || process.env.AUTO_MAS_E2E_REAL === '1',
    'isolated plugin fixture'
  )
  const registry = await page.request.post(backend + '/api/plugin_registry/get', { data: {} })
  const records: Record<string, { info: { plugin_name: string } }> = (await registry.json()).data
  const recordId = Object.keys(records).find(id => records[id]!.info.plugin_name === 'example_tool')
  expect(recordId).toBeTruthy()
  const command = async (field: 'enable' | 'disable') => {
    const response = await page.request.post(backend + '/api/plugin_registry/update', {
      data: { recordId, data: { info: { [field]: true } } },
    })
    const result = await response.json()
    expect(result.code, result.message).toBe(200)
    const taskId = result.triggerTasks['info.' + field]
    await expect
      .poll(async () => {
        const response = await page.request.post(backend + '/api/background_tasks/get', {
          data: { taskId },
        })
        return (await response.json()).data?.state
      })
      .toBe('succeeded')
  }
  await app.goto('/tools')
  const tools = page.locator('.tools-page')
  const tab = tools.getByRole('tab', { name: /example_tool/ })
  const initial = await page.request.get(backend + '/api/tool_config/list')
  const initiallyEmpty = (await initial.json()).data.length === 0
  if (initiallyEmpty) await expect(tools.locator('.ant-empty')).toBeVisible()
  await command('enable')
  try {
    await tab.click()
    const count = tools.getByRole('spinbutton')
    await count.fill('7')
    await count.blur()
    await page.evaluate(() => {
      window.location.hash = '#/history'
    })
    await expect(page.getByText('You have unsaved changes', { exact: true })).toBeVisible()
    await page.getByRole('button', { name: 'Keep editing' }).click()
    await expect(page).toHaveURL(/#\/tools$/)
    await expect(count).toHaveValue('7')
    await tools.getByRole('button', { name: 'Save', exact: true }).click()
    await expect(tab).toContainText('7')
    await app.evidence('tool-form')
    await page.setViewportSize({ width: 760, height: 620 })
    await page.evaluate(async () => {
      const themeModule = '/src/platform/appearance/useTheme.ts'
      const { useTheme } = await import(themeModule)
      await useTheme().setThemeMode('dark')
    })
    await expect(page.locator('html')).toHaveClass(/dark/)
    await page.evaluate(() =>
      Promise.allSettled(
        document
          .getAnimations()
          .filter(item => item.effect?.getComputedTiming().iterations !== Infinity)
          .map(item => item.finished)
      )
    )
    await app.evidence('tool-form-dark')
    await tools.getByRole('button', { name: 'Reset', exact: true }).click()
    await expect(tab).toContainText('0')
    await expect(count).toHaveValue('0')
  } finally {
    await command('disable')
  }
  await expect(tab).toHaveCount(0)
  if (initiallyEmpty) await expect(tools.locator('.ant-empty')).toBeVisible()
  await app.evidence('tools-after-disable')
})
