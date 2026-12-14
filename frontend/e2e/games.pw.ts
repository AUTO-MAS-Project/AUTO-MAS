import { expect, test } from './fixtures'
import { writeFile } from 'node:fs/promises'
import type { GameGetOut } from '../src/api/models/GameGetOut'
import { TriggerUiState } from '../src/api/models/TriggerUiState'

// 用户通过游戏页签登记连接后必须可刷新回读；这里不启动作者机器上的模拟器。
test.describe('@games game targets', () => {
  test('reorders game targets and remembers the display order after reload', async ({
    app,
    page,
  }) => {
    const ids = ['Alpha', 'Bravo', 'Charlie', 'Delta', 'Echo', 'Foxtrot'].map((name, index) => ({
      name: `Demo ${name}${index < 2 ? ' Paired' : ''}`,
      uid: `46236c77-b64e-4e72-be14-ecaefeb2393${index}`,
    }))
    let targets = ids
    await page.route('**/api/games/types', route =>
      route.fulfill({
        json: {
          code: 200,
          data: [
            {
              type: 'general_emulator',
              name: 'General Emulator Adapter',
              configType: 'GeneralGame',
              kind: 'emulator',
            },
          ],
        },
      })
    )
    await page.route('**/api/games/get', route =>
      route.fulfill({
        json: {
          code: 200,
          order: targets.map(({ uid }) => ({ uid, type: 'GeneralGame' })),
          data: Object.fromEntries(targets.map(({ uid, name }) => [uid, { info: { name } }])),
        },
      })
    )

    await page.setViewportSize({ width: 1500, height: 900 })
    await app.goto('/games')
    const rail = page.getByRole('tablist', { name: 'Emulator / Client' })
    const labels = rail.locator('.rail-item-name')
    const alpha = rail.getByRole('tab', { name: /^Demo Alpha/ })
    const bravo = rail.getByRole('tab', { name: /^Demo Bravo/ })
    await expect(labels).toHaveText(ids.map(target => target.name))
    await bravo.click()
    await alpha.dragTo(bravo, { targetPosition: { x: 60, y: 45 } })
    await expect(labels).toHaveText([ids[1], ids[0], ...ids.slice(2)].map(target => target.name))
    await expect(bravo).toHaveAttribute('aria-selected', 'true')

    const search = page.getByRole('textbox', { name: /Filter by name/ })
    await search.fill('Paired')
    const filteredOrder = [ids[1], ids[0]]
    await expect(labels).toHaveText(filteredOrder.map(target => target.name))
    await expect(alpha).not.toHaveAttribute('aria-keyshortcuts', /Alt/)
    await alpha.dragTo(bravo, { targetPosition: { x: 60, y: 45 } })
    await alpha.press('Alt+ArrowDown')
    await expect(labels).toHaveText(filteredOrder.map(target => target.name))
    await search.clear()
    await expect(labels).toHaveText([ids[1], ids[0], ...ids.slice(2)].map(target => target.name))
    await alpha.press('Alt+ArrowDown')
    const reordered = [ids[1], ids[2], ids[0], ...ids.slice(3)]
    await expect(labels).toHaveText(reordered.map(target => target.name))
    await expect(alpha).toBeFocused()

    const newTarget = { uid: '46236c77-b64e-4e72-be14-ecaefeb23939', name: 'Demo Golf' }
    targets = [newTarget, ...ids.filter(target => target !== ids[2])]
    const survivingOrder = [...reordered.filter(target => target !== ids[2]), newTarget]
    await page.reload()
    await expect(labels).toHaveText(survivingOrder.map(target => target.name))
    await expect(bravo).toHaveAttribute('aria-selected', 'true')

    await page.setViewportSize({ width: 1050, height: 900 })
    await page.locator('.narrow-target-select').click()
    await expect(
      page.locator('.ant-select-dropdown:visible .ant-select-item-option-content')
    ).toHaveText(survivingOrder.map(target => `${target.name} (0/0)`))
  })

  test('shows activity on the exact device action and disables competing controls', async ({
    app,
    page,
  }) => {
    const gameId = '46236c77-b64e-4e72-be14-ecaefeb2393c'
    const deviceId = '54b0e3aa-5d95-42cc-905f-2f619491720f'
    const otherId = '20486298-6ca1-4e55-8f91-1fb8b009e7b7'
    const taskId = 'c80cf662-ea2f-40d3-8197-7b9f65dba1cc'
    let active: 'show' | 'hide' | undefined
    function hints(fields: string[], running?: string) {
      return fields.map(field => ({
        field,
        editable: active === undefined,
        state: running === field ? 'busy' : 'idle',
      }))
    }
    await page.route('**/api/games/get', route =>
      route.fulfill({
        json: {
          code: 200,
          order: [{ uid: gameId, type: 'GeneralGame' }],
          data: {
            [gameId]: {
              info: { name: 'Device action fixture' },
              ui: { hints: { action: hints(['refresh', 'create_instance']) } },
              devices: {
                order: [deviceId, otherId].map(uid => ({ uid, type: 'GeneralDevice' })),
                data: {
                  [deviceId]: {
                    info: { name: 'First device', status: 0 },
                    ui: { hints: { action: hints(['close', 'show', 'hide', 'minimize'], active) } },
                  },
                  [otherId]: {
                    info: { name: 'Other device', status: 1 },
                    ui: { hints: { action: hints(['open']) } },
                  },
                },
              },
            },
          },
        },
      })
    )
    await page.route('**/api/config/triggers/write', route => {
      const command = route.request().postDataJSON()
      expect(command.configUid).toBe(deviceId)
      expect(command.group).toBe('action')
      expect(command.value).toBe(true)
      expect(['show', 'hide']).toContain(command.field)
      active = command.field
      return route.fulfill({ json: { code: 200, data: taskId } })
    })
    await page.route('**/api/config/triggers/active', route =>
      route.fulfill({ json: { code: 200, data: [] } })
    )
    await page.route('**/api/config/triggers/result', route =>
      route.fulfill({ json: { code: 200, data: { state: active ? 'running' : 'succeeded' } } })
    )

    await app.goto('/games')
    const row = page.getByRole('row').filter({ hasText: 'First device' })
    const show = row.getByRole('button', { name: 'Show', exact: true })
    const close = row.getByRole('button', { name: 'Stop', exact: true })
    const open = page
      .getByRole('row')
      .filter({ hasText: 'Other device' })
      .getByRole('button', {
        name: /Start|Open/,
      })
    const refresh = page.getByRole('button', { name: /Refresh/ })
    await show.click()
    await expect(show).toHaveClass(/ant-btn-loading/)
    await expect(close).toBeDisabled()
    await expect(open).toBeDisabled()
    await expect(refresh).toBeDisabled()
    await expect(page.getByRole('button', { name: /Add device connection/i })).toBeDisabled()
    await row.getByRole('button', { name: /More/ }).hover()
    const hide = page.getByRole('menuitem', { name: 'Hide', exact: true })
    await expect(hide).toHaveAttribute('aria-disabled', 'true')
    await expect(page.getByRole('menuitem', { name: 'Minimize', exact: true })).toHaveAttribute(
      'aria-disabled',
      'true'
    )

    active = undefined
    await expect(close).toBeEnabled()
    await expect(hide).not.toHaveAttribute('aria-disabled', 'true')
    await hide.click()
    await expect(row.getByRole('button', { name: /\bHide\b/ })).toHaveClass(/ant-btn-loading/)
    await expect(close).toBeDisabled()
    active = undefined
    await expect(open).toBeEnabled()
  })

  test('creates and edits a generic emulator target through the public UI', async ({
    app,
    page,
  }) => {
    await app.goto('/games')
    await expect(page.getByRole('heading', { name: 'Game management' })).toBeVisible()
    await page
      .locator('header')
      .getByRole('button', { name: /Add game target/ })
      .click()
    const dialog = page.getByRole('dialog')
    await dialog.locator('.ant-select').first().click()
    await page
      .locator('.ant-select-dropdown:visible')
      .getByText('General Emulator Adapter', { exact: true })
      .click()
    await dialog.getByLabel('Name', { exact: true }).fill('Isolated generic emulator')
    await dialog.getByRole('button', { name: 'OK', exact: true }).click()
    await expect(dialog).not.toBeVisible()
    const tab = page.getByRole('tab', { name: /^Isolated generic emulator\b/ })
    await expect(tab).toBeVisible()
    await page.reload()
    await expect(tab).toBeVisible()
    const panel = page.locator('.target-workspace')
    await expect(panel.getByRole('heading', { name: 'Devices', exact: true })).toBeVisible()
    const game = await page.request.post(
      `http://127.0.0.1:${process.env.AUTO_MAS_E2E_BACKEND_PORT ?? '36174'}/api/games/get`,
      { data: {} }
    )
    const configUid = (await game.json()).order[0].uid
    const taskId = '47b17e9c-e285-4ef7-9002-676643210883'
    let busy = true
    const listOperations = '**/api/config/triggers/active'
    const listGames = '**/api/games/get'
    await page.route(listOperations, route =>
      route.fulfill({
        json: {
          code: 200,
          data: busy
            ? [{ taskId, configUid, group: 'action', field: 'refresh', cancelling: false }]
            : [],
        },
      })
    )
    await page.route(listGames, async route => {
      const response = await route.fetch()
      const payload: GameGetOut = await response.json()
      const hint = payload.data?.[configUid]?.ui?.hints?.action?.find(
        hint => hint.field === 'refresh'
      )
      expect(hint).toBeDefined()
      if (hint && busy) {
        hint.state = TriggerUiState.BUSY
        hint.editable = false
      }
      await route.fulfill({ headers: { 'Access-Control-Allow-Origin': '*' }, json: payload })
    })
    await app.goto('/settings')
    await app.goto('/games')
    await page.reload()
    const refresh = panel.getByRole('button', { name: /Refresh/i })
    await expect(refresh).toHaveClass(/ant-btn-loading/)
    await page.route('**/api/config/triggers/write', route => {
      expect(route.request().postDataJSON()).toEqual({
        configUid,
        group: 'action',
        field: 'refresh',
        value: false,
      })
      busy = false
      return route.fulfill({ json: { code: 200, data: taskId } })
    })
    await panel
      .getByRole('alert')
      .getByRole('button', { name: /Cancel/ })
      .click()
    await expect(refresh).not.toHaveClass(/ant-btn-loading/)
    await page.unroute('**/api/config/triggers/write')
    await page.unroute(listOperations)
    await page.unroute(listGames)
    await panel.getByRole('button', { name: 'Edit', exact: true }).click()
    await panel.getByLabel('Name', { exact: true }).fill('Updated generic emulator')
    await panel.getByRole('button', { name: 'Save', exact: true }).click()
    await expect(page.getByRole('tab', { name: /^Updated generic emulator\b/ })).toBeVisible()
    const changedOutsidePage = await page.request.post(
      `http://127.0.0.1:${process.env.AUTO_MAS_E2E_BACKEND_PORT ?? '36174'}/api/games/update`,
      { data: { gameId: configUid, data: { info: { name: 'Updated by another client' } } } }
    )
    expect((await changedOutsidePage.json()).code).toBe(200)
    await expect(page.getByRole('tab', { name: /^Updated by another client\b/ })).toBeVisible({
      timeout: 4000,
    })
    const base = `http://127.0.0.1:${process.env.AUTO_MAS_E2E_BACKEND_PORT ?? '36174'}`
    const post = async (route: string, data: object) => {
      const response = await page.request.post(base + route, { data })
      expect(response.ok()).toBe(true)
      const body = await response.json()
      expect(body.code, body.message).toBe(200)
      return body
    }
    const games = await post('/api/games/get', {})
    const defaultId = games.order[0].uid
    const second = await post('/api/games/create', {
      type: 'general_emulator',
      data: { info: { name: 'Account override target' } },
    })
    const overrideId = second.order[0].uid
    const script = await post('/api/scripts/add', { type: 'SRC' })
    const account = await post('/api/scripts/user/add', { scriptId: script.scriptId })
    await post('/api/scripts/update', {
      scriptId: script.scriptId,
      data: { game: { game_id: defaultId, device_id: '-' } },
    })
    await post('/api/scripts/user/update', {
      scriptId: script.scriptId,
      userId: account.userId,
      data: { game: { game_id: overrideId, device_id: '-' } },
    })
    await app.goto(`/scripts/${script.scriptId}/users/${account.userId}/edit/src`)
    await expect(page.locator('.game-binding-card')).toContainText('Account override target')
    await app.evidence('games-account-override-dark')
    await post('/api/games/delete', { gameId: defaultId })
    const savedScript = await post('/api/scripts/get', { scriptId: script.scriptId })
    const savedAccount = await post('/api/scripts/user/get', {
      scriptId: script.scriptId,
      userId: account.userId,
    })
    expect(savedScript.data[script.scriptId].game.game_id).toBe('-')
    expect(savedAccount.data[account.userId].game.game_id).toBe(overrideId)

    const executable = test.info().outputPath('offline-game-fixture.exe')
    await writeFile(executable, '')
    const windows = await post('/api/games/create', {
      type: 'win_process',
      data: { info: { name: 'Offline Windows target', path: executable } },
    })
    await app.goto('/games')
    await page.getByRole('tab', { name: /^Offline Windows target\b/ }).click()
    await expect(panel.getByRole('row').filter({ hasText: 'Offline Windows target' })).toBeVisible()
    await expect(panel.getByRole('button', { name: /add connection/i })).toHaveCount(0)
    await app.evidence('games-windows-tab-dark')
    await post('/api/scripts/delete', { scriptId: script.scriptId })
    await post('/api/games/delete', { gameId: overrideId })
    await post('/api/games/delete', { gameId: windows.order[0].uid })
  })
})
