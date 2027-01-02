import type { Page } from '@playwright/test'
import { expect, test } from './general-fixture'

const backend = `http://127.0.0.1:${process.env.AUTO_MAS_E2E_BACKEND_PORT ?? 36174}`

async function startSetup(page: Page): Promise<string> {
  await page.getByRole('button', { name: /New managed script$/ }).click()
  const dialog = page.getByRole('dialog', { name: /New managed script$/ })
  await dialog.getByRole('radio', { name: /^General / }).check()
  const creating = page.waitForResponse(
    response =>
      response.request().method() === 'POST' &&
      new URL(response.url()).pathname === '/api/scripts/add'
  )
  await dialog.getByRole('button', { name: /New managed script$/ }).click()
  const response = await creating
  expect(response.request().postDataJSON()).toEqual({ type: 'General', scriptId: null })
  const created = await response.json()
  expect(created.code).toBe(200)
  await expect(page).toHaveURL(
    new RegExp('#/scripts/' + created.scriptId + '/setup/plugin/General$')
  )
  await expect(page.getByText('Custom configuration', { exact: true })).toBeVisible()
  return created.scriptId
}

test.describe('@general-setup', () => {
  test('discards an untouched setup when leaving the source picker', async ({ app, page }) => {
    await app.goto('/scripts')
    const scriptId = await startSetup(page)
    await page.keyboard.press('Escape')
    await expect(page).toHaveURL(/#\/scripts$/)
    const result = await (
      await page.request.post(backend + '/api/scripts/get', { data: {} })
    ).json()
    expect(result.code).toBe(200)
    expect(result.data).not.toHaveProperty(scriptId)
  })

  test('keeps a script edited in another window when closing the source picker', async ({
    app,
    page,
  }) => {
    await app.goto('/scripts')
    const scriptId = await startSetup(page)
    const name = 'Edited in another window'
    try {
      const saved = await page.request.post(backend + '/api/scripts/update', {
        data: { scriptId, data: { info: { name } } },
      })
      expect((await saved.json()).code).toBe(200)
      await page
        .getByRole('dialog', { name: 'Pick a configuration source' })
        .getByRole('button', { name: 'Close', exact: true })
        .click()
      await expect(page).toHaveURL(/#\/scripts$/)
      await expect(page.getByRole('heading', { name, exact: true })).toBeVisible()
    } finally {
      await page.request.post(backend + '/api/scripts/delete', { data: { scriptId } })
    }
  })

  test('reads back the imported template before showing the form', async ({ app, page }) => {
    await app.goto('/scripts')
    const scriptId = await startSetup(page)
    const title = 'Offline template'
    try {
      await page.route('**/api/plugin/general_adapter/templates/list', route =>
        route.fulfill({
          json: {
            page: 1,
            pageSize: 10,
            total: 1,
            items: [
              {
                configKey: 'demo',
                displayName: title,
                description: '',
                ownerUsername: 'Test',
                publishedAt: '',
                publishedVersionNo: 7,
              },
            ],
          },
        })
      )
      await page.route('**/api/plugin/general_adapter/templates/import', async route => {
        expect(route.request().postDataJSON()).toEqual({ configKey: 'demo', versionNo: 7 })
        expect(route.request().headers()['x-plugin-ui-page']).toBe('setup')
        const response = await page.request.post(backend + '/api/scripts/update', {
          data: { scriptId, data: { info: { name: title } } },
        })
        expect((await response.json()).code).toBe(200)
        await route.fulfill({ json: { ok: true, changed: true } })
      })
      await page.getByText('From a template', { exact: true }).click()
      await page.getByRole('radio', { name: /Offline template/ }).check()
      const field = page.getByPlaceholder('Enter a managed script name', { exact: true })
      await expect(field).toHaveCount(0)
      // 即使导入先返回，也不能展示仍是空白的旧表单。
      const readback = page.waitForRequest(
        request =>
          request.url().endsWith('/api/scripts/get') &&
          request.postDataJSON()?.scriptId === scriptId
      )
      let resume!: () => void
      const paused = new Promise<void>(resolve => {
        resume = resolve
      })
      await page.route('**/api/scripts/get', async route => {
        if (route.request().postDataJSON()?.scriptId === scriptId) await paused
        await route.continue()
      })
      try {
        await page.getByRole('button', { name: 'Next' }).click()
        await readback
        await expect(field).toHaveCount(0)
      } finally {
        resume()
      }
      await expect(field).toHaveValue(title)
      await expect(page.getByRole('button', { name: /Complete$/ })).toBeEnabled()
      await page.locator('.config-editor-header').getByRole('button', { name: /Back$/ }).click()
      await expect(page).toHaveURL(/#\/scripts$/)
      await expect(page.getByRole('heading', { name: title, exact: true })).toBeVisible()
    } finally {
      await page.request.post(backend + '/api/scripts/delete', { data: { scriptId } })
    }
  })

  test('creates a general script and reaches its script and account editors from the list', async ({
    app,
    page,
  }) => {
    const responseFor = (path: string) =>
      page.waitForResponse(
        response =>
          response.request().method() === 'POST' && new URL(response.url()).pathname === path
      )
    const scriptName = 'Navigation general script'
    const accountName = 'Navigation account'
    const note = 'Saved through the account editor'
    let scriptId: string | undefined

    try {
      await app.goto('/scripts')
      scriptId = await startSetup(page)
      const scriptNameInput = page.getByPlaceholder('Enter a managed script name', { exact: true })
      const custom = page.getByText('Custom configuration', { exact: true })
      await expect(custom).toBeVisible()
      await expect(scriptNameInput).toHaveCount(0)
      await expect(page.getByRole('dialog').filter({ has: custom })).toBeVisible()
      await app.evidence('general-setup-source')
      await custom.click()
      await expect(scriptNameInput).toBeEnabled()
      await scriptNameInput.fill(scriptName)
      const renaming = responseFor('/api/scripts/update')
      await scriptNameInput.blur()
      expect((await (await renaming).json()).code).toBe(200)

      await page.getByRole('button', { name: /Complete$/ }).click()
      await expect(page).toHaveURL(/\/users\/[^/]+\/edit\/plugin\/General$/)
      await page.locator('.config-editor-header').getByRole('button', { name: /Back$/ }).click()
      await expect(page).toHaveURL(/#\/scripts$/)
      const card = page.locator('.script-card').filter({
        has: page.getByRole('heading', { name: scriptName, exact: true }),
      })
      await expect(card).toBeVisible()
      await expect(card.locator('.user-item')).toHaveCount(1)
      const collapseAll = page.getByRole('button', { name: /Collapse all$/ })
      const expandAll = page.getByRole('button', { name: /Expand all$/ })
      await expect(expandAll).toBeVisible()
      await collapseAll.click()
      await expect(card.locator('.user-item')).toHaveCount(0)
      await expect(collapseAll).toBeVisible()
      await page.reload()
      await expect(card.locator('.user-item')).toHaveCount(0)
      await expandAll.click()
      await expect(card.locator('.user-item')).toHaveCount(1)
      await app.evidence('script-automatic-first-account')
      await card.getByRole('button', { name: /Edit managed script$/ }).click()
      await expect(page).toHaveURL(new RegExp(`#/scripts/${scriptId}/edit/plugin/General$`))
      await expect(scriptNameInput).toHaveValue(scriptName)
      await page.locator('.config-editor-header').getByRole('button', { name: /Back$/ }).click()
      await expect(page).toHaveURL(/#\/scripts$/)

      const addingAccount = responseFor('/api/scripts/user/add')
      await card.getByRole('button', { name: /Add an account$/ }).click()
      await expect(page).toHaveURL(new RegExp(`#/scripts/${scriptId}/users/add/plugin/General$`))
      const account = await (await addingAccount).json()
      expect(account.code).toBe(200)
      expect(account.data.info.mode).toBe('native')
      const userId: string = account.userId
      expect(userId).toBeTruthy()
      const accountNameInput = page.locator('.basic-info-primary-row').getByRole('textbox')
      await expect(accountNameInput).toBeEnabled()
      await accountNameInput.fill(accountName)
      const namingAccount = responseFor('/api/scripts/user/update')
      // 返回列表时由宿主统一提交账号草稿。
      await page.locator('.config-editor-header').getByRole('button', { name: /Back$/ }).click()
      expect((await (await namingAccount).json()).code).toBe(200)
      await expect(page).toHaveURL(/#\/scripts$/)
      const row = card.locator('.user-item').filter({
        has: page.getByText(accountName, { exact: true }),
      })
      await expect(row).toBeVisible()
      await row.getByRole('button', { name: /Edit$/ }).click()
      await expect(page).toHaveURL(
        new RegExp(`#/scripts/${scriptId}/users/${userId}/edit/plugin/General$`)
      )
      await expect(accountNameInput).toHaveValue(accountName)
      const notes = page.locator('.basic-info-notes').getByRole('textbox')
      await notes.fill(note)
      const savingNote = responseFor('/api/scripts/user/update')
      await notes.blur()
      await page.keyboard.press('Control+s')
      expect((await (await savingNote).json()).code).toBe(200)
      await page.reload()
      await expect(accountNameInput).toHaveValue(accountName)
      await expect(notes).toHaveValue(note)
      await app.evidence('script-account-navigation')
      const scriptLink = page.getByRole('link', { name: scriptName })
      await scriptLink.click()
      await expect(page).toHaveURL(new RegExp(`#/scripts/${scriptId}/edit/plugin/General$`))
      const scriptHeader = page.locator('.config-editor-header')
      await scriptHeader.getByRole('button', { name: /Back$/ }).click()
      await expect(page).toHaveURL(
        new RegExp(`#/scripts/${scriptId}/users/${userId}/edit/plugin/General$`)
      )
      await scriptLink.click()
      await expect(page).toHaveURL(new RegExp(`#/scripts/${scriptId}/edit/plugin/General$`))
      await page.getByRole('menuitem', { name: /Managed scripts$/ }).click()
      await expect(page).toHaveURL(/#\/scripts$/)
    } finally {
      if (scriptId) {
        await app.goto('/scripts')
        const response = await page.request.post(`${backend}/api/scripts/delete`, {
          data: { scriptId },
        })
        expect((await response.json()).code).toBe(200)
      }
    }
  })
})
