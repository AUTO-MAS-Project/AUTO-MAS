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
    let alphaTag = 'Alpha plugin label'
    let updateTagsOnRefresh = false
    const refreshTaskId = '3a3963c6-a5cd-4931-aeca-9ea5992cbb41'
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
              pluginName: 'general_emulator_adapter',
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
          data: Object.fromEntries(
            targets.map(({ uid, name }) => [
              uid,
              {
                info: { name },
                ui: {
                  tag: { text: uid === ids[0].uid ? alphaTag : name + ' plugin label' },
                  in_use: uid === ids[2].uid,
                  hints:
                    uid === ids[1].uid
                      ? {
                          action: [
                            {
                              field: 'refresh',
                              editable: true,
                              cancellable: false,
                              state: TriggerUiState.IDLE,
                            },
                          ],
                        }
                      : undefined,
                },
              },
            ])
          ),
        },
      })
    )
    await page.route('**/api/games/update', route => {
      expect(route.request().postDataJSON()).toEqual({
        gameId: ids[1].uid,
        data: { action: { refresh: true } },
      })
      if (updateTagsOnRefresh) {
        updateTagsOnRefresh = false
        // Simulate the plugin's fresh snapshot in a different host order.
        targets = [...ids].reverse()
        alphaTag = 'Alpha label after device refresh'
      }
      return route.fulfill({
        json: { code: 200, triggerTasks: { 'action.refresh': refreshTaskId } },
      })
    })
    await page.route('**/api/background_tasks/get', route =>
      route.fulfill({ json: { code: 200, data: { state: 'succeeded' } } })
    )

    await page.setViewportSize({ width: 1500, height: 900 })
    await app.goto('/games')
    const rail = page.getByRole('tablist', { name: 'Emulator / Client' })
    const labels = rail.locator('.rail-item-name')
    const alpha = rail.getByRole('tab', { name: /^Demo Alpha/ })
    const bravo = rail.getByRole('tab', { name: /^Demo Bravo/ })
    const charlie = rail.getByRole('tab', { name: /^Demo Charlie/ })
    const alphaBadge = alpha.locator('.rail-plugin-tag')
    await expect(labels).toHaveText(ids.map(target => target.name))
    await expect(alphaBadge).toHaveText(alphaTag)
    await expect(charlie.locator('.rail-single-badge')).toBeVisible()
    await expect(charlie.locator('.rail-plugin-tag')).toHaveCount(0)
    await bravo.click()
    await alpha.dragTo(bravo, { targetPosition: { x: 60, y: 45 } })
    await expect(labels).toHaveText(ids.map(target => target.name))
    await alpha.locator('.rail-grip').dragTo(bravo, { targetPosition: { x: 60, y: 45 } })
    await expect(labels).toHaveText([ids[1], ids[0], ...ids.slice(2)].map(target => target.name))
    await expect(bravo).toHaveAttribute('aria-selected', 'true')
    await expect(alphaBadge).toHaveText(alphaTag)
    await alpha.press('Alt+ArrowDown')
    const reordered = [ids[1], ids[2], ids[0], ...ids.slice(3)]
    await expect(labels).toHaveText(reordered.map(target => target.name))
    await expect(alpha).toBeFocused()
    await expect(alphaBadge).toHaveText(alphaTag)

    const search = page.getByRole('textbox', { name: /Filter by name/ })
    await search.fill('Paired')
    const filteredOrder = [ids[1], ids[0]]
    await expect(labels).toHaveText(filteredOrder.map(target => target.name))
    await expect(alpha).not.toHaveAttribute('aria-keyshortcuts', /Alt/)
    await alpha.dragTo(bravo, { targetPosition: { x: 60, y: 45 } })
    await expect(alpha.locator('.rail-grip')).toHaveCount(0)
    await alpha.press('Alt+ArrowUp')
    await expect(labels).toHaveText(filteredOrder.map(target => target.name))
    await search.clear()
    await expect(labels).toHaveText(reordered.map(target => target.name))

    updateTagsOnRefresh = true
    await expect(alphaBadge).toHaveText('Alpha label after device refresh')
    await expect(labels).toHaveText(reordered.map(target => target.name))
    await expect(bravo).toHaveAttribute('aria-selected', 'true')
    await expect(charlie.locator('.rail-single-badge')).toBeVisible()
    await expect(charlie.locator('.rail-plugin-tag')).toHaveCount(0)

    // 拖动中刷新移除了前面的目标，旧下标不能把另一个目标移到末尾。
    const delta = rail.getByRole('tab', { name: /^Demo Delta/ })
    const foxtrot = rail.getByRole('tab', { name: /^Demo Foxtrot/ })
    await delta.locator('.rail-grip').hover()
    await page.mouse.down()
    await delta.hover({ position: { x: 50, y: 40 } })
    const renamedBravo = { ...ids[1], name: 'Demo Bravo refreshed' }
    targets = [ids[0], renamedBravo, ...ids.slice(3)]
    await expect(page.getByRole('heading', { name: renamedBravo.name })).toBeVisible()
    await foxtrot.hover({ position: { x: 60, y: 50 } })
    await expect(labels.last()).toHaveText(ids[3].name)
    await page.mouse.up()
    await expect(labels).toHaveText(
      [renamedBravo, ids[0], ...ids.slice(3)].map(target => target.name)
    )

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
    let active: string | undefined
    function hints(fields: string[], running?: string) {
      return fields.map(field => ({
        field,
        component: 'button',
        description: field === 'repair_cache' ? 'Repair cache' : undefined,
        editable: active === undefined,
        cancellable: false,
        state: running === field ? 'busy' : 'idle',
      }))
    }
    await page.route('**/api/games/types', route =>
      route.fulfill({
        json: {
          code: 200,
          data: [
            {
              type: 'test_emulator',
              name: 'Test Emulator Adapter',
              configType: 'TestGame',
              kind: 'emulator',
              pluginName: 'test_emulator_adapter',
              defaults: {},
              hints: [],
            },
          ],
        },
      })
    )
    await page.route('**/api/games/get', route =>
      route.fulfill({
        json: {
          code: 200,
          order: [{ uid: gameId, type: 'TestGame' }],
          data: {
            [gameId]: {
              info: { name: 'Device action fixture' },
              ui: { hints: { action: hints(['create_instance']) } },
              devices: {
                order: [deviceId, otherId].map(uid => ({ uid, type: 'TestDevice' })),
                data: {
                  [deviceId]: {
                    info: { name: 'First device', status: 0 },
                    ui: {
                      hints: {
                        action: hints(
                          ['close', 'show', 'hide', 'minimize', 'repair_cache'],
                          active
                        ),
                      },
                    },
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
    await page.route('**/api/games/device/update', route => {
      const command = route.request().postDataJSON()
      expect(command.gameId).toBe(gameId)
      expect(command.deviceId).toBe(deviceId)
      const [field] = Object.keys(command.data.action)
      expect(command.data).toEqual({ action: { [field]: true } })
      expect(['show', 'hide', 'repair_cache']).toContain(field)
      active = field
      return route.fulfill({ json: { code: 200, triggerTasks: { [`action.${field}`]: taskId } } })
    })
    await page.route('**/api/background_tasks/get', route =>
      route.fulfill({ json: { code: 200, data: { state: active ? 'running' : 'succeeded' } } })
    )

    await app.goto('/games')
    const row = page.getByRole('row').filter({ hasText: 'First device' })
    const more = row.getByRole('button', { name: 'More', exact: true })
    const close = row.getByRole('button', { name: 'Stop', exact: true })
    const open = page
      .getByRole('row')
      .filter({ hasText: 'Other device' })
      .getByRole('button', {
        name: /Start|Open/,
      })
    await expect(row.getByRole('button', { name: 'Show', exact: true })).toHaveCount(0)
    await more.click()
    await page.getByRole('menuitem', { name: 'Show', exact: true }).click()
    await expect(more).toHaveAttribute('aria-busy', 'true')
    await expect(more).toHaveAttribute('title', 'Show')
    await expect(page.getByRole('button', { name: 'Cancel operation', exact: true })).toHaveCount(0)
    await expect(close).toBeDisabled()
    await expect(open).toBeDisabled()
    await expect(page.getByRole('button', { name: /Create instance$/ })).toBeDisabled()
    await more.click()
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
    await expect(more).toHaveAttribute('aria-busy', 'true')
    await expect(more).toHaveAttribute('title', 'Hide')
    await expect(close).toBeDisabled()
    active = undefined
    await expect(open).toBeEnabled()
    await expect(more).toHaveAttribute('aria-busy', 'false')

    // 插件自定义命令从设备声明中取名，沿用同一入口、忙碌状态和互斥规则。
    await more.click()
    await page.getByRole('menuitem', { name: 'Repair cache', exact: true }).click()
    await expect(more).toHaveAttribute('title', 'Repair cache')
    await expect(close).toBeDisabled()
    await expect(open).toBeDisabled()
    active = undefined
    await expect(more).toHaveAttribute('aria-busy', 'false')
  })

  test('creates and edits a generic emulator target through the public UI', async ({
    app,
    page,
  }) => {
    await app.goto('/games')
    await expect(page.getByRole('heading', { name: 'Game management' })).toBeVisible()
    await page
      .locator('header')
      .getByRole('button', { name: /Add game$/ })
      .click()
    const dialog = page.getByRole('dialog')
    await dialog.locator('.ant-select').first().click()
    await page
      .locator('.ant-select-dropdown:visible')
      .getByText('General Emulator Adapter', { exact: true })
      .click()
    await dialog
      .getByLabel('Name', { exact: true })
      .getByRole('textbox')
      .fill('Isolated generic emulator')
    await dialog.getByRole('button', { name: 'OK', exact: true }).click()
    await expect(dialog).not.toBeVisible()
    const tab = page.getByRole('tab', { name: /^Isolated generic emulator\b/ })
    await expect(tab).toBeVisible()
    await page.reload()
    await expect(tab).toBeVisible()
    const panel = page.locator('.target-workspace')
    await expect(panel.getByRole('region', { name: 'Devices', exact: true })).toBeVisible()
    const game = await page.request.post(
      `http://127.0.0.1:${process.env.AUTO_MAS_E2E_BACKEND_PORT ?? '36174'}/api/games/get`,
      { data: {} }
    )
    const configUid = (await game.json()).order[0].uid
    const taskId = '47b17e9c-e285-4ef7-9002-676643210883'
    let busy = true
    const listGames = '**/api/games/get'
    await page.route(listGames, async route => {
      const response = await route.fetch()
      const payload: GameGetOut = await response.json()
      const hint = payload.data?.[configUid]?.ui?.hints?.action?.find(
        hint => hint.field === 'refresh'
      )
      expect(hint).toBeDefined()
      if (hint && busy) {
        hint.cancellable = true
        hint.state = TriggerUiState.BUSY
        hint.editable = false
      }
      await route.fulfill({ headers: { 'Access-Control-Allow-Origin': '*' }, json: payload })
    })
    await app.goto('/settings')
    await app.goto('/games')
    await page.reload()
    const cancel = panel.getByRole('button', { name: 'Cancel operation', exact: true })
    await expect(cancel).toBeVisible()
    await expect(panel.getByRole('button', { name: 'Refresh devices' })).toHaveCount(0)
    await page.route(
      '**/api/games/update',
      route => {
        expect(route.request().postDataJSON()).toEqual({
          gameId: configUid,
          data: { action: { refresh: false } },
        })
        busy = false
        return route.fulfill({ json: { code: 200, triggerTasks: { 'action.refresh': taskId } } })
      },
      { times: 1 }
    )
    await cancel.click()
    await expect(cancel).not.toBeVisible()
    await page.unroute(listGames)
    await panel.getByRole('button', { name: /Game configuration/ }).click()
    await panel
      .getByLabel('Name', { exact: true })
      .getByRole('textbox')
      .fill('Updated generic emulator')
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
    // SRC 只绑定托管级模拟器。用支持账号独立绑定的通用脚本验证覆盖关系。
    const script = await post('/api/scripts/add', { type: 'General' })
    const account = await post('/api/scripts/user/add', { scriptId: script.scriptId })
    await post('/api/scripts/update', {
      scriptId: script.scriptId,
      data: { Game: { Enabled: true }, game: { game_id: defaultId, device_id: '-' } },
    })
    await post('/api/scripts/user/update', {
      scriptId: script.scriptId,
      userId: account.userId,
      data: { game: { game_id: overrideId, device_id: '-' } },
    })
    await app.goto(`/scripts/${script.scriptId}/users/${account.userId}/edit/general`)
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
    await expect(
      panel.getByRole('button', { name: /add device connection|create instance/i })
    ).toHaveCount(0)
    await app.evidence('games-windows-tab-dark')
    await post('/api/scripts/delete', { scriptId: script.scriptId })
    await post('/api/games/delete', { gameId: overrideId })
    await post('/api/games/delete', { gameId: windows.order[0].uid })
  })
})
