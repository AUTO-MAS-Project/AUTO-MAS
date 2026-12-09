import { expect, test } from './fixtures'

test.use({
  locale: 'en-US',
  timezoneId: 'Asia/Shanghai',
  viewport: { width: 1440, height: 1000 },
  reducedMotion: 'reduce',
})

test('@queue desktop routing settings persist and explain mixed execution', async ({
  app,
  page,
  request,
}) => {
  const backend = `http://127.0.0.1:${process.env.AUTO_MAS_E2E_BACKEND_PORT ?? 36174}`
  const post = async (path: string, data: unknown = {}) => {
    const response = await request.post(`${backend}${path}`, { data })
    const body = await response.json()
    expect(body.code).toBe(200)
    return body
  }
  const { queueId: firstId } = await post('/api/queue/add')
  const created = [firstId]
  try {
    const { queueId } = await post('/api/queue/add')
    created.push(queueId)
    const queueName = `Routing ${queueId}`
    const selectQueue = async () => {
      await page.getByRole('button', { name: queueName, exact: true }).click()
      await expect(page.locator('.queue-title-text')).toHaveText(queueName)
    }
    await post('/api/queue/update', {
      queueId,
      data: { Info: { Name: queueName } },
    })
    await app.goto('/home')
    await expect(page.locator('.home-title')).toBeVisible()
    // Only the platform boundary is replaced; saves and reloads use the isolated backend.
    await page.evaluate(() => {
      window.electronAPI.desktopSessionSupported = async () => true
    })
    await page
      .getByRole('menuitem')
      .filter({ has: page.getByText('Queue', { exact: true }) })
      .click()
    await selectQueue()
    const location = page
      .locator('.ant-select')
      .filter({ has: page.locator('#queue-launch-location') })
    const group = page.locator('.ant-form-item').filter({ has: location })
    await expect(location).toContainText('Follow script settings')
    await expect(group).toContainText('Choose a desktop for each account')
    const choose = async (label: string, mode: string) => {
      await location.locator('.ant-select-selector').click()
      const saved = page.waitForResponse(
        response =>
          response.url().endsWith('/api/queue/update') &&
          response.request().method() === 'POST' &&
          response.request().postDataJSON()?.queueId === queueId &&
          response.request().postDataJSON()?.data?.Info?.ExecutionSession === mode
      )
      await page
        .locator('.ant-select-dropdown:visible .ant-select-item-option-content')
        .getByText(label, { exact: true })
        .click()
      expect((await (await saved).json()).code).toBe(200)
      await expect(location).toContainText(label)
      expect((await post('/api/queue/get')).data[queueId].Info.ExecutionSession).toBe(mode)
    }
    await choose('Main desktop', 'main')
    await choose('Desktop Session', 'desktop')
    await choose('Follow script settings', 'follow')
    for (const theme of ['light', 'dark']) {
      await page.evaluate(async theme => {
        const module = '/src/composables/useTheme.ts'
        const { useTheme } = await import(module)
        await useTheme().setThemeMode(theme)
      }, theme)
      await location.scrollIntoViewIfNeeded()
      await location.locator('.ant-select-selector').click()
      await expect(
        page.locator('.ant-select-dropdown:visible .ant-select-item-option-content')
      ).toHaveText(['Follow script settings', 'Main desktop', 'Desktop Session'])
      await page.evaluate(async () => {
        await Promise.allSettled(
          document
            .getAnimations()
            .filter(animation => animation.effect?.getComputedTiming().iterations !== Infinity)
            .map(animation => animation.finished)
        )
      })
      await app.evidence(`queue-desktop-routing-${theme}`)
      await page.keyboard.press('Escape')
      await expect(page.locator('.ant-select-dropdown:visible')).toHaveCount(0)
    }
    await page.setViewportSize({ width: 720, height: 900 })
    await location.scrollIntoViewIfNeeded()
    await expect(location).toBeVisible()
    await expect(location.locator('.ant-select-selection-item')).toHaveText(
      'Follow script settings'
    )
    await app.evidence('queue-desktop-routing-narrow')

    // Exercise the hint without scheduling an actual power operation.
    await post('/api/queue/update', {
      queueId,
      data: { Info: { AfterAccomplish: 'Sleep' } },
    })
    await page
      .getByRole('menuitem')
      .filter({ has: page.getByText('Home', { exact: true }) })
      .click()
    await expect(page.locator('.home-title')).toBeVisible()
    await page
      .getByRole('menuitem')
      .filter({ has: page.getByText('Queue', { exact: true }) })
      .click()
    await selectQueue()
    await expect(group).toContainText('this queue runs entirely on the main desktop')
    await app.evidence('queue-desktop-routing-power-hint')
  } finally {
    try {
      await page.close()
    } finally {
      for (const queueId of created.reverse()) await post('/api/queue/delete', { queueId })
    }
  }
})

