import type { Locator, Page } from '@playwright/test'
import type { InstalledAppearance } from '../src/core/appearance/appearance'
import type { ElectronAPI } from '../src/core/types/electron'
import { expect, test } from './fixtures'

const chooseOption = async (page: Page, select: Locator, label: string) => {
  await select.click()
  await page.locator('.ant-select-dropdown:visible').getByText(label, { exact: true }).click()
  await expect(select.locator('.ant-select-selection-item')).toHaveText(label)
}

const chooseSegment = async (control: Locator, label: string) => {
  await control.getByText(label, { exact: true }).click()
  await expect(control.getByRole('radio', { name: label, exact: true })).toBeChecked()
}

const settingsResponse = (page: Page, action: 'get' | 'update') =>
  page.waitForResponse(
    response =>
      response.url().endsWith(`/api/setting/${action}`) && response.request().method() === 'POST'
  )

test.describe('@settings user preferences', () => {
  test('warns when keeping a task session in the background', async ({ app, page }) => {
    await app.goto('/settings')
    await page.getByRole('tab', { name: 'Features', exact: true }).click()
    const select = page.locator('.ant-select').filter({ hasText: 'Sign out (default)' })
    await chooseOption(page, select, 'Stay connected')
    const dialog = page.getByRole('dialog', { name: 'Keep background desktop session?' })
    await expect(dialog).toBeVisible()
    await expect(dialog.getByText(/UU Remote/)).toBeVisible()
    await dialog.getByRole('button', { name: 'Cancel', exact: true }).click()
    await expect(dialog).toBeHidden()
    await expect(select).toBeVisible()

    await chooseOption(page, select, 'Stay connected')
    await expect(dialog).toBeVisible()
    await dialog.getByRole('button', { name: 'Change anyway', exact: true }).click()
    await expect(dialog).toBeHidden()
    await expect(page.getByText(/UU Remote/)).toBeVisible()
    await chooseOption(
      page,
      page.locator('.ant-select').filter({ hasText: 'Stay connected' }),
      'Disconnect and keep the session'
    )
    await expect(page.getByText(/UU Remote/)).toBeVisible()
    await chooseOption(
      page,
      page.locator('.ant-select').filter({ hasText: 'Disconnect and keep the session' }),
      'Sign out (default)'
    )
    await expect(page.getByText(/UU Remote/)).toBeHidden()
  })

  test('saves scheduled wake-up independently of login startup', async ({ app, page }) => {
    const loaded = settingsResponse(page, 'get')
    await app.goto('/settings')
    const initialResponse = await loaded
    const originalStart = (await initialResponse.json()).data.Start
    const backend = new URL(initialResponse.url()).origin
    const wakeup = page.getByRole('switch', { name: 'Scheduled wake-up', exact: true })
    const autoStart = page.getByRole('switch', { name: 'Start with the system', exact: true })
    const delay = page.getByRole('spinbutton', { name: 'Startup delay' })
    const silentStart = page.getByRole('switch', { name: 'Silent startup', exact: true })
    try {
      // 旧版本允许仅定时唤醒并保留静默偏好，重新载入后必须仍能独立修改。
      const seeded = await page.request.post(`${backend}/api/setting/update`, {
        data: {
          data: {
            Start: {
              IfSelfStart: false,
              SelfStartDelayMinutes: 0,
              IfScheduledWakeUp: true,
              IfMinimizeDirectly: true,
            },
          },
        },
      })
      expect((await seeded.json()).code).toBe(200)
      await page.reload()
      await expect(silentStart).toBeChecked()
      await expect(delay).toBeDisabled()
      const expectedStart = {
        IfSelfStart: false,
        SelfStartDelayMinutes: 0,
        IfScheduledWakeUp: true,
        IfMinimizeDirectly: true,
      }
      // 关闭两个入口只暂停静默启动，保留偏好；任一入口恢复后都可继续修改。
      for (const [control, key, enabled] of [
        [silentStart, 'IfMinimizeDirectly', false],
        [silentStart, 'IfMinimizeDirectly', true],
        [wakeup, 'IfScheduledWakeUp', false],
        [autoStart, 'IfSelfStart', true],
        [autoStart, 'IfSelfStart', false],
        [wakeup, 'IfScheduledWakeUp', true],
      ] as const) {
        await expect(control).toBeEnabled()
        const saved = settingsResponse(page, 'update')
        await control.click()
        const response = await saved
        expect(response.request().postDataJSON()).toEqual({ data: { Start: { [key]: enabled } } })
        expect((await response.json()).code).toBe(200)
        expectedStart[key] = enabled
        if (key === 'IfSelfStart' && enabled) {
          const delaySaved = settingsResponse(page, 'update')
          await delay.fill('7')
          await delay.press('Enter')
          const savedDelay = await delaySaved
          expect(savedDelay.request().postDataJSON()).toEqual({
            data: { Start: { SelfStartDelayMinutes: 7 } },
          })
          expect((await savedDelay.json()).code).toBe(200)
          expectedStart.SelfStartDelayMinutes = 7
        }
        await page.reload()
        const reloaded = await page.request.post(`${backend}/api/setting/get`)
        expect((await reloaded.json()).data.Start).toMatchObject(expectedStart)
        await expect(autoStart).toBeChecked({ checked: expectedStart.IfSelfStart })
        await expect(delay).toBeEnabled({ enabled: expectedStart.IfSelfStart })
        await expect(delay).toHaveValue(String(expectedStart.SelfStartDelayMinutes))
        await expect(wakeup).toBeChecked({ checked: expectedStart.IfScheduledWakeUp })
        await expect(silentStart).toBeChecked({ checked: expectedStart.IfMinimizeDirectly })
        await expect(silentStart).toBeEnabled({
          enabled: expectedStart.IfSelfStart || expectedStart.IfScheduledWakeUp,
        })
      }
      await app.evidence('scheduled-wakeup-silent-preference')
    } finally {
      const restored = await page.request.post(`${backend}/api/setting/update`, {
        data: { data: { Start: originalStart } },
      })
      expect((await restored.json()).code).toBe(200)
    }
  })

  test('preserves appearance sidebar and title colors and restores the built-in theme', async ({
    app,
    page,
  }) => {
    const appearances: InstalledAppearance[] = [
      {
        formatVersion: 1,
        id: 'settings-light',
        name: 'Settings light appearance',
        mode: 'light',
        tokens: {
          colorPrimary: '#b45148',
          colorBgElevated: '#fff4dd',
          colorText: '#49352d',
          colorBorder: '#765432',
          colorPageTitle: '#b45148',
        },
      },
      {
        formatVersion: 1,
        id: 'settings-dark',
        name: 'Settings dark appearance',
        mode: 'dark',
        tokens: {
          colorPrimary: '#a78bfa',
          colorBgElevated: '#252038',
          colorText: '#eeeaf4',
          colorBorder: '#c4b5fd',
          colorPageTitle: '#c4b5fd',
        },
      },
    ]
    await page.addInitScript(appearances => {
      let bridge: ElectronAPI | undefined
      Object.defineProperty(window, 'electronAPI', {
        configurable: true,
        get: () => bridge,
        set: (base: ElectronAPI) => {
          bridge = {
            ...base,
            listAppearances: async () => appearances.map(({ id, name }) => ({ id, name })),
            getAppearance: async id => appearances.find(appearance => appearance.id === id) ?? null,
          }
        },
      })
    }, appearances)
    await page.emulateMedia({ colorScheme: 'light', reducedMotion: 'reduce' })
    await app.goto('/settings')
    const sider = page.locator('.app-sider')
    const title = page.locator('.settings-header h1')
    const selector = page.locator('.appearance-select')
    await expect(selector).toBeVisible()
    const builtInBackground = await sider.evaluate(
      element => getComputedStyle(element).backgroundColor
    )
    const builtInTitle = await title.evaluate(element => getComputedStyle(element).color)
    for (const appearance of appearances) {
      await chooseOption(page, selector, appearance.name)
      const light = appearance.mode === 'light'
      if (light) await expect(page.locator('html')).not.toHaveClass(/dark/)
      else await expect(page.locator('html')).toHaveClass(/dark/)
      await expect
        .soft(sider)
        .toHaveCSS('background-color', light ? 'rgb(255, 244, 221)' : 'rgb(37, 32, 56)', {
          timeout: 1000,
        })
      await expect
        .soft(sider)
        .toHaveCSS('border-right-color', light ? 'rgb(118, 84, 50)' : 'rgb(196, 181, 253)', {
          timeout: 1000,
        })
      await expect
        .soft(title)
        .toHaveCSS('color', light ? 'rgb(180, 81, 72)' : 'rgb(196, 181, 253)', { timeout: 1000 })
      await expect(page.locator('.theme-mode-control input').first()).toBeDisabled()
    }
    await chooseOption(page, selector, 'Default appearance')
    await expect(sider).toHaveCSS('background-color', builtInBackground)
    await expect(title).toHaveCSS('color', builtInTitle)
    await app.evidence('appearance-colors-restored')
  })

  test('preserves close and appearance preferences through their settings', async ({
    app,
    page,
  }) => {
    await page.setViewportSize({ width: 1920, height: 1080 })
    await page.emulateMedia({ colorScheme: 'light', reducedMotion: 'reduce' })
    const loaded = settingsResponse(page, 'get')
    await app.goto('/settings')
    const initial = (await (await loaded).json()).data
    const originalToTray = initial.UI.IfToTray
    const closeBehavior = page.locator('.close-action-options')
    const closeConfirmation = page.getByRole('checkbox', {
      name: 'Confirm before closing',
      exact: true,
    })
    const readClosePreferences = () =>
      page.evaluate(async () => {
        const config = await window.electronAPI.loadConfig()
        return {
          lastCloseAction: config?.lastCloseAction,
          confirmBeforeClose: config?.confirmBeforeClose,
        }
      })
    await expect(closeConfirmation).toBeEnabled()
    await expect(closeBehavior.getByRole('radio')).toHaveCount(2)
    const initialClose = await readClosePreferences()
    const originalClose = {
      lastCloseAction: initialClose.lastCloseAction ?? 'quit',
      confirmBeforeClose: initialClose.confirmBeforeClose ?? true,
    }
    const closeLabel = (action: 'quit' | 'tray') =>
      action === 'quit' ? 'Quit immediately' : 'Minimize to tray'
    const theme = page.locator('.theme-mode-control')
    const originalTheme = await theme.locator('.ant-segmented-item-selected').innerText()
    const originalAccent = await page
      .locator('.color-swatch[aria-pressed="true"]')
      .getAttribute('aria-label')
    try {
      for (const action of [
        originalClose.lastCloseAction === 'quit' ? 'tray' : 'quit',
        originalClose.lastCloseAction,
      ] as const) {
        await expect(
          closeBehavior.getByRole('radio', { name: closeLabel(action), exact: true })
        ).toBeEnabled()
        await chooseSegment(closeBehavior, closeLabel(action))
        await expect(closeBehavior.getByRole('radio', { checked: true })).toHaveCount(1)
        const expectedClose = { ...originalClose, lastCloseAction: action }
        await expect.poll(readClosePreferences).toEqual(expectedClose)
        await expect(closeConfirmation).toBeChecked({ checked: originalClose.confirmBeforeClose })

        const reloaded = settingsResponse(page, 'get')
        await page.reload()
        expect((await (await reloaded).json()).data.UI.IfToTray).toBe(originalToTray)
        await expect(
          closeBehavior.getByRole('radio', { name: closeLabel(action), exact: true })
        ).toBeChecked()
        await expect(closeConfirmation).toBeChecked({ checked: originalClose.confirmBeforeClose })
        await expect.poll(readClosePreferences).toEqual(expectedClose)
        for (const enabled of [
          !originalClose.confirmBeforeClose,
          originalClose.confirmBeforeClose,
        ]) {
          await expect(closeConfirmation).toBeEnabled()
          await closeConfirmation.setChecked(enabled)
          const expectedConfirmation = { ...expectedClose, confirmBeforeClose: enabled }
          await expect.poll(readClosePreferences).toEqual(expectedConfirmation)
          await page.reload()
          await expect(closeConfirmation).toBeEnabled()
          await expect(closeConfirmation).toBeChecked({ checked: enabled })
          await expect.poll(readClosePreferences).toEqual(expectedConfirmation)
        }
      }

      if (originalClose.confirmBeforeClose) {
        await page.locator('.window-controls .close-button').click()
        const prompt = page
          .getByRole('dialog')
          .filter({ hasText: 'When clicking the close button:' })
        const defaultLabel =
          originalClose.lastCloseAction === 'quit' ? 'Close MAS' : 'Minimize MAS to tray'
        await expect(prompt.getByRole('radio', { name: defaultLabel, exact: true })).toBeChecked()
        await prompt
          .getByText(defaultLabel === 'Close MAS' ? 'Minimize MAS to tray' : 'Close MAS', {
            exact: true,
          })
          .click()
        await prompt.getByRole('checkbox', { name: "Don't show again", exact: true }).check()
        await prompt.getByRole('button', { name: 'Cancel', exact: true }).click()
        await expect(prompt).toBeHidden()
        await expect.poll(readClosePreferences).toEqual(originalClose)
      }

      await page.getByRole('button', { name: 'Purple', exact: true }).click()
      await chooseSegment(theme, 'Dark')
      await page.getByRole('tab', { name: 'Advanced', exact: true }).click()
      await page.getByRole('tab', { name: 'Interface', exact: true }).click()
      await page.reload()
      await expect(theme.getByRole('radio', { name: 'Dark', exact: true })).toBeChecked()
      await expect(page.locator('html')).toHaveClass(/dark/)
      await expect(page.getByRole('button', { name: 'Purple', exact: true })).toHaveAttribute(
        'aria-pressed',
        'true'
      )
    } finally {
      const prompt = page.locator('.app-close-prompt-modal .ant-modal:visible')
      if (await prompt.isVisible()) {
        await prompt.getByRole('button', { name: 'Cancel', exact: true }).click()
      }
      await page.evaluate(async preferences => {
        await window.electronAPI.saveConfig(preferences)
      }, originalClose)
      const restoredRead = settingsResponse(page, 'get')
      await page.reload()
      const restoredSettings = (await (await restoredRead).json()).data
      expect(restoredSettings.UI.IfToTray).toBe(originalToTray)
      await expect.poll(readClosePreferences).toEqual(originalClose)
      await chooseSegment(theme, originalTheme)
      if (originalAccent)
        await page.getByRole('button', { name: originalAccent, exact: true }).click()
    }
  })

  test('persists update choices and keeps the newer CDK draft through saves and retry', async ({
    app,
    page,
  }) => {
    await page.route('**/api/setting/mirror-cdk', async route => {
      if (route.request().method() === 'OPTIONS') return route.continue()
      await route.fulfill({
        headers: { 'Access-Control-Allow-Origin': '*' },
        json: { code: 200, status: 'success', data: { status: 'invalid', expiredTime: null } },
      })
    })
    const loaded = settingsResponse(page, 'get')
    await app.goto('/settings')
    const initialResponse = await loaded
    const initial = (await initialResponse.json()).data.Update
    const original = {
      Channel: initial.Channel,
      Source: initial.Source,
      MirrorChyanCDK: initial.MirrorChyanCDK,
    }
    const backend = new URL(initialResponse.url()).origin
    const channelValue = original.Channel === 'beta' ? 'stable' : 'beta'
    const channelLabel = channelValue === 'stable' ? 'Stable' : 'Beta'
    const olderDraft = 'e2e-settings-older-cdk'
    const newerDraft = 'e2e-settings-newer-cdk'
    let releaseOlderSave!: () => void
    const olderSaveGate = new Promise<void>(resolve => {
      releaseOlderSave = resolve
    })

    try {
      await page.getByRole('tab', { name: 'About', exact: true }).click()
      const channel = page
        .locator('.ui-row')
        .filter({ has: page.getByText('Update channel', { exact: true }) })
        .locator('.ant-segmented')
      const channelSaved = settingsResponse(page, 'update')
      await chooseSegment(channel, channelLabel)
      const channelResponse = await channelSaved
      expect(channelResponse.request().postDataJSON()).toEqual({
        data: { Update: { Channel: channelValue } },
      })
      expect((await channelResponse.json()).code).toBe(200)

      const source = page.locator('.source-cards')
      const sources =
        original.Source === 'MirrorChyan' ? ['GitHub', 'MirrorChyan'] : ['MirrorChyan']
      for (const value of sources) {
        const sourceSaved = settingsResponse(page, 'update')
        await source.getByText(value, { exact: true }).click()
        const sourceResponse = await sourceSaved
        expect(sourceResponse.request().postDataJSON()).toEqual({
          data: { Update: { Source: value } },
        })
        expect((await sourceResponse.json()).code).toBe(200)
      }
      const cdk = page.getByPlaceholder('Enter the MirrorChyan CDK to use the Mirror source', {
        exact: true,
      })
      await expect(cdk).toBeEnabled()

      let olderSaveStarted!: () => void
      const olderSaving = new Promise<void>(resolve => {
        olderSaveStarted = resolve
      })
      let rejectNextSave = true
      await page.route('**/api/setting/update', async route => {
        if (route.request().method() === 'OPTIONS') return route.continue()
        const value = route.request().postDataJSON()?.data?.Update?.MirrorChyanCDK
        if (value === olderDraft) {
          const response = await route.fetch()
          olderSaveStarted()
          await olderSaveGate
          return route.fulfill({ response })
        }
        if (value === newerDraft && rejectNextSave) {
          rejectNextSave = false
          return route.fulfill({
            status: 503,
            headers: { 'Access-Control-Allow-Origin': '*' },
            json: { code: 500, status: 'error', message: 'E2E update settings unavailable' },
          })
        }
        return route.continue()
      })

      const olderSaved = settingsResponse(page, 'update')
      const waitForCdk = (value: string) =>
        page.waitForResponse(async response => {
          if (
            !response.url().endsWith('/api/setting/get') ||
            response.request().method() !== 'POST'
          )
            return false
          return (await response.json()).data.Update.MirrorChyanCDK === value
        })
      const olderRead = waitForCdk(olderDraft)
      await cdk.fill(olderDraft)
      await cdk.blur()
      await olderSaving
      await cdk.fill(newerDraft)
      releaseOlderSave()
      expect((await (await olderSaved).json()).code).toBe(200)
      expect((await (await olderRead).json()).data.Update.MirrorChyanCDK).toBe(olderDraft)
      await expect(cdk).toHaveValue(newerDraft)

      const rejected = settingsResponse(page, 'update')
      await cdk.blur()
      expect((await rejected).status()).toBe(503)
      await expect(page.locator('.ant-message-error')).toContainText(
        'E2E update settings unavailable'
      )
      await expect(cdk).toHaveValue(newerDraft)
      const unchanged = await page.request.post(`${backend}/api/setting/get`)
      expect((await unchanged.json()).data.Update.MirrorChyanCDK).toBe(olderDraft)
      await app.evidence('settings-update-draft-retained', ['.cdk-input input'])

      const retried = settingsResponse(page, 'update')
      const retryRead = waitForCdk(newerDraft)
      await cdk.focus()
      await cdk.blur()
      expect((await (await retried).json()).code).toBe(200)
      expect((await (await retryRead).json()).data.Update.MirrorChyanCDK).toBe(newerDraft)
      const reloaded = settingsResponse(page, 'get')
      await page.reload()
      expect((await (await reloaded).json()).data.Update).toMatchObject({
        Channel: channelValue,
        Source: 'MirrorChyan',
        MirrorChyanCDK: newerDraft,
      })
      await page.getByRole('tab', { name: 'About', exact: true }).click()
      await expect(channel.getByRole('radio', { name: channelLabel, exact: true })).toBeChecked()
      await expect(source.getByRole('radio', { name: /^MirrorChyan/ })).toBeChecked()
      await expect(cdk).toHaveValue(newerDraft)
      await app.evidence('settings-update-reloaded', ['.cdk-input input'])
    } finally {
      releaseOlderSave()
      await page.unroute('**/api/setting/update')
      const restored = await page.request.post(`${backend}/api/setting/update`, {
        data: { data: { Update: original } },
      })
      expect((await restored.json()).code).toBe(200)
    }
  })

  test('keeps the saved retention value after a rejected save and allows retry', async ({
    app,
    page,
  }) => {
    const loaded = settingsResponse(page, 'get')
    await app.goto('/settings')
    const initial = (await (await loaded).json()).data.Function.HistoryRetentionTime as number
    await page.getByRole('tab', { name: 'Features', exact: true }).click()
    const retention = page
      .locator('[aria-label="Keep history for"]')
      .filter({ has: page.getByRole('combobox') })
    const original = initial === 0 ? 'Keep forever' : `${initial} days`
    await expect(retention.getByTitle(original, { exact: true })).toBeVisible()

    try {
      const baseline = settingsResponse(page, 'update')
      await chooseOption(page, retention, '30 days')
      expect((await (await baseline).json()).code).toBe(200)

      await page.route('**/api/setting/update', async route => {
        if (route.request().method() === 'OPTIONS') return route.continue()
        await route.fulfill({
          status: 200,
          headers: { 'Access-Control-Allow-Origin': '*' },
          contentType: 'application/json',
          body: JSON.stringify({ code: 500, status: 'error', message: 'Settings rejected' }),
        })
      })
      const rejected = settingsResponse(page, 'update')
      await retention.click()
      await page
        .locator('.ant-select-dropdown:visible')
        .getByText('60 days', { exact: true })
        .click()
      expect((await (await rejected).json()).code).toBe(500)
      await expect(page.locator('.ant-message-error')).toContainText('Settings rejected')
      await expect(page.locator('.ant-message-success')).toHaveCount(0)
      await expect(retention.getByTitle('30 days', { exact: true })).toBeVisible()
      await app.evidence('settings-retention-rejected')

      await page.unroute('**/api/setting/update')
      const retried = settingsResponse(page, 'update')
      await chooseOption(page, retention, '60 days')
      expect((await (await retried).json()).code).toBe(200)
      const reloaded = settingsResponse(page, 'get')
      await page.reload()
      expect((await (await reloaded).json()).data.Function.HistoryRetentionTime).toBe(60)
      await page.getByRole('tab', { name: 'Features', exact: true }).click()
      await expect(retention.getByTitle('60 days', { exact: true })).toBeVisible()
    } finally {
      await page.unroute('**/api/setting/update')
      const restored = settingsResponse(page, 'update')
      await chooseOption(page, retention, original)
      expect((await (await restored).json()).code).toBe(200)
    }
  })
})
