import { expect, test } from './fixtures'

const backend = `http://127.0.0.1:${process.env.AUTO_MAS_E2E_BACKEND_PORT ?? 36174}`

test('@oknte-plan loads weekly slots in the installed OK-NTE plan panel', async ({ app, page }) => {
  test.skip(process.env.AUTO_MAS_E2E_OKNTE_READY === '0', 'OK-NTE adapter source is unavailable')

  const created = await (
    await page.request.post(`${backend}/api/plan/add`, { data: { type: 'OkNtePlanConfig' } })
  ).json()
  expect(created.code).toBe(200)
  const planId = created.planId
  const updated = await (
    await page.request.post(`${backend}/api/plan/update`, {
      data: { planId, data: { Info: { Mode: 'Weekly' } } },
    })
  ).json()
  expect(updated.code).toBe(200)
  await app.goto(`/plans?planId=${planId}`)

  const selector = 'iframe[src*="/api/plugin/oknte_adapter/"][src*="/plan.html"]'
  await expect(page.locator(selector)).toBeVisible()
  const panel = page.frameLocator(selector)
  await expect(panel.getByRole('button', { name: 'Save overrides', exact: true })).toBeVisible()
  const nextSlot = panel.getByRole('button', { name: /^(Monday|Tuesday)$/, pressed: false }).first()
  const day = await nextSlot.innerText()
  const slot = page.waitForResponse(
    response =>
      response.request().method() === 'GET' &&
      response.url().endsWith(`/editor/plan/${planId}/slots/${day}`)
  )
  await nextSlot.click()
  expect((await slot).ok()).toBe(true)
  await expect(panel.getByRole('button', { name: day, exact: true, pressed: true })).toBeVisible()
  await app.evidence('oknte-plugin-plan')
})