test('@desktop routing settings pick accounts for one launch and reuse the resolution', async ({
  app,
  page,
  request,
}) => {
  const backend = `http://127.0.0.1:${process.env.AUTO_MAS_E2E_BACKEND_PORT ?? 36174}`
  const post = async (path: string, data: unknown = {}) => {
    const body = await (await request.post(backend + path, { data })).json()
    expect(body.code).toBe(200)
    return body
  }
  const { scriptId } = await post('/api/scripts/add', { type: 'General' })
  const previous = (await post('/api/setting/get')).data.DesktopSession
  try {
    const name = 'Desktop scope ' + scriptId
    await post('/api/scripts/update', { scriptId, data: { Info: { Name: name } } })
    const users: string[] = []
    for (const label of ['First', 'Second']) {
      const { userId } = await post('/api/scripts/user/add', { scriptId })
      await post('/api/scripts/user/update', {
        scriptId,
        userId,
        data: { Info: { Name: label, Status: true } },
      })
      users.push(userId)
    }
    await post('/api/setting/update', { data: { DesktopSession: { StartOnOpen: [scriptId] } } })
    await page.addInitScript(() => {
      window.addEventListener('DOMContentLoaded', () => {
        window.electronAPI.desktopSessionSupported = async () => true
        let rejectLaunch = true
        window.electronAPI.desktopSessionOpen = async input => {
          if (rejectLaunch) {
            rejectLaunch = false
            throw new Error('test unavailable')
          }
          document.body.dataset.lastLaunch = JSON.stringify(input)
        }
      })
    })
    await app.goto('/scripts')
    const location = page
      .locator('.script-card')
      .filter({ hasText: name })
      .locator('.script-location .ant-select')
    await location.click()
    await page
      .locator('.ant-select-dropdown:visible')
      .getByText('Desktop Session', { exact: true })
      .click()
    await expect
      .poll(async () => (await post('/api/setting/get')).data.DesktopSession.Targets)
      .toContain(scriptId)
    await app.evidence('script-desktop-location')
    await app.goto('/settings')
    await page.getByRole('tab', { name: 'Features', exact: true }).click()
    const resolution = page
      .locator('.ui-row')
      .filter({ has: page.getByText('Session resolution', { exact: true }) })
      .locator('.ant-select')
    await expect(resolution).toContainText('Match primary display')
    await resolution.click()
    await page
      .locator('.ant-select-dropdown:visible')
      .getByText('2560 × 1440', { exact: true })
      .click()
    await app.evidence('desktop-session-settings')
    const open = page.getByRole('button', { name: 'Open session and start tasks', exact: true })
    await open.click()
    const dialog = page.getByRole('dialog')
    for (const theme of ['light', 'dark']) {
      await page.evaluate(async theme => {
        const module = '/src/composables/useTheme.ts'
        const { useTheme } = await import(module)
        await useTheme().setThemeMode(theme)
      }, theme)
      await app.evidence(`desktop-account-picker-${theme}`)
    }
    await page.setViewportSize({ width: 720, height: 640 })
    await dialog.locator('.scope-invoker').click()
    await page.locator('.tree-group .entry-disclosure').click()
    await page.getByRole('checkbox', { name: 'First', exact: true }).uncheck()
    await app.evidence('desktop-account-picker-narrow')
    await page.keyboard.press('Escape')
    await dialog.getByRole('button', { name: 'Start', exact: true }).click()
    await expect(dialog).toBeVisible()
    await expect(dialog.locator('.scope-invoker')).toContainText('1')
    await dialog.getByRole('button', { name: 'Start', exact: true }).click()
    const lastLaunch = () =>
      page.evaluate(() => JSON.parse(document.body.dataset.lastLaunch ?? 'null'))
    await expect.poll(lastLaunch).toMatchObject({
      queueIds: [scriptId],
      resolution: '1440p',
      accountScopes: { [scriptId]: { [scriptId]: [users[1]] } },
    })
    await open.click()
    await dialog.getByRole('button', { name: 'Start', exact: true }).click()
    await expect.poll(async () => (await lastLaunch()).accountScopes).toEqual({})
  } finally {
    await page.close()
    await post('/api/setting/update', { data: { DesktopSession: previous } })
    await post('/api/scripts/delete', { scriptId })
  }
})
