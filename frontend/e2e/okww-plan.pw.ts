import { expect, test } from './fixtures'
const backend = `http://127.0.0.1:${process.env.AUTO_MAS_E2E_BACKEND_PORT ?? 36174}`

test.describe('@okww-plan', () => {
  test.skip(process.env.AUTO_MAS_E2E_OKWW_READY !== '1', '需要启用 Okww 插件')
  test('protects a failed day edit when using browser history', async ({ app, page }) => {
    const created = await page.request.post(backend + '/api/plan/add', {
      data: { type: 'OkwwPlan' },
    })
    const { planId } = await created.json()
    const updated = await page.request.post(backend + '/api/plan/update', {
      data: { planId, data: { Info: { Mode: 'Weekly' } } },
    })
    expect((await updated.json()).code).toBe(200)
    const path = '/plans?planId=' + planId + '&day='
    const panel = page.frameLocator('iframe[title="okww_adapter"]')
    const date = panel.getByRole('combobox').first()
    await app.goto(path + 'Monday')
    await expect(date).toHaveValue('Monday')
    await page.evaluate(async path => {
      const module = '/src/router/index.ts'
      const { default: router } = await import(module)
      await router.push(path)
    }, path + 'Friday')
    await expect(date).toHaveValue('Friday')
    await panel.getByRole('tab', { name: '4C Echo settings' }).click()
    const override = panel.getByRole('checkbox', { name: /Override/ }).first()
    await page.route(
      '**/api/plan/update',
      route => route.fulfill({ json: { code: 400, message: 'Plan save rejected' } }),
      { times: 1 }
    )
    await override.check()
    await expect(panel.getByRole('alert')).toContainText('Plan save rejected')
    const dialog = page.getByRole('dialog')
    await page.evaluate(() => history.back())
    await dialog.getByRole('button', { name: 'Keep editing' }).click()
    await expect(dialog).toHaveCount(0)
    await expect(page).toHaveURL(/day=Friday$/)
    await expect(date).toHaveValue('Friday')
    await expect(override).toBeChecked()
    await page.evaluate(() => history.back())
    await dialog.getByRole('button', { name: 'Discard changes' }).click()
    await expect(date).toHaveValue('Monday')
    await page.evaluate(() => history.forward())
    await expect(date).toHaveValue('Friday')
    await panel.getByRole('tab', { name: '4C Echo settings' }).click()
    await expect(override).not.toBeChecked()
  })

  test('keeps the selected day, applies grouped overrides, and restores inheritance', async ({
    app,
    page,
  }) => {
    const post = async (path: string, data: unknown) => {
      const reply = await (await page.request.post(backend + path, { data })).json()
      expect(reply.code, reply.message).toBe(200)
      return reply
    }
    const { planId } = await post('/api/plan/add', { type: 'OkwwPlan' })
    const panel = page.frameLocator('iframe[title="okww_adapter"]')
    const read = async (day: string) => {
      const reply = await (
        await page.request.get(backend + '/api/scripts/okww/plan/configs', {
          params: { plan_id: planId, day },
        })
      ).json()
      return reply.data.find((p: { kind: string }) => p.kind === 'echo').overrides
    }
    for (const [mode, selected, other] of [
      ['ALL', 'ALL', 'Monday'],
      ['Weekly', 'Friday', 'Thursday'],
      ['Rotate', 'Day2', 'Day1'],
    ] as const) {
      await post('/api/plan/update', { planId, data: { Info: { Mode: mode, RotateDays: 2 } } })
      await page.goto('/#/plans/' + planId + '/okww/' + selected)
      await page.reload()
      await expect(panel.getByRole('combobox').first()).toHaveValue(selected)
      await panel.getByRole('tab', { name: '4C Echo settings' }).click()
      const toggle = panel.getByRole('checkbox', { name: /Override/ }).first()
      if (mode === 'Weekly') {
        await page.route(
          '**/api/plan/update',
          route => route.fulfill({ json: { code: 400, message: 'Plan save rejected' } }),
          { times: 1 }
        )
        await toggle.check()
        await expect(panel.getByRole('alert')).toContainText('Plan save rejected')
        await page.getByRole('menuitem', { name: /Managed scripts/ }).click()
        const dialog = page.getByRole('dialog')
        await expect(dialog).toBeVisible()
        await dialog.getByRole('button', { name: 'Keep editing' }).click()
        await expect(page).toHaveURL(new RegExp(planId))
        await panel.getByRole('button', { name: 'Retry' }).click()
      } else {
        await toggle.check()
      }
      await expect.poll(async () => Object.keys(await read(selected))).toContain('Teleport to Boss')
      expect(await read(other)).not.toHaveProperty('Teleport to Boss')
      await toggle.uncheck()
      await expect
        .poll(async () => Object.keys(await read(selected)))
        .not.toContain('Teleport to Boss')
      if (mode === 'Rotate') {
        await page.route(
          '**/api/plan/update',
          route => route.fulfill({ json: { code: 400, message: 'Plan save rejected' } }),
          { times: 1 }
        )
        await toggle.check()
        await expect(panel.getByRole('alert')).toContainText('Plan save rejected')
        await panel.getByRole('combobox').first().selectOption(other)
        const discard = page.getByRole('dialog')
        await discard.getByRole('button', { name: 'OK', exact: true }).click()
        await expect(panel.getByRole('combobox').first()).toHaveValue(other)
        await page.getByRole('menuitem', { name: /Managed scripts/ }).click()
        await expect(page).toHaveURL(/#\/scripts$/)
        expect(await read(selected)).not.toHaveProperty('Teleport to Boss')
        await page.goto('/#/plans/' + planId + '/okww/' + selected)
      }
      await panel.getByRole('button', { name: 'Quick settings' }).click()
      await expect(
        panel.getByRole('table').getByRole('button', { name: 'Detailed configuration' })
      ).toHaveCount(mode === 'ALL' ? 1 : mode === 'Weekly' ? 7 : 2)
      const first = panel.getByRole('table').getByRole('spinbutton').first()
      await expect(first).toHaveValue('1')
      await first.fill('7')
      await first.blur()
      const firstDay = mode === 'ALL' ? 'ALL' : mode === 'Weekly' ? 'Monday' : 'Day1'
      await expect
        .poll(async () => {
          const snapshot = await post('/api/plan/get', { planId })
          return snapshot.data[planId][firstDay].Key.WhichTacetSuppressionToFarm
        })
        .toBe(7)
    }
    await app.evidence('okww-plan')
  })
})

test.describe('@plan-save-recovery', () => {
  for (const adapter of [{ type: 'OkNtePlan', route: 'oknte', endpoint: 'save' }]) {
    test(`${adapter.type} can discard details after a persistent save error`, async ({
      app,
      page,
    }) => {
      const created = await (
        await page.request.post(`${backend}/api/plan/add`, { data: { type: adapter.type } })
      ).json()
      await app.goto(`/plans/${created.planId}/${adapter.route}/Monday`)
      await page.route(`**/${adapter.route}/plan/${adapter.endpoint}`, route =>
        route.request().method() !== 'POST'
          ? route.continue()
          : route.fulfill({ json: { code: 400, status: 'error', message: 'Plan save rejected' } })
      )
      const edit = page.locator('.override-editor')
      await edit.getByRole('button', { pressed: false }).first().click()
      await expect(edit.getByText('Plan save rejected', { exact: false })).toBeVisible()
      await expect(edit.getByRole('button', { pressed: true }).first()).toBeEnabled()
      await page.getByRole('button', { name: 'Back', exact: true }).click()
      await expect(edit).toBeVisible()
      await edit.getByRole('button', { name: 'Discard and return', exact: true }).click()
      await expect(page).toHaveURL(new RegExp(`/plans\\?planId=${created.planId}$`))
      await expect(edit).toHaveCount(0)
    })
  }
})
