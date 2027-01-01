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

  const { scriptId } = await post('/api/scripts/add', { type: 'MAA' })
  const { queueId } = await post('/api/queue/add')
  try {
    await post('/api/scripts/update', {
      scriptId,
      data: { info: { name: 'Account scope script' } },
    })
    const userIds: string[] = []
    for (const name of ['Scope primary', 'Scope reserve']) {
      const { userId } = await post('/api/scripts/user/add', { scriptId })
      userIds.push(userId)
      await post('/api/scripts/user/update', { scriptId, userId, data: { info: { name } } })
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
    const rows = page.locator('.group[aria-label="Account scope queue"] .row')
    const inspector = page.locator('.queue-inspector')
    await rows.first().locator('.open-step').click()
    const primaryChoice = inspector.getByRole('checkbox', { name: /Scope primary/ })
    const reserveChoice = inspector.getByRole('checkbox', { name: /Scope reserve/ })
    await expect(primaryChoice).toBeChecked()
    await reserveChoice.uncheck()
    await expect(rows.first().locator('.open-step')).toHaveAccessibleName(/Scope primary/)
    await expect(rows.last().locator('.open-step')).toHaveAccessibleName(/All accounts/)
    await primaryChoice.uncheck()
    await expect(inspector.getByText(/Select at least one account/)).toBeVisible()
    await inspector.getByRole('button', { name: 'Restore' }).click()
    await expect(primaryChoice).toBeChecked()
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
    await expect(rows.first().locator('.open-step')).toHaveAccessibleName(/Scope primary/)
    await post('/api/scripts/user/delete', { scriptId, userId: userIds[0] })
    await expect(rows.first().locator('.open-step')).toHaveAccessibleName(
      /Selected accounts unavailable/
    )

    await page.setViewportSize({ width: 710, height: 630 })
    await page.evaluate(async () => {
      const themeModule = '/src/core/appearance/useTheme.ts'
      const { useTheme } = await import(themeModule)
      await useTheme().setThemeMode('dark')
    })
    await expect(page.locator('html')).toHaveClass(/dark/)
    await rows.first().locator('.open-step').click()
    await expect(inspector.getByText('1 selected account(s) no longer exist')).toBeVisible()
    await page.evaluate(() =>
      Promise.allSettled(
        document
          .getAnimations()
          .filter(animation => animation.effect?.getComputedTiming().iterations !== Infinity)
          .map(animation => animation.finished)
      )
    )
    await app.evidence('queue-account-picker-narrow-dark')
    await inspector.getByRole('button', { name: 'Select all' }).click()
    await expect(rows.first().locator('.open-step')).toHaveAccessibleName(/All accounts/)
    await page.setViewportSize({ width: 1280, height: 720 })
    await rows.last().scrollIntoViewIfNeeded()
    const from = await rows.first().locator('.handle').boundingBox()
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
