import { expect, test } from './fixtures'

type Demo15Record = {
  uid: string
  info: { plugin_name: string; source: string; enabled: boolean; state: string }
  frontend: {
    activationId: string
    revision: string
    pages: Record<string, Record<string, { entry: string; panelApi: number; styles?: string[] }>>
  } | null
}

const backend = `http://127.0.0.1:${process.env.AUTO_MAS_E2E_BACKEND_PORT ?? 36174}`

test.describe('@plugins @plugin-dynamic-ui demo15 dynamic UI end-to-end', () => {
  test.skip(
    process.env.AUTO_MAS_E2E_IN_PLACE === '1' || process.env.AUTO_MAS_E2E_REAL === '1',
    'Demo15 is staged by the isolated browser profile'
  )

  test('persists declarative and native Vue plan edits and revokes the panel on disable', async ({
    app,
    page,
  }) => {
    await expect
      .poll(
        async () => {
          const response = await page.request.get(`${backend}/api/core/health`)
          return response.ok() ? (await response.json()).businessStatus : response.status()
        },
        { timeout: 30_000 }
      )
      .toBe('ready')

    const post = async <T = unknown>(endpoint: string, data: object): Promise<T> => {
      const response = await page.request.post(`${backend}${endpoint}`, { data })
      await expect(response).toBeOK()
      const body: T & { code: number; message: string } = await response.json()
      expect(body.code, `${endpoint}: ${body.message}`).toBe(200)
      return body
    }
    const getDemo15 = async () => {
      const { data } = await post<{ data: Record<string, Demo15Record> }>(
        '/api/plugin_registry/get',
        {}
      )
      return Object.values(data).find(record => record.info.plugin_name === 'demo15')
    }

    await expect.poll(getDemo15).toMatchObject({
      info: { source: 'local', enabled: false, state: 'disabled' },
    })
    const record = (await getDemo15())!
    const command = async (field: 'enable' | 'disable') => {
      const { data: taskId } = await post<{ data: string }>('/api/config/triggers/write', {
        configUid: record.uid,
        group: 'info',
        field,
        value: true,
      })
      await expect
        .poll(
          async () => {
            const { data } = await post<{ data: { state: string } }>(
              '/api/config/triggers/result',
              {
                taskId,
              }
            )
            return data
          },
          { message: `demo15 ${field} trigger` }
        )
        .toMatchObject({ state: 'succeeded' })
    }

    let scriptId: string | undefined
    let planId: string | undefined
    try {
      await command('enable')
      await expect.poll(getDemo15).toMatchObject({
        info: { enabled: true, state: 'enabled' },
        frontend: {
          activationId: expect.stringMatching(/\S/),
          pages: { plan: { web: { entry: 'plan.js', panelApi: 2, styles: ['plan.css'] } } },
        },
      })

      await test.step('Save and reload the declarative script editor', async () => {
        const script = await post<{ scriptId: string }>('/api/scripts/add', { type: 'Demo15' })
        scriptId = script.scriptId
        await app.goto(`/scripts/${scriptId}/edit/plugin/Demo15`)

        const form = page.getByRole('region', { name: 'Plugin settings', exact: true })
        const openRunSettings = async () => {
          await form.getByRole('button', { name: 'Next', exact: true }).click()
          await form.getByRole('button', { name: /^(Run|Run configuration)$/ }).click()
        }
        await expect(form.getByText('Region', { exact: true })).toBeVisible()
        await expect(form.getByText('Profile', { exact: true })).toBeVisible()
        await openRunSettings()
        await expect(form.getByText('Mode', { exact: true })).toBeVisible()
        const retries = form.getByRole('spinbutton')
        await expect(retries).toHaveValue('0')
        await retries.fill('3')
        await form.getByRole('button', { name: 'Complete', exact: true }).click()
        await expect(page.getByText('Settings saved', { exact: true })).toBeVisible()

        await page.reload()
        await openRunSettings()
        await expect(retries).toHaveValue('3')
        await app.evidence('demo15-declarative-script')
      })

      await test.step('Align hero heading and form blocks with 24px horizontal inset', async () => {
        const { userId } = await post<{ userId: string }>('/api/scripts/user/add', {
          scriptId: scriptId!,
        })
        await page.setViewportSize({ width: 1280, height: 900 })
        await app.goto(`/scripts/${scriptId}/users/${userId}/edit/plugin/Demo15`)

        const surface = page.locator('.config-edit-shell__surface')
        const content = page.locator('.config-editor-content')
        const heading = content.locator('.editor-hero-heading')
        const form = content.locator('.plugin-form')
        await expect(heading).toBeVisible()
        await expect(form).toBeVisible()

        await expect(surface).toHaveCSS('padding-left', '16px')
        await expect(surface).toHaveCSS('padding-right', '16px')
        await expect(content).toHaveCSS('padding-left', '8px')
        await expect(content).toHaveCSS('padding-right', '8px')

        const geometry = await surface.evaluate(surfaceEl => {
          const style = getComputedStyle(surfaceEl)
          const rect = surfaceEl.getBoundingClientRect()
          const innerLeft = rect.left + parseFloat(style.borderLeftWidth)
          const innerRight = rect.right - parseFloat(style.borderRightWidth)
          return ['.editor-hero-heading', '.plugin-form'].map(selector => {
            const box = surfaceEl.querySelector(selector)!.getBoundingClientRect()
            return {
              leftInset: Math.round(box.left - innerLeft),
              rightInset: Math.round(innerRight - box.right),
            }
          })
        })
        expect(geometry).toEqual([
          { leftInset: 24, rightInset: 24 },
          { leftInset: 24, rightInset: 24 },
        ])
        await app.evidence('demo15-account-editor-padding')

        await page.setViewportSize({ width: 768, height: 900 })
        await expect(surface).toHaveCSS('padding-left', '12px')
        await expect(content).toHaveCSS('padding-left', '0px')
        const overflow = await surface.evaluate(el => el.scrollWidth - el.clientWidth)
        expect(overflow).toBeLessThanOrEqual(1)
        await page.setViewportSize({ width: 1280, height: 900 })
      })

      await test.step('Show centered native GUI session modal without blocking 32px title bar', async () => {
        const stopBodies: unknown[] = []
        const userGetRoute = async (route: Parameters<Parameters<typeof page.route>[1]>[0]) => {
          const response = await route.fetch()
          const body = await response.json()
          if (body?.editor) body.editor.nativeSession = 'config'
          await route.fulfill({ response, json: body })
        }
        const dispatchStartRoute = async (
          route: Parameters<Parameters<typeof page.route>[1]>[0]
        ) => {
          await route.fulfill({
            status: 200,
            contentType: 'application/json',
            body: JSON.stringify({ code: 200, message: 'ok', taskId: 'e2e-native-session' }),
          })
        }
        const dispatchStopRoute = async (
          route: Parameters<Parameters<typeof page.route>[1]>[0]
        ) => {
          stopBodies.push(route.request().postDataJSON())
          await route.fulfill({
            status: 200,
            contentType: 'application/json',
            body: JSON.stringify({ code: 200, message: 'ok' }),
          })
        }

        await page.route('**/api/scripts/user/get', userGetRoute)
        await page.route('**/api/dispatch/start', dispatchStartRoute)
        await page.route('**/api/dispatch/stop', dispatchStopRoute)
        try {
          await page.reload()
          const openBtn = page.getByRole('button', { name: /Demo15/i })
          await expect(openBtn).toBeVisible()
          await openBtn.click()

          const dialog = page.locator('.native-gui-session-modal-wrap .ant-modal-content')
          await expect(dialog).toBeVisible()
          await expect(dialog.locator('.ant-modal-close')).toHaveCount(0)
          const finishBtn = dialog.getByRole('button', { name: 'Save and close', exact: true })
          await expect(finishBtn).toBeVisible()

          // Esc 与点击遮罩都不能误关会话弹窗
          await page.keyboard.press('Escape')
          await expect(dialog).toBeVisible()
          await page.mouse.click(24, 120)
          await expect(dialog).toBeVisible()

          // 校验弹窗水平居中、所属遮罩存在，且若存在 32px Electron 标题栏则不拦截标题栏点击
          const layoutCheck = await page.evaluate(() => {
            const wrap = document.querySelector('.native-gui-session-modal-wrap')
            const content = wrap?.querySelector('.ant-modal-content')
            const mask = wrap?.closest('.ant-modal-root')?.querySelector('.ant-modal-mask')
            if (!wrap || !content || !mask) return { ok: false, reason: 'missing modal elements' }
            const rect = content.getBoundingClientRect()
            const centerDelta = Math.abs(rect.left + rect.width / 2 - window.innerWidth / 2)
            const titleBar = document.querySelector('.title-bar')
            const maskTop = Math.round(mask.getBoundingClientRect().top)
            if (titleBar) {
              const hit = document.elementFromPoint(80, 16)
              return {
                ok: centerDelta <= 2 && maskTop >= 32 && Boolean(hit && titleBar.contains(hit)),
                centerDelta,
                maskTop,
              }
            }
            return { ok: centerDelta <= 2, centerDelta, maskTop }
          })
          expect(layoutCheck.ok, JSON.stringify(layoutCheck)).toBe(true)

          await app.evidence('demo15-native-gui-session-modal')
          await finishBtn.click()
          await expect(dialog).toBeHidden()
          expect(stopBodies).toEqual([{ taskId: 'e2e-native-session', nativeConfigAction: 'save' }])
        } finally {
          await page.unroute('**/api/scripts/user/get', userGetRoute)
          await page.unroute('**/api/dispatch/start', dispatchStartRoute)
          await page.unroute('**/api/dispatch/stop', dispatchStopRoute)
        }
      })

      const assetUrl = await test.step('Save and reload the native Vue plan panel', async () => {
        const plan = await post<{ planId: string }>('/api/plan/add', { type: 'Demo15PlanConfig' })
        planId = plan.planId
        await app.goto(`/plans?planId=${planId}`)

        await expect(page.locator('iframe')).toHaveCount(0)
        const panel = page.locator(
          '.mas-plugin-root[data-plugin-id="demo15"][data-plugin-page="plan"]'
        )
        await expect(panel).toBeVisible()

        const current = (await getDemo15())!
        const entryUrl = `${backend}/api/plugin/demo15/ui/${current.frontend!.revision}/plan.js`
        await expect(await page.request.get(entryUrl)).toBeOK()

        const first = panel.locator('[data-group="First"]')
        const count = first.getByRole('spinbutton', { name: 'Count', exact: true })
        const enabled = first.getByRole('switch', { name: 'Enabled', exact: true })
        const save = panel.getByRole('button', { name: 'Save', exact: true })
        await expect(count).toHaveValue('1')
        await expect(enabled).toBeChecked()
        await expect(save).toBeEnabled()

        await count.fill('5')
        await enabled.click()
        await expect(enabled).not.toBeChecked()
        await save.click()
        await expect(panel.getByRole('status')).toHaveText('Saved')

        await page.reload()
        await expect(count).toHaveValue('5')
        await expect(enabled).toBeEnabled()
        await expect(enabled).not.toBeChecked()
        await app.evidence('demo15-wheel-plan')
        return entryUrl
      })

      await command('disable')
      expect((await page.request.get(assetUrl)).status()).toBe(404)
      const scripts = await post<{ index: { uid: string }[] }>('/api/scripts/get', {})
      const plans = await post<{ index: { uid: string }[] }>('/api/plan/get', {})
      expect(scripts.index.map(item => item.uid)).not.toContain(scriptId)
      expect(plans.index.map(item => item.uid)).not.toContain(planId)
    } finally {
      if ((await getDemo15())?.info.enabled) {
        if (planId) await post('/api/plan/delete', { planId })
        if (scriptId) await post('/api/scripts/delete', { scriptId })
        await command('disable')
      }
    }
  })
})
