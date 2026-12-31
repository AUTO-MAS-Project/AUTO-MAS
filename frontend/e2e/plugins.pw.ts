import type { Page } from '@playwright/test'
import type { ElectronAPI } from '../src/core/types/electron'
import type {
  PluginBatchSelection,
  PluginBatchSnapshot,
} from '../electron/services/runtime/pluginConflictReport'
import { expect, test } from './fixtures'

declare global {
  interface Window {
    previewBatch: ElectronAPI['pluginBatchPreview']
    confirmBatch: ElectronAPI['pluginBatchConfirm']
  }
}

const operationId = '01K9T7E000A1B2C3D4E5F6G7H8'
const lock = 'a'.repeat(64)

// 只替换桌面 IPC 边界。草稿、重试、确认、事件到达后的列表回读都走实际页面。
async function batchBridge(page: Page, apply: () => void) {
  const previews: PluginBatchSelection[] = []
  const confirmations: unknown[][] = []
  const batch = { previews, confirmations, reject: false }
  await page.exposeFunction('previewBatch', (selection: PluginBatchSelection) => {
    previews.push(selection)
    if (batch.reject) return { phase: 'failed', operationId, message: 'Preview rejected' }
    const { installs, uninstalls } = selection
    return {
      phase: 'confirm',
      operationId,
      selection,
      plan: {
        operationId,
        choices: [],
        changes: { lockSha256: lock, uninstalls, resolved: [...installs] },
        lifecycle: {
          operationId,
          instanceId: 'test',
          lock,
          digest: 'cleanup-digest',
          enabled: {},
          targets: {},
          items: uninstalls.map(name => ({
            name,
            mounted: false,
            action: 'unload',
            uid: null,
            cleanup: [{ type: 'PluginConfig', uid: 'adapter-settings', digest: 'config-digest' }],
          })),
        },
      },
    } satisfies PluginBatchSnapshot
  })
  await page.exposeFunction('confirmBatch', (...args: unknown[]) => {
    confirmations.push(args)
    apply()
  })
  await page.addInitScript(() => {
    const listeners = new Set<(state: PluginBatchSnapshot) => void>()
    function publish(state: PluginBatchSnapshot) {
      for (const listener of listeners) listener(state)
      return state
    }
    let api: ElectronAPI | undefined
    Object.defineProperty(window, 'electronAPI', {
      configurable: true,
      get: () => api,
      set(base: ElectronAPI) {
        api = {
          ...base,
          pluginBatchStatus: async () => ({ available: true, snapshot: { phase: 'idle' } }),
          onPluginBatch(callback) {
            listeners.add(callback)
            return () => listeners.delete(callback)
          },
          pluginBatchPreview: async selection => publish(await window.previewBatch(selection)),
          async pluginBatchConfirm(...args) {
            await window.confirmBatch(...args)
            publish({ phase: 'done' })
          },
          async pluginBatchCancel() {
            publish({ phase: 'cancelled' })
          },
        }
      },
    })
  })
  return batch
}

async function previewChanges(page: Page) {
  await page.getByRole('button', { name: 'Preview plugin changes (1)', exact: true }).click()
  const dialog = page.getByRole('dialog')
  await dialog.getByRole('button', { name: 'Preview changes', exact: true }).click()
  return dialog
}

