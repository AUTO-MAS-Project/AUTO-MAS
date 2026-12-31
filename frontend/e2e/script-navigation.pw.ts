import { expect, test } from './fixtures'

const backend = `http://127.0.0.1:${process.env.AUTO_MAS_E2E_BACKEND_PORT ?? 36174}`

test.describe('@script-navigation', () => {
  test('restores the managed script list scroll after returning from an editor', async ({
    app,
    page,
  }) => {
    const scriptIds: string[] = []
    await page.setViewportSize({ width: 1100, height: 480 })
    try {
      for (let index = 0; index < 6; index++) {
        const response = await page.request.post(`${backend}/api/scripts/add`, {
          data: { type: 'General' },
        })
        const result = await response.json()
        expect(result.code).toBe(200)
        scriptIds.push(result.scriptId)
        const account = await page.request.post(`${backend}/api/scripts/user/add`, {
          data: { scriptId: result.scriptId, firstOnly: true },
        })
        expect((await account.json()).code).toBe(200)
      }
      await app.goto('/scripts')
      const scroller = page.locator('.content-area')
      const card = page.locator('.script-card').last()
      const editors = [
        {
          edit: card.getByRole('button', { name: /Edit managed script$/ }),
          header: '.config-editor-header',
        },
        {
          edit: card.locator('.user-item').getByRole('button', { name: /Edit$/ }),
          header: '.config-editor-header',
        },
      ] as const
      for (const [{ edit, header }, failFirst] of [
        [editors[0], false],
        [editors[1], false],
        [editors[1], true],
      ] as const) {
        await edit.scrollIntoViewIfNeeded()
        const before = await scroller.evaluate(element => element.scrollTop)
        expect(before).toBeGreaterThan(0)
        await edit.click()
        await expect(page).toHaveURL(/\/edit\/plugin\/General$/)
        await expect.poll(() => scroller.evaluate(element => element.scrollTop)).toBe(0)
        if (failFirst) {
          await page.route(
            '**/api/scripts/get',
            route =>
              route.fulfill({
                status: 200,
                json: { code: 500, message: 'Script list temporarily unavailable' },
              }),
            { times: 1 }
          )
        }
        await page.locator(header).getByRole('button', { name: /Back$/ }).click()
        await expect(page).toHaveURL(/#\/scripts$/)
        if (failFirst) {
          await expect(page.getByText('Script list temporarily unavailable')).toBeVisible()
          await expect(card).toHaveCount(0)
          await page.getByRole('button', { name: 'Retry', exact: true }).click()
          await expect(card).toBeVisible()
        }
        await expect
          .poll(() =>
            scroller.evaluate((element, top) => Math.abs(element.scrollTop - top), before)
          )
          .toBeLessThan(2)
      }
    } finally {
      for (const scriptId of scriptIds) {
        await page.request.post(`${backend}/api/scripts/delete`, { data: { scriptId } })
      }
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
      await page.getByRole('button', { name: /New managed script$/ }).click()
      const dialog = page.getByRole('dialog', { name: /New managed script$/ })
      await dialog.getByRole('radio', { name: /^General / }).check()
      await dialog.getByRole('button', { name: /Next$/ }).click()
      await dialog.getByText('Custom configuration', { exact: true }).click()
      const creating = responseFor('/api/scripts/add')
      await dialog.getByRole('button', { name: /Create and configure$/ }).click()
      const createdResponse = await creating
      expect(createdResponse.request().postDataJSON()).toMatchObject({ type: 'General' })
      const created = await createdResponse.json()
      expect(created.code).toBe(200)
      scriptId = created.scriptId
      expect(scriptId).toBeTruthy()
      await expect(page).toHaveURL(new RegExp(`#/scripts/${scriptId}/edit/plugin/General$`))
      const scriptNameInput = page.getByPlaceholder('Enter a managed script name', { exact: true })
      await expect(scriptNameInput).toBeEnabled()
      await scriptNameInput.fill(scriptName)
      const renaming = responseFor('/api/scripts/update')
      await scriptNameInput.blur()
      expect((await (await renaming).json()).code).toBe(200)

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
      await page.getByRole('button', { name: 'Managed scripts', exact: true }).click()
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
