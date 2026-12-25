import { expect, test } from './fixtures'

test('@queue persists account selections independently for repeated tasks', async ({
  app,
  page,
}) => {
  const backend = `http://127.0.0.1:${process.env.AUTO_MAS_E2E_BACKEND_PORT ?? 36174}`
  const post = async (path: string, data: unknown = {}) => {
    const response = await page.request.post(`${backend}${path}`, { data })
    expect(response.ok()).toBeTruthy()
    const body = await response.json()
    expect(body.code).toBe(200)
    return body
  }

  const { scriptId } = await post('/api/scripts/add', { type: 'General' })
  const { queueId } = await post('/api/queue/add')
  try {
    await post('/api/scripts/update', {
      scriptId,
      data: { Info: { Name: 'Account scope script' } },
    })
    const userIds: string[] = []
    for (const Name of ['Scope primary', 'Scope reserve']) {
      const { userId } = await post('/api/scripts/user/add', { scriptId })
      userIds.push(userId)
      await post('/api/scripts/user/update', { scriptId, userId, data: { Info: { Name } } })
    }
    await post('/api/queue/update', { queueId, data: { Info: { Name: 'Account scope queue' } } })
    for (let row = 0; row < 2; row++) {
      const { queueItemId } = await post('/api/queue/item/add', { queueId })
      await post('/api/queue/item/update', {
        queueId,
        queueItemId,
        data: { Info: { ScriptId: scriptId } },
      })
    }

    await app.goto('/queue')
    await page.locator('.queue-button').filter({ hasText: 'Account scope queue' }).click()
    const rows = page.locator('.queue-item-card .draggable-row')
    const dialog = page.getByRole('dialog', { name: 'Choose accounts to run' })
    const firstAccount = rows.nth(0).getByRole('button', { name: 'All accounts' })
    await firstAccount.click()
    await dialog.getByRole('radio', { name: 'Specific accounts' }).check()
    await expect(dialog.getByRole('button', { name: 'Save' })).toBeDisabled()
    await dialog.getByRole('checkbox', { name: 'Scope primary' }).check()
    await dialog.getByRole('button', { name: 'Save' }).click()
    await expect(dialog).toHaveCount(0)
    await expect(rows.nth(0).getByRole('button', { name: 'Scope primary' })).toBeVisible()
    await expect(rows.nth(1).getByRole('button', { name: 'All accounts' })).toBeVisible()
    await rows.last().scrollIntoViewIfNeeded()
    await app.evidence('queue-account-scope')

    const snapshot = await post('/api/queue/item/get', { queueId })
    expect(
      snapshot.index.map(({ uid }: { uid: string }) => snapshot.data[uid].Info.UserIds)
    ).toEqual([[userIds[0]], null])
    await page
      .getByRole('menuitem')
      .filter({ has: page.getByText('Scheduler', { exact: true }) })
      .click()
    await page.locator('.task-control .ant-select').first().click()
    await page
      .locator('.ant-select-dropdown:visible .ant-select-item-option-content')
      .filter({ hasText: 'Account scope queue' })
      .click()
    await page.getByRole('button', { name: /Run scope/ }).click()
    const scope = page.getByRole('region', { name: 'Run scope' })
    await scope
      .getByRole('button', { name: 'Show accounts for Account scope script' })
      .first()
      .click()
    const primary = scope.getByRole('checkbox', { name: 'Scope primary', exact: true })
    const reserve = scope.getByRole('checkbox', { name: 'Scope reserve', exact: true })
    await expect(primary).toBeChecked()
    await expect(reserve).not.toBeChecked()
    await reserve.check()
    await expect(reserve).toBeChecked()

    await app.goto('/queue')
    await page.reload()
    await page.locator('.queue-button').filter({ hasText: 'Account scope queue' }).click()
    await expect(rows.nth(0).getByRole('button', { name: 'Scope primary' })).toBeVisible()
    await post('/api/scripts/user/delete', { scriptId, userId: userIds[0] })
    await expect(
      rows.nth(0).getByRole('button', { name: 'Selected accounts unavailable' })
    ).toBeVisible()

    await page.setViewportSize({ width: 710, height: 630 })
    await page.evaluate(async () => {
      const themeModule = '/src/platform/appearance/useTheme.ts'
      const { useTheme } = await import(themeModule)
      await useTheme().setThemeMode('dark')
    })
    await expect(page.locator('html')).toHaveClass(/dark/)
    await rows.nth(0).getByRole('button', { name: 'Selected accounts unavailable' }).click()
    await expect(dialog.getByText('1 selected account(s) no longer exist')).toBeVisible()
    await page.evaluate(() =>
      Promise.allSettled(
        document
          .getAnimations()
          .filter(animation => animation.effect?.getComputedTiming().iterations !== Infinity)
          .map(animation => animation.finished)
      )
    )
    await app.evidence('queue-account-picker-narrow-dark')
    await dialog.getByRole('radio', { name: 'All accounts' }).check()
    await dialog.getByRole('button', { name: 'Save' }).click()
    await expect(rows.nth(0).getByRole('button', { name: 'All accounts' })).toBeVisible()
    await page.setViewportSize({ width: 1280, height: 720 })
    await rows.last().scrollIntoViewIfNeeded()
    const from = await rows.first().locator('.drag-handle').boundingBox()
    const to = await rows.last().boundingBox()
    expect(from).not.toBeNull()
    expect(to).not.toBeNull()
    await page.mouse.move(from!.x + from!.width / 2, from!.y + from!.height / 2)
    await page.mouse.down()
    await page.mouse.move(to!.x + 18, to!.y + to!.height - 2, { steps: 12 })
    await page.mouse.up()
    await expect
      .poll(async () => (await post('/api/queue/item/get', { queueId })).index)
      .toEqual([...snapshot.index].reverse())
  } finally {
    await page.goto('about:blank')
    await post('/api/queue/delete', { queueId })
    await post('/api/scripts/delete', { scriptId })
  }
})