test.describe('@plugins plugin foundation', () => {
  const refreshEndpoint = '**/api/plugin_catalog/refresh?*'
  // 插件中心的三个页签、市场卡片与已安装行；文字定位，不依赖表格结构。
  const centerTab = (page: Page, name: 'Installed' | 'Market' | 'Updates') =>
    page.locator('.plugin-center .ant-segmented-item').filter({ hasText: new RegExp(`^${name}`) })
  const marketCard = (page: Page, name: string) =>
    page.locator('.market-card').filter({ hasText: name })
  const installedRow = (page: Page, name: string | RegExp) =>
    page.locator('.installed-card').filter({ hasText: name })

  test.beforeEach(async ({ page }) => {
    await page.route(refreshEndpoint, route => route.fulfill({ json: { code: 200 } }))
  })

  test('shows local market entries while the catalog refreshes on entry', async ({ app, page }) => {
    const uid = '47b17e9c-e285-4ef7-9002-676643210882'
    let version = '1.0'
    let refreshes = 0
    let releaseRefresh: (() => void) | undefined
    const refreshGate = new Promise<void>(resolve => {
      releaseRefresh = resolve
    })
    await page.route('**/api/plugin_catalog/get?*', route =>
      route.fulfill({
        json: {
          code: 200,
          order: [{ uid, type: 'PluginMeta' }],
          data: { [uid]: { uid, info: { display_name: 'Test adapter', version } } },
        },
      })
    )
    await page.route(refreshEndpoint, async route => {
      refreshes += 1
      if (refreshes > 1) {
        await route.fulfill({ json: { code: 500, message: 'Offline' } })
        return
      }
      await refreshGate
      version = '2.0'
      await route.fulfill({ json: { code: 200 } })
    })

    const cardVersion = () => marketCard(page, 'Test adapter').locator('.market-card-sub')
    try {
      const refreshing = page.waitForRequest(refreshEndpoint)
      await app.goto('/plugins/market')
      await refreshing
      await expect(cardVersion()).toHaveText('v1.0')
      await page.getByRole('button', { name: /Refresh catalog$/ }).click()
    } finally {
      releaseRefresh?.()
    }
    await expect(cardVersion()).toHaveText('v2.0')
    await expect(page.getByText('Plugin market refreshed', { exact: true })).toBeVisible()
    expect(refreshes).toBe(1)

    await app.goto('/plugins')
    await expect(page.getByRole('heading', { name: 'Plugin center' })).toBeVisible()
    const refreshFailed = page.waitForResponse(refreshEndpoint)
    await app.goto('/plugins/market')
    await refreshFailed
    await expect(cardVersion()).toHaveText('v2.0')
    await expect(page.getByText('Offline', { exact: true })).toHaveCount(0)
  })

  test('updates the installed page when a market refresh outlives navigation and leaving the center', async ({
    app,
    page,
  }) => {
    let uid = '47b17e9c-e285-4ef7-9002-676643210882'
    let version = '0.1.4'
    let releaseRefresh: (() => void) | undefined
    const refreshGate = new Promise<void>(resolve => {
      releaseRefresh = resolve
    })
    await page.route('**/api/plugin_catalog/get?*', route =>
      route.fulfill({
        json: {
          code: 200,
          order: [{ uid, type: 'PluginMeta' }],
          data: {
            [uid]: {
              uid,
              info: { plugin_name: 'maa_adapter', version, update_available: true },
              ui: {
                hints: { info: [{ field: 'install', component: 'button', editable: true }] },
                tables: [],
              },
            },
          },
        },
      })
    )
    await page.route(refreshEndpoint, async route => {
      await refreshGate
      uid = '47b17e9c-e285-4ef7-9002-676643210883'
      version = '0.1.5'
      await route.fulfill({ json: { code: 200 } })
    })

    try {
      const refreshing = page.waitForRequest(refreshEndpoint)
      await app.goto('/plugins/market')
      await refreshing
      // 市场的「返回」已并入页签：切回「已安装」，刷新仍在进行。
      await centerTab(page, 'Installed').click()
      await expect(page).toHaveURL(/#\/plugins$/)
      await expect(page.getByRole('button', { name: 'Update to 0.1.4', exact: true })).toBeVisible()
      // 三个页签共用一个外壳实例，切页签不算离开：再真正离开插件中心，刷新仍在进行。
      await page.evaluate(() => {
        window.location.hash = '#/scripts'
      })
      await expect(page).toHaveURL(/#\/scripts$/)
      await expect(page.locator('.plugins-page')).toHaveCount(0)
      // 放行后刷新在页外完成，并回读目录。
      const readBack = page.waitForResponse('**/api/plugin_catalog/get?*')
      releaseRefresh?.()
      await readBack
      await page.evaluate(() => {
        window.location.hash = '#/plugins'
      })
      await expect(page).toHaveURL(/#\/plugins$/)
    } finally {
      releaseRefresh?.()
    }
    await expect(page.getByRole('button', { name: 'Update to 0.1.5', exact: true })).toBeVisible()
  })

  test('restores a running option trigger after leaving and returning to settings', async ({
    app,
    page,
  }) => {
    const recordId = '47b17e9c-e285-4ef7-9002-676643210820'
    const configUid = '47b17e9c-e285-4ef7-9002-676643210821'
    const taskId = '47b17e9c-e285-4ef7-9002-676643210822'
    let started = false
    let finished = false
    let submissions = 0

    await page.route('**/api/plugin_registry/get?*', route =>
      route.fulfill({
        json: {
          code: 200,
          data: {
            [recordId]: {
              info: { plugin_name: 'trigger_fixture', display_name: 'Trigger fixture' },
            },
          },
        },
      })
    )
    await page.route('**/api/plugin_config/get?*', route => {
      const busy = started && !finished
      return route.fulfill({
        json: {
          code: 200,
          data: {
            uid: configUid,
            options: { refresh_sources: busy ? taskId : null },
            ui: {
              hints: {
                options: [
                  {
                    field: 'refresh_sources',
                    component: 'button',
                    state: busy ? 'busy' : 'idle',
                    editable: !busy,
                  },
                ],
              },
            },
          },
        },
      })
    })
    await page.route('**/api/plugin_config/update?*', route => {
      expect(route.request().postDataJSON()).toEqual({
        recordId,
        data: { options: { refresh_sources: true } },
      })
      submissions++
      started = true
      return route.fulfill({
        json: { code: 200, triggerTasks: { 'options.refresh_sources': taskId } },
      })
    })
    await page.route('**/api/background_tasks/get', route =>
      route.fulfill({
        json: { code: 200, data: { state: finished ? 'succeeded' : 'running' } },
      })
    )

    const settings = `/plugins/${recordId}/settings`
    await app.goto(settings)
    const trigger = page.getByRole('button', { name: /refresh_sources/ })
    await trigger.click()
    await expect.poll(() => submissions).toBe(1)
    await app.goto('/settings')
    await app.goto(settings)
    await expect(trigger).toBeDisabled()
    finished = true
    await page.reload()
    await expect(trigger).toBeEnabled()
    expect(submissions).toBe(1)
  })

  test('upgrades market plugins from both pages and preserves retry after rejection', async ({
    app,
    page,
  }) => {
    // 已安装和市场两页都应以市场 UID 指定目标，预览失败后保留原草稿。
    const recordId = '47b17e9c-e285-4ef7-9002-676643210881'
    const metaId = '47b17e9c-e285-4ef7-9002-676643210882'
    let installed = '1.0'
    const batch = await batchBridge(page, () => {
      installed = '2.0'
    })
    const info = {
      plugin_name: 'upgrade_fixture',
      package_name: 'auto-mas-upgrade-fixture',
      display_name: 'Upgrade fixture',
    }
    for (const resource of ['plugin_registry', 'plugin_catalog']) {
      await page.route(`**/api/${resource}/get?*`, route => {
        const market = resource === 'plugin_catalog'
        const uid = market ? metaId : recordId
        return route.fulfill({
          json: {
            code: 200,
            order: [{ uid, type: market ? 'PluginMeta' : 'PluginRecord' }],
            data: {
              [uid]: {
                uid,
                info: market
                  ? {
                      ...info,
                      version: '2.0',
                      changelog: [
                        { version: '2.0', body: '- New release change' },
                        { version: '1.5', body: '- Intermediate release change' },
                        { version: '1.0', body: '- Installed release change' },
                      ],
                      changelog_versions: {
                        target: '2.0',
                        installed,
                        updates: installed === '2.0' ? [] : ['2.0', '1.5'],
                      },
                      installed_version: installed,
                      update_available: installed !== '2.0',
                    }
                  : {
                      ...info,
                      version: installed,
                      enabled: true,
                      state: 'enabled',
                      source: 'installed',
                    },
                disableImpact: [],
                ui: {
                  hints: {
                    info: [
                      {
                        field: 'install',
                        component: 'button',
                        editable: market && installed !== '2.0',
                      },
                    ],
                  },
                  tables: [],
                },
              },
            },
          },
        })
      })
    }
    await app.goto('/plugins/updates')
    const updateMaster = page.locator('.update-master-item').filter({ hasText: 'Upgrade fixture' })
    await expect(updateMaster).toBeVisible()
    const updateDetail = page.locator('.updates-detail')
    await expect(updateDetail.getByText('New release change', { exact: true })).toBeVisible()
    await expect(
      updateDetail.getByText('Intermediate release change', { exact: true })
    ).toBeVisible()
    await expect(updateDetail.getByText('Installed release change', { exact: true })).toHaveCount(0)
    await app.evidence('plugin-update-notes')
    for (const path of ['/plugins', '/plugins/market']) {
      installed = '1.0'
      batch.reject = true
      await app.goto(path)
      const upgrade = page.getByRole('button', { name: 'Update to 2.0', exact: true })
      await expect(upgrade).toBeEnabled()
      await upgrade.click()
      const dialog = await previewChanges(page)
      await expect(dialog.getByRole('alert')).toContainText('Preview rejected')
      expect(installed).toBe('1.0')
      batch.reject = false
      await dialog.getByRole('button', { name: 'Preview again' }).click()
      await dialog.getByRole('button', { name: 'Confirm and apply' }).click()
      expect(batch.previews.slice(-2)).toEqual(
        Array(2).fill({
          installs: [
            {
              uid: metaId,
              pluginName: info.plugin_name,
              packageName: info.package_name,
              version: '2.0',
            },
          ],
          uninstalls: [],
        })
      )
      await expect(dialog).toContainText('Changes applied')
      await dialog
        .locator('.ant-modal-footer')
        .getByRole('button', { name: 'Close', exact: true })
        .click()
      await expect(upgrade).toHaveCount(0)
      if (path === '/plugins/market')
        await expect(
          marketCard(page, 'Upgrade fixture').getByRole('button', {
            name: 'Installed',
            exact: true,
          })
        ).toBeVisible()
      else {
        const row = installedRow(page, 'Upgrade fixture')
        await expect(row).toContainText('2.0')
        await row.locator('.installed-card-main').click()
        const drawer = page.locator('.ant-drawer-content')
        await drawer.getByRole('button', { name: 'Release notes' }).click()
        await expect(drawer.getByText('New release change', { exact: true })).toBeVisible()
        await expect(drawer.getByText('Intermediate release change', { exact: true })).toHaveCount(
          0
        )
      }
    }
  })

  test('blocks creation on capability failure and reloads available types on retry', async ({
    app,
    page,
  }) => {
    // 类型查询失败不回退到静态卡片；用户重试成功后才能继续创建。
    await page.route('**/api/scripts/types', route =>
      route.fulfill({ status: 503, json: { detail: 'unavailable' } })
    )
    await app.goto('/scripts')
    await page.getByRole('button', { name: /New managed script$/ }).click()
    const dialog = page.getByRole('dialog', { name: /New managed script$/ })
    await expect(dialog.locator('.ant-alert-error')).toBeVisible()
    await expect(dialog.getByRole('radio')).toHaveCount(0)
    await expect(dialog.locator('.ant-empty')).toHaveCount(0)
    await expect(dialog.locator('.dialog-footer .ant-btn-primary')).toBeDisabled()
    await page.unroute('**/api/scripts/types')
    await dialog.getByRole('button', { name: 'Retry', exact: true }).click()
    await expect(dialog.getByRole('radio', { name: /^MAA / })).toBeVisible()
    await expect(dialog.locator('.dialog-footer .ant-btn-primary')).toBeEnabled()
  })
  test('previews removal and cleanup before uninstalling a disabled adapter', async ({
    app,
    page,
  }) => {
    const configUid = '8f34836e-8498-4a6d-8fbe-a5d4db9d8ca6'
    let installed = true
    const batch = await batchBridge(page, () => {
      installed = false
    })
    await page.route('**/api/plugin_registry/get?*', route =>
      route.fulfill({
        json: {
          code: 200,
          order: installed ? [{ uid: configUid, type: 'PluginRecord' }] : [],
          data: installed
            ? {
                [configUid]: {
                  uid: configUid,
                  info: {
                    plugin_name: 'installed_adapter',
                    package_name: 'installed-adapter',
                    display_name: 'Installed adapter',
                    state: 'disabled',
                    source: 'installed',
                  },
                  disableImpact: [],
                  ui: {
                    hints: { info: [{ field: 'uninstall', component: 'button', editable: true }] },
                    tables: [],
                  },
                },
              }
            : {},
        },
      })
    )
    await app.goto('/plugins')
    const row = installedRow(page, 'Installed adapter')
    await row.getByRole('button', { name: 'More actions', exact: true }).hover()
    await page.getByRole('menuitem', { name: 'Uninstall', exact: true }).click()
    const dialog = await previewChanges(page)
    await expect(dialog).toContainText('Installed adapter')
    await expect(dialog).toContainText('Cleanup list')
    await expect(dialog).toContainText('PluginConfig · adapter-settings')
    expect(batch.previews).toEqual([{ installs: [], uninstalls: ['installed_adapter'] }])
    await app.evidence('plugins-uninstall-confirm')
    await dialog.getByRole('button', { name: 'Back to selections' }).click()
    await expect(dialog).not.toBeVisible()
    await expect(row).toBeVisible()
    expect(batch.confirmations).toEqual([])
    await previewChanges(page)
    await dialog.getByRole('button', { name: 'Confirm and apply' }).click()
    await expect(row).toHaveCount(0)
    expect(batch.confirmations).toEqual([[operationId, lock, 'wait', 'cleanup-digest']])
  })
  test('confirms adapter data deletion and updates an open creation dialog after real toggles', async ({
    app,
    page,
  }) => {
    // 使用同一个主连接，真实启停隔离 MAA 插件，检查确认与能力实时变化。
    const backend = `http://127.0.0.1:${process.env.AUTO_MAS_E2E_BACKEND_PORT ?? 36174}`
    const registry = await (
      await page.request.post(`${backend}/api/plugin_registry/get`, { data: {} })
    ).json()
    const record = (
      Object.values(registry.data) as Array<{ uid: string; info: { plugin_name: string } }>
    ).find(item => item.info.plugin_name === 'maa_adapter')!
    const command = async (field: 'enable' | 'disable') => {
      // 经公开命令接口模拟窗口打开期间的外部能力变化，等待真正完成。
      const accepted = await (
        await page.request.post(`${backend}/api/plugin_registry/update`, {
          data: { recordId: record.uid, data: { info: { [field]: true } } },
        })
      ).json()
      expect(accepted.code).toBe(200)
      await expect
        .poll(
          async () =>
            (
              await (
                await page.request.post(`${backend}/api/background_tasks/get`, {
                  data: { taskId: accepted.triggerTasks[`info.${field}`] },
                })
              ).json()
            ).data.state
        )
        .toBe('succeeded')
    }
    const created = await (
      await page.request.post(`${backend}/api/scripts/add`, { data: { type: 'MAA' } })
    ).json()
    expect(created.code).toBe(200)
    const stageOptionsUrl = `${backend}/api/plugin/maa_adapter/stages/options`
    const stageOptions = await page.request.post(stageOptionsUrl, { data: { type: 'User' } })
    expect(stageOptions.status()).toBe(200)
    const submissions: unknown[] = []
    page.on('request', request => {
      if (
        new URL(request.url()).pathname === '/api/plugin_registry/update' &&
        request.method() === 'POST'
      )
        submissions.push(request.postDataJSON())
    })
    const reportMenu = page.locator('.ant-dropdown:visible .ant-dropdown-menu')
    const reportAction = reportMenu.getByText('Export MAA issue bundle', { exact: true })
    try {
      await app.goto('/scripts')
      const activeScript = page.locator('.script-card').filter({
        has: page.getByText(/^MAA(?: Adapter)?$/),
      })
      await activeScript.getByRole('button', { name: /More$/ }).click()
      // 浏览器预览没有 Electron 的静态问题包 IPC，不展示桌面导出入口。
      await expect(reportAction).toHaveCount(0)
      await app.goto('/plugins')
      // 所有已安装卡片统一保留行内开关占位，点击停用时仍走拦截与确认流程。
      const row = installedRow(page, 'MAA Adapter')
      await expect(row.getByText('Running', { exact: true })).toBeVisible()
      const toggle = row.getByRole('switch')
      await expect(toggle).toBeChecked()
      const disable = async () => {
        await toggle.click()
      }
      // 有托管在用时前端拦住：列出在用托管、引导去托管管理，不提交命令。
      await expect(row).toContainText('Managed scripts: 1')
      await disable()
      const guard = page.getByRole('dialog').filter({ hasText: "can't be disabled right now" })
      await expect(guard).toContainText('Managed scripts still using it: 1')
      await expect(guard.getByRole('button', { name: 'Go to managed scripts' })).toBeVisible()
      await app.evidence('plugins-disable-blocked-in-use')
      await guard
        .locator('.ant-modal-footer')
        .getByRole('button', { name: 'Close', exact: true })
        .click()
      await expect(guard).not.toBeVisible()
      expect(submissions).toEqual([])
      const preserved = await (
        await page.request.post(`${backend}/api/scripts/get`, {
          data: { scriptId: created.scriptId },
        })
      ).json()
      expect(preserved.code).toBe(200)
      // 删掉托管后照原流程：确认提示会永久删除专项数据，取消不提交，确认后停用。
      await page.request.post(`${backend}/api/scripts/delete`, {
        data: { scriptId: created.scriptId },
      })
      await page.reload()
      await expect(row.getByText('Running', { exact: true })).toBeVisible()
      await expect(row).not.toContainText('Managed scripts:')
      await disable()
      const confirm = page.getByRole('dialog').filter({ hasText: 'Disable plugin?' })
      await expect(confirm).toContainText('permanently delete')
      await expect(confirm).toContainText('managed scripts')
      await confirm.getByRole('button', { name: 'Cancel', exact: true }).click()
      await expect(confirm).not.toBeVisible()
      await expect(row.getByText('Running', { exact: true })).toBeVisible()
      expect(submissions).toEqual([])
      await disable()
      await page
        .getByRole('dialog')
        .filter({ hasText: 'Disable plugin?' })
        .getByRole('button', { name: 'Disable', exact: true })
        .click()
      await expect(row.getByText('Disabled', { exact: true })).toBeVisible()
      await expect(toggle).not.toBeChecked()
      expect(submissions).toEqual([{ recordId: record.uid, data: { info: { disable: true } } }])
      expect((await page.request.post(stageOptionsUrl, { data: { type: 'User' } })).status()).toBe(
        404
      )
      // 静态 MAA 页面仍随宿主交付，未提供能力时直达路由和计划创建入口均关闭。
      await page.goto(`/#/scripts/${created.scriptId}/users/missing/cultivate/maa`)
      await expect(page).toHaveURL(/#\/plugins\/market$/)
      await app.goto('/plans')
      await page.getByRole('button', { name: /^New plan/ }).click()
      await expect(
        page.getByRole('menuitem', { name: 'New MAA Adapter', exact: true })
      ).toHaveCount(0)
      await app.goto('/scripts')
      await page.getByRole('button', { name: /New managed script$/ }).click()
      const dialog = page.getByRole('dialog', { name: /New managed script$/ })
      await expect(dialog.getByRole('radio', { name: /^General / })).toBeVisible()
      await expect(dialog.getByRole('radio', { name: /^MAA / })).toHaveCount(0)
      await command('enable')
      await expect(dialog.getByRole('radio', { name: /^MAA / })).toBeVisible()
      await dialog.getByRole('radio', { name: /^MAA / }).check()
      await command('disable')
      await expect(dialog.getByRole('radio', { name: /^MAA / })).toHaveCount(0)
      await expect(dialog.getByRole('radio', { name: /^General / })).toBeChecked()
      await command('enable')
      await expect(dialog.getByRole('radio', { name: /^MAA / })).toBeVisible()
      await app.evidence('plugins-live-script-capabilities')
      await app.goto('/plans')
      await page.getByRole('button', { name: /^New plan/ }).click()
      await expect(
        page.getByRole('menuitem', { name: 'New MAA Adapter', exact: true })
      ).toBeVisible()
    } finally {
      // 还原插件启用状态，避免当前场景影响后续公共流程。
      const current = await (
        await page.request.post(`${backend}/api/plugin_registry/get`, {
          data: { recordId: record.uid },
        })
      ).json()
      if (!current.data[record.uid].info.enabled) await command('enable')
      const scripts = await (
        await page.request.post(`${backend}/api/scripts/get`, { data: {} })
      ).json()
      if (scripts.data[created.scriptId]) {
        await page.request.post(`${backend}/api/scripts/delete`, {
          data: { scriptId: created.scriptId },
        })
      }
    }
  })
  test('re-reads managed usage on click so a script created after page load still blocks disable', async ({
    app,
    page,
  }) => {
    // 进页时没有托管；停留期间用公开接口新建一个，不刷新页面直接点停用，仍应被拦住且不提交命令。
    const backend = `http://127.0.0.1:${process.env.AUTO_MAS_E2E_BACKEND_PORT ?? 36174}`
    const submissions: unknown[] = []
    page.on('request', request => {
      if (
        new URL(request.url()).pathname === '/api/plugin_registry/update' &&
        request.method() === 'POST'
      )
        submissions.push(request.postDataJSON())
    })
    let created: { scriptId?: string } = {}
    try {
      // 用量读取的最后一个请求是计划表；等它返回，保证进页快照确实不含下面新建的托管，
      // 否则点击时可能复用还在途的进页读取（守不住重取），或快照本身已含新托管（假绿）。
      const usageLoaded = page.waitForResponse(
        response =>
          response.url().endsWith('/api/plan/get') && response.request().method() === 'POST'
      )
      await app.goto('/plugins')
      const row = installedRow(page, 'MAA Adapter')
      await usageLoaded
      await expect(row.getByText('Running', { exact: true })).toBeVisible()
      await expect(row).not.toContainText('Managed scripts:')
      created = await (
        await page.request.post(`${backend}/api/scripts/add`, { data: { type: 'MAA' } })
      ).json()
      expect(created.scriptId).toBeTruthy()
      await row.getByRole('switch').click()
      const guard = page.getByRole('dialog').filter({ hasText: "can't be disabled right now" })
      await expect(guard).toContainText('Managed scripts still using it: 1')
      expect(submissions).toEqual([])
    } finally {
      if (created.scriptId)
        await page.request.post(`${backend}/api/scripts/delete`, {
          data: { scriptId: created.scriptId },
        })
    }
  })

  test('shows load failure and retries through the public registry API', async ({ app, page }) => {
    // 让公开注册接口暂时失败，验证错误提示和重试按钮可恢复插件列表。
    const route = '**/api/plugin_registry/get?*'
    await page.route(route, request =>
      /* 仅为当前浏览器场景模拟注册接口暂时不可用，不修改真实后端状态。 */ request.fulfill({
        status: 503,
        json: { detail: 'unavailable' },
      })
    )
    await app.goto('/plugins')
    await expect(page.locator('.plugins-page .ant-alert-error')).toBeVisible()
    await page.unroute(route)
    await page
      .locator('.plugins-page .ant-alert-error')
      .getByRole('button', { name: /Retry/ })
      .click()
    await expect(installedRow(page, 'AUTO-MAS Core').first()).toBeVisible()
    await expect(page.locator('.plugins-page .ant-alert-error')).toHaveCount(0)
  })

  test('uses field UI metadata for plugin actions instead of deriving it from state', async ({
    app,
    page,
  }) => {
    // 保持 enabled 状态但改变字段属性，证明菜单遵循 UI 提示而不是前端状态判断。
    await page.route('**/api/plugin_registry/get?*', async route => {
      const response = await route.fetch()
      const body = await response.json()
      for (const record of Object.values(body.data) as Array<{
        ui: { hints: Record<string, unknown[]> }
      }>) {
        record.ui.hints.info = [
          { field: 'enable', component: 'button', editable: true },
          { field: 'disable', component: 'button', editable: false },
          { field: 'uninstall', component: 'button', editable: false },
        ]
      }
      await route.fulfill({ response, json: body })
    })
    await app.goto('/plugins')
    const coreSwitch = page.getByRole('switch', { name: /AUTO-MAS Core/ })
    await expect(coreSwitch).not.toBeChecked()
    await expect(coreSwitch).toBeEnabled()
    await page.getByRole('button', { name: 'More actions' }).first().click()
    await expect(page.getByRole('menuitem', { name: 'Reload', exact: true })).toHaveCount(0)
    await app.evidence('plugins-field-ui-actions')
  })

  test('queues a market install and refreshes availability after apply', async ({ app, page }) => {
    const configUid = '47b17e9c-e285-4ef7-9002-676643210111'
    let installed = false
    const batch = await batchBridge(page, () => {
      installed = true
    })
    await page.route('**/api/plugin_catalog/get?*', route =>
      route.fulfill({
        json: {
          code: 200,
          order: [{ uid: configUid, type: 'PluginMeta' }],
          data: {
            [configUid]: {
              uid: configUid,
              info: {
                display_name: 'UI fixture',
                plugin_name: 'ui_fixture',
                package_name: 'ui-fixture',
                version: '1.0',
              },
              ui: {
                hints: { info: [{ field: 'install', component: 'button', editable: !installed }] },
                tables: [],
              },
            },
          },
        },
      })
    )
    await app.goto('/plugins/market')
    const install = page.getByRole('button', { name: /Install$/ })
    await expect(install).toBeEnabled()
    await install.click()
    const dialog = await previewChanges(page)
    await dialog.getByRole('button', { name: 'Confirm and apply' }).click()
    await expect(dialog).toContainText('Changes applied')
    await dialog
      .locator('.ant-modal-footer')
      .getByRole('button', { name: 'Close', exact: true })
      .click()
    expect(batch.previews).toEqual([
      {
        installs: [
          { uid: configUid, pluginName: 'ui_fixture', packageName: 'ui-fixture', version: '1.0' },
        ],
        uninstalls: [],
      },
    ])
    await expect(install).toBeDisabled()
    await app.evidence('plugins-install-field-disabled')
  })

  test('submits settings commands through the plugin record and rereads field availability', async ({
    app,
    page,
  }) => {
    // 注册项与自有配置使用不同 UID，按钮必须通过注册项写入自有配置，并遵循刷新后的 editable。
    const recordId = '47b17e9c-e285-4ef7-9002-676643210333'
    const configUid = '47b17e9c-e285-4ef7-9002-676643210444'
    let completed = false
    await page.route('**/api/plugin_registry/get?*', route =>
      route.fulfill({
        json: {
          code: 200,
          data: {
            [recordId]: {
              uid: recordId,
              info: { plugin_name: 'fixture' },
              ui: { hints: {}, tables: [] },
            },
          },
        },
      })
    )
    await page.route('**/api/plugin_config/get?*', route =>
      route.fulfill({
        json: {
          code: 200,
          data: {
            uid: configUid,
            setup: { run: null },
            ui: {
              hints: { setup: [{ field: 'run', component: 'button', editable: !completed }] },
              tables: [],
            },
          },
        },
      })
    )
    await page.route('**/api/plugin_config/update?*', async route => {
      expect(route.request().postDataJSON()).toEqual({
        recordId,
        data: { setup: { run: true } },
      })
      completed = true
      await route.fulfill({
        json: {
          code: 200,
          triggerTasks: { 'setup.run': '47b17e9c-e285-4ef7-9002-676643210555' },
        },
      })
    })
    await page.route('**/api/background_tasks/get', route =>
      route.fulfill({ json: { code: 200, data: { state: 'succeeded' } } })
    )
    await app.goto(`/plugins/${recordId}/settings`)
    const run = page.getByRole('button', { name: 'run', exact: true })
    await expect(run).toBeEnabled()
    await run.click()
    await expect(run).toBeDisabled()
    await app.evidence('plugins-settings-field-disabled')
  })
})
