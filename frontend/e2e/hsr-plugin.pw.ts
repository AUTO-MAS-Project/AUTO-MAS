import { mkdir, readFile, writeFile } from 'node:fs/promises'
import { join } from 'node:path'
import { expect, test } from './fixtures'

const backend = `http://127.0.0.1:${process.env.AUTO_MAS_E2E_BACKEND_PORT ?? 36174}`

test('@account-editors @hsr-plugin retains the original account, source and weekly progress', async ({
  app,
  page,
}, testInfo) => {
  test.skip(
    process.env.AUTO_MAS_E2E_HSR_READY !== '1',
    'Install HSR wheels in the isolated profile'
  )
  const post = async (path: string, data: object) => {
    const response = await page.request.post(backend + '/api/scripts/' + path, { data })
    const result = await response.json()
    expect(result.code, result.message).toBe(200)
    return result
  }
  const { scriptId } = await post('add', { type: 'HSR' })
  try {
    const install = testInfo.outputPath('m7a')
    await mkdir(install, { recursive: true })
    await writeFile(join(install, 'March7th Assistant.exe'), '')
    const assets = join(install, 'assets', 'config')
    await mkdir(assets, { recursive: true })
    await writeFile(
      join(assets, 'instance_names.json'),
      JSON.stringify({ '拟造花萼（金）': ['试验关卡'] })
    )
    await writeFile(join(assets, 'instance_drops.json'), '{}')
    const nativePath = join(install, 'config.yaml')
    const nativeConfig = 'daily_enable: true\n'
    await writeFile(nativePath, nativeConfig)
    await post('update', { scriptId, data: { Info: { M7APath: install } } })
    const { userId } = await post('user/add', { scriptId })
    const account = async () => (await post('user/get', { scriptId, userId })).data[userId]
    expect((await account()).Info.Base).toBe('native')
    expect((await post('user/config-dir', { scriptId, userId })).path).toContain(
      join(scriptId, userId)
    )
    await post('user/update', { scriptId, userId, data: { info: { name: 'SDK account' } } })
    expect((await account()).Info.Name).toBe('SDK account')
    await post('user/update', { scriptId, userId, data: { Info: { Name: 'Legacy account' } } })
    expect((await account()).info.name).toBe('Legacy account')
    const conflict = await page.request.post(backend + '/api/scripts/user/update', {
      data: { scriptId, userId, data: { Info: { Name: 'One' }, info: { name: 'Two' } } },
    })
    expect((await conflict.json()).code).not.toBe(200)
    expect((await account()).Info.Name).toBe('Legacy account')
    const openInstallation = page.waitForRequest(
      req => new URL(req.url()).pathname === '/api/plugin/hsr_adapter/installation'
    )
    await app.goto(`/scripts/${scriptId}/edit/hsr`)
    const panelHeaders = (await openInstallation).headers()
    const installEngine = (engine: string, extraHeaders: Record<string, string> = {}) =>
      page.request.post(backend + '/api/plugin/hsr_adapter/install-engine', {
        headers: { ...panelHeaders, ...extraHeaders },
        data: { engine, automatic: true },
      })
    expect((await installEngine('M7A')).status()).toBe(403)
    expect((await installEngine('M7A', { 'x-plugin-ui-page': 'account' })).status()).toBe(403)
    const frame = page.frameLocator('iframe[title="hsr_adapter"]')
    const scriptName = frame.getByLabel('Managed script name')
    await scriptName.fill('HSR plugin roundtrip')
    await scriptName.blur()
    await expect
      .poll(async () => (await post('get', { scriptId })).data[scriptId].Info.Name)
      .toBe('HSR plugin roundtrip')
    await page.goto('about:blank')
    await page.goto(`/#/scripts/${scriptId}/users/${userId}/edit/hsr`)
    await expect(page).toHaveURL(/\/edit\/plugin\/HSR$/)
    const source = frame.getByLabel('Configuration source')
    await source.selectOption({ label: 'Shared by managed accounts' })
    await expect.poll(async () => (await account()).Info.Base).toBe('shared')
    const task = frame.getByRole('checkbox', { name: '体力与培养目标', exact: true })
    const shared = async () => (await post('get', { scriptId })).data[scriptId]
    const stage = frame.getByLabel('Stage', { exact: true })
    await expect(frame.locator('datalist').first().locator('option')).toHaveAttribute(
      'value',
      '试验关卡'
    )
    await stage.fill('试验关卡')
    await stage.blur()
    await expect
      .poll(
        async () =>
          JSON.parse((await shared()).Stage.ScriptStage).byEngine?.M7A?.stages?.CalyxGolden?.label
      )
      .toBe('试验关卡')
    await task.uncheck()
    await expect.poll(async () => (await shared()).TaskSwitch.Daily).toBe(false)
    expect((await account()).TaskSwitch.Daily).toBe(true)
    await source.selectOption({ label: 'Per account' })
    await expect(task).toBeChecked()
    await task.uncheck()
    await expect.poll(async () => (await account()).TaskSwitch.Daily).toBe(false)
    await source.selectOption({ label: 'Shared by managed accounts' })
    await expect(task).not.toBeChecked()
    await task.check()
    await expect.poll(async () => (await shared()).TaskSwitch.Daily).toBe(true)
    expect((await account()).TaskSwitch.Daily).toBe(false)
    expect(await readFile(nativePath, 'utf-8')).toBe(nativeConfig)
    await frame.getByRole('button', { name: 'Mark as done' }).first().click()
    await expect.poll(async () => (await account()).Data.EchoOfWarCompletedThisWeek).toBe(true)
    await page.reload()
    await expect(source.locator('option:checked')).toHaveText('Shared by managed accounts')
    await expect(frame.getByRole('button', { name: 'Mark as done' }).first()).toBeDisabled()
  } finally {
    await app.goto('/scripts')
    await post('delete', { scriptId })
  }
})
