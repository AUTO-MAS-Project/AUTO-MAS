import type { Page } from '@playwright/test'
import type { I18nMessagesOut } from '../src/api/models/I18nMessagesOut'
import { expect, test } from './fixtures'

const languageSelect = (page: Page) => page.locator('.language-select')

const chooseLanguage = async (page: Page, name: string) => {
  await languageSelect(page).click()
  await page.locator('.ant-select-dropdown:visible').getByText(name, { exact: true }).click()
}

const menu = (page: Page, name: string) =>
  page.getByRole('menuitem').filter({ has: page.getByText(name, { exact: true }) })

const expectLanguage = async (page: Page, option: string, settings: string) => {
  await expect(languageSelect(page).locator('.ant-select-selection-item')).toHaveText(option)
  await expect(menu(page, settings)).toBeVisible()
  await expect(page.locator('.settings-container')).not.toContainText(
    /core\.common\.language|bootstrap\.locale\./
  )
}

test.describe('@i18n language resources', () => {
  test('switches all languages through settings and retains the choice after navigation and reload', async ({
    app,
    page,
  }) => {
    await app.goto('/settings')
    await expectLanguage(page, 'English', 'Settings')

    for (const language of [
      { locale: 'zh-CN', option: '简体中文', settings: '设置', home: '主页' },
      { locale: 'zh-TW', option: '繁體中文', settings: '設定', home: '首頁' },
      { locale: 'ja-JP', option: '日本語', settings: '設定', home: 'ホーム' },
      { locale: 'de-DE', option: 'Deutsch', settings: 'Einstellungen', home: 'Startseite' },
      { locale: 'sv-SE', option: 'Svenska', settings: 'Inställningar', home: 'Hem' },
      { locale: 'en-US', option: 'English', settings: 'Settings', home: 'Home' },
    ]) {
      await chooseLanguage(page, language.option)
      await expectLanguage(page, language.option, language.settings)
      await menu(page, language.home).click()
      await expect(page.locator('.home-title')).toBeVisible()
      await menu(page, language.settings).click()
      await expectLanguage(page, language.option, language.settings)
      await page.reload()
      await expectLanguage(page, language.option, language.settings)
      await expect(page.locator('html')).toHaveAttribute('lang', language.locale)
    }
    await app.evidence('i18n-language-reloaded')
  })

  test('recovers from a transient translation failure during entry without a click', async ({
    app,
    page,
  }) => {
    const pattern = '**/api/i18n/messages?*'
    let interrupted = false
    await page.route(
      pattern,
      route => {
        interrupted = true
        return route.fulfill({ status: 503, body: 'Temporarily unavailable' })
      },
      { times: 1 }
    )
    await app.goto('/home')
    await expect(page.locator('.home-title')).toBeVisible()
    expect(interrupted).toBe(true)
  })

  test('retries initial resource loading after the catalog fails', async ({ app, page }) => {
    const routePattern = '**/api/i18n/locales'
    await page.route(routePattern, route =>
      route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          code: 500,
          status: 'error',
          message: 'E2E translations unavailable',
        }),
      })
    )
    try {
      await app.goto('/home')
      const gate = page.locator('.i18n-resource-gate')
      await expect(gate.getByRole('alert')).toContainText('Could not load interface translations')
      await expect(gate).toContainText('E2E translations unavailable')
      await expect(page.locator('.home-title')).toHaveCount(0)
      await expect(gate.getByRole('combobox')).toBeVisible()

      await page.unroute(routePattern)
      await gate.getByRole('button', { name: 'Retry', exact: true }).click()
      await expect(gate).toBeHidden()
      await expect(page.locator('.home-title')).toBeVisible()
      await menu(page, 'Settings').click()
      await expectLanguage(page, 'English', 'Settings')
    } finally {
      await page.unroute(routePattern)
    }
  })

  test('keeps the current language after a revision mismatch and allows retry', async ({
    app,
    page,
  }) => {
    await app.goto('/settings')
    await expectLanguage(page, 'English', 'Settings')
    const routePattern = '**/api/i18n/messages?*'
    await page.route(routePattern, async route => {
      if (new URL(route.request().url()).searchParams.get('locale') !== 'ja-JP') {
        return route.continue()
      }
      const response = await route.fetch()
      const body: I18nMessagesOut = await response.json()
      // 保留真实词表，只破坏公开的批次版本，验证前端拒绝混合快照。
      await route.fulfill({
        response,
        json: { ...body, data: { ...body.data, revision: 'e2e-inconsistent-revision' } },
      })
    })
    try {
      await chooseLanguage(page, '日本語')
      await expect(page.locator('.ant-message-error')).toContainText(
        'Could not load the selected language'
      )
      await expectLanguage(page, 'English', 'Settings')
      await page.reload()
      await expectLanguage(page, 'English', 'Settings')

      await page.unroute(routePattern)
      await chooseLanguage(page, '日本語')
      await expectLanguage(page, '日本語', '設定')
      await page.reload()
      await expectLanguage(page, '日本語', '設定')
      await app.evidence('i18n-revision-mismatch-recovered')
    } finally {
      await page.unroute(routePattern)
    }
  })
})
