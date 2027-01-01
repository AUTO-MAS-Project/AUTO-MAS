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
          data: { type: 'MAA' },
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
        await expect(page).toHaveURL(/\/edit\/plugin\/MAA$/)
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
})
