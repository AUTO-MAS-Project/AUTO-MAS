import { readFile } from 'node:fs/promises'
import path from 'node:path'
import { test, expect } from './fixtures'

const scriptId = '6f2b1f31-9a44-4d13-8b9e-19f7d2c3a101'
const scriptName = 'T05 旧 MaaEnd 托管'
const planName = 'T05 旧 MaaEnd 计划'

test.describe('@t05-maaend', () => {
  test.skip(
    process.env.AUTO_MAS_E2E_T05 !== '1',
    'Opt in with the isolated legacy MaaEnd profile from docs/testing/t05'
  )

  test.beforeAll(async () => {
    const profile = process.env.AUTO_MAS_E2E_DATA_ROOT
    if (!profile || process.env.AUTO_MAS_E2E_IN_PLACE !== '1') {
      throw new Error('T05 requires an explicitly seeded isolated profile')
    }
    const marker = await readFile(path.join(profile, '.t05-maaend-sample'), 'utf8')
    expect(marker, 'T05 legacy sample marker').toBe('T05 MaaEnd legacy v2.2\n')
  })

  test('saves and reopens the migrated native MaaEnd panel', async ({ app, page }) => {
    const scriptRoute = `/scripts/${scriptId}/edit/plugin/MaaEnd`
    const scriptPanel = page.locator(
      '.mas-plugin-root[data-plugin-id="maaend_adapter"][data-plugin-page="script"]'
    )
    await app.goto(scriptRoute)
    await expect(scriptPanel).toBeVisible()
    await expect(page.locator('iframe')).toHaveCount(0)

    const timeout = scriptPanel
      .locator('.ant-form-item')
      .filter({ hasText: 'Run timeout (minutes)' })
      .getByRole('spinbutton')
    await expect(timeout).toBeEnabled()
    await expect(timeout).not.toHaveValue('47')

    const save = page.waitForResponse(
      response =>
        response.url().endsWith('/api/scripts/update') &&
        response.request().method() === 'POST' &&
        response.request().postData()?.includes('RunTimeLimit') === true
    )
    await timeout.fill('47')
    await timeout.press('Tab')
    const saved = await save
    expect(saved.ok()).toBe(true)
    expect(saved.request().postDataJSON()).toMatchObject({
      scriptId,
      data: { Run: { RunTimeLimit: 47 } },
    })
    expect(await saved.json()).toMatchObject({ code: 200, status: 'success' })

    // HTTP success precedes the host's config readback and save completion.
    await expect(page.getByText('Saving…', { exact: true })).toBeHidden()
    await expect(timeout).toBeEnabled()
    await page.getByRole('menuitem', { name: /Plans$/ }).click()
    await expect(scriptPanel).toBeHidden()
    await expect(page.locator('.plan-button-active')).toContainText(planName)
    await expect(
      page.locator('.mas-plugin-root[data-plugin-id="maaend_adapter"][data-plugin-page="plan"]')
    ).toBeVisible()

    await page.getByRole('menuitem', { name: /Managed scripts$/ }).click()
    const card = page.locator('.script-card').filter({
      has: page.getByRole('heading', { name: scriptName, exact: true }),
    })
    await card.getByRole('button', { name: /Edit managed script$/ }).click()
    await expect(page).toHaveURL(new RegExp(`#${scriptRoute}$`))
    await expect(timeout).toHaveValue('47')
    await page.reload()
    await expect(timeout).toHaveValue('47')
    await app.evidence('t05-maaend-v2-save-readback')
  })
})
