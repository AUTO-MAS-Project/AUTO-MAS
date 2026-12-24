// @vitest-environment vue-client
import { afterEach, describe, expect, it, vi } from 'vite-plus/test'
import { createApp } from 'vue'
import { QueryClient } from '@tanstack/vue-query'
import { editorView } from '../../../tests/declarativeEditorView'
import { fire } from '../../../tests/vueRenderer'
import { message } from 'ant-design-vue'
import { createMemoryHistory, createRouter, loadRouteLocation, routerKey } from 'vue-router'
import {
  buildScriptEditorRoutes,
  genericEditorRoutes,
  useScriptEditorNavigation,
} from '@/router/scriptEditorRoutes'
import { PluginProvidedScriptType, Service, type PluginRegistryDocument } from '@/api'
import { PLUGIN_EDITOR_SCRIPT_TYPES } from '@/types/script'
import { queryClient } from '@/services/queryClient'
import { indexPluginScriptTypes } from '@/utils/pluginScriptTypes'
import { getAvailablePlanTypes, getPlanTypeDescriptor } from '@/utils/planTypeRegistry'
import { projectPlanList } from '../plan/planList'
import { toScriptListItem, toScriptListUser } from './scriptListModel'
import {
  getMaaFWScriptLogo,
  getScriptTypeLabel,
  getUserConfigSummary,
} from './scriptListPresentation'
import {
  filterScriptTypeOptions,
  getScriptTypeOptions,
  splitScriptTypeOptions,
} from './components/scriptCreateFlow'

vi.mock('@/composables/useAudioPlayer', () => ({ useAudioPlayer: () => ({ playSound: vi.fn() }) }))
vi.mock('@/components/blocks/internal/GameBindingFields.vue', () => ({
  default: { render: () => null },
}))

const demo = {
  uid: 'plugin',
  ui: {},
  info: { display_name: 'Demo Runner', description: 'Run a demo' },
  providedScript: {
    scriptKey: 'Demo15',
    scriptConfigType: 'DemoRunnerConfig',
    userConfigType: 'Demo15LoginConfig',
    planConfigType: 'Demo15PlanConfig',
    supportsDesktopSession: false,
    hasAccountField: true,
    hasPasswordField: false,
  },
} satisfies PluginRegistryDocument
const registry = { demo }
const types = indexPluginScriptTypes(registry)

afterEach(() => {
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
  queryClient.clear()
})

describe('运行时专项', () => {
  it('空账号托管也按来源实际选项显示共享配置入口，专项名称不参与判定', () => {
    const script = {
      uid: 's',
      name: 'Demo',
      type: 'MAA',
      scriptConfigType: 'DemoRunnerConfig',
      config: { info: { supported_modes: ['ScriptView'] } },
    }
    expect(toScriptListItem(script, []).configActions).toEqual([])
    const definition = {
      ...demo.providedScript,
      userConfigHints: {
        info: [{ field: 'mode', options: [{ value: 'native' }] }],
      },
    }
    expect(toScriptListItem(script, [], null, definition).configActions).toEqual([])
    definition.userConfigHints.info[0].options.push({ value: 'shared' })
    expect(
      toScriptListItem({ ...script, type: 'Demo15' }, [], null, definition).configActions
    ).toEqual(['view'])
  })
  it('未知类型进入通用托管和账号编辑器，已注册的专用入口优先', async () => {
    vi.stubGlobal('window', { electronAPI: { getLogger: () => ({}) } })
    const router = createRouter({
      history: createMemoryHistory(),
      routes: [...buildScriptEditorRoutes(), ...genericEditorRoutes],
    })
    const push = vi.spyOn(router, 'push').mockResolvedValue()
    const openEditor = createApp({})
      .provide(routerKey, router)
      .runWithContext(useScriptEditorNavigation)
    const resolve = () => router.resolve(push.mock.lastCall![0])
    const editor = (await import('@/views/configEditor/ConfigEditor.vue')).default
    for (const mode of ['script', 'user'] as const) {
      if (mode === 'script') openEditor('Demo15', mode, { id: 's' })
      else openEditor('Demo15', mode, { scriptId: 's', userId: 'u' })
      const route = resolve()
      expect(router.resolve(route.fullPath).name).toBe(
        mode === 'script' ? 'GenericScriptEdit' : 'GenericUserEdit'
      )
      expect(route.params).toEqual({
        scriptType: 'Demo15',
        scriptId: 's',
        ...(mode === 'user' ? { userId: 'u' } : {}),
      })
      const loaded = await loadRouteLocation(route)
      expect(loaded.matched[0].components?.default).toBe(editor)
      expect(loaded.matched[0].props.default).toEqual({ mode })
    }
    openEditor('General', 'script', { id: 's' })
    expect(router.resolve(resolve().fullPath).name).toBe('GeneralScriptEdit')
    openEditor('General', 'user', { scriptId: 's', userId: 'u' })
    expect(resolve().name).toBe('GeneralUserEdit')
    expect(openEditor('Demo15', 'userAdd', { scriptId: 's' })).toBe(false)
    for (const type of ['MaaEnd', 'ZzzOd', 'BAAH'] as const) {
      expect(openEditor(type, 'script', { id: 's' })).toBe(true)
      expect(resolve().path).toBe('/scripts/s/edit/plugin/' + type)
    }
    for (const type of PLUGIN_EDITOR_SCRIPT_TYPES) {
      expect(openEditor(type, 'userAdd', { scriptId: 's' })).toBe(true)
      expect(resolve().path).toBe('/scripts/s/users/add/plugin/' + type)
    }
    openEditor('General', 'userAdd', { scriptId: 's' })
    expect(resolve().name).toBe('GeneralUserAdd')
  })

  it('创建 Demo15 后进入新托管，再新增账号时进入返回的账号', async () => {
    vi.stubGlobal('window', { electronAPI: { getLogger: () => ({}) } })
    vi.spyOn(Service, 'getPluginRegistryApiPluginRegistryGetPost').mockResolvedValue({
      code: 200,
      data: registry,
    })
    vi.spyOn(Service, 'addScriptApiScriptsAddPost').mockResolvedValue({
      code: 200,
      scriptId: 'new-script',
      data: {},
    })
    vi.spyOn(Service, 'addUserApiScriptsUserAddPost')
      .mockResolvedValueOnce({ code: 200, userId: 'first', data: {} })
      .mockResolvedValueOnce({ code: 200, userId: 'second', data: {} })
    const router = createRouter({ history: createMemoryHistory(), routes: genericEditorRoutes })
    const { useScriptCreation } = await import('./useScriptCreation')
    const creation = createApp({})
      .provide(routerKey, router)
      .runWithContext(() =>
        useScriptCreation({
          reloadScripts: vi.fn(),
          closeDialog: vi.fn(),
          importTemplate: vi.fn(),
          cloneProject: vi.fn(),
        })
      )
    await creation.submit({ kind: 'new', type: 'Demo15' })
    await vi.waitFor(() =>
      expect(router.currentRoute.value).toMatchObject({
        name: 'GenericScriptEdit',
        params: { scriptId: 'new-script', scriptType: 'Demo15' },
      })
    )
    await creation.createUser({ id: 'new-script', type: 'Demo15', users: [], usersLoadError: null })
    await vi.waitFor(() =>
      expect(router.currentRoute.value).toMatchObject({
        name: 'GenericUserEdit',
        params: { scriptId: 'new-script', userId: 'second', scriptType: 'Demo15' },
      })
    )
  })

  it('向导托管只建托管，退出后可由新增首账号重入，MFW 也进入通用引导', async () => {
    vi.stubGlobal('window', { electronAPI: { getLogger: () => ({ error: vi.fn() }) } })
    const wizard = {
      ...demo,
      providedScript: {
        ...demo.providedScript,
        firstAccountMode: PluginProvidedScriptType.firstAccountMode.WIZARD,
      },
    }
    vi.spyOn(Service, 'getPluginRegistryApiPluginRegistryGetPost').mockResolvedValue({
      code: 200,
      data: { demo: wizard },
    })
    vi.spyOn(Service, 'addScriptApiScriptsAddPost').mockResolvedValue({
      code: 200,
      scriptId: 's',
      data: {},
    })
    const addUser = vi.spyOn(Service, 'addUserApiScriptsUserAddPost')
    const empty = { render: () => null }
    const router = createRouter({
      history: createMemoryHistory(),
      routes: [...genericEditorRoutes, { path: '/scripts', name: 'Scripts', component: empty }],
    })
    const { useScriptCreation } = await import('./useScriptCreation')
    const creation = createApp({})
      .provide(routerKey, router)
      .runWithContext(() =>
        useScriptCreation({
          reloadScripts: vi.fn(),
          closeDialog: vi.fn(),
          importTemplate: vi.fn(),
          cloneProject: vi.fn(),
        })
      )
    await creation.submit({ kind: 'new', type: 'Demo15' })
    await vi.waitFor(() =>
      expect(router.currentRoute.value.fullPath).toBe('/scripts/s/setup/plugin/Demo15')
    )
    await router.push({ name: 'Scripts' })
    await creation.createUser({ id: 's', type: 'Demo15', users: [], usersLoadError: null })
    await vi.waitFor(() => expect(router.currentRoute.value.name).toBe('GenericScriptSetup'))
    await creation.submit({ kind: 'new', type: 'MaaFW' })
    await vi.waitFor(() =>
      expect(router.currentRoute.value.fullPath).toBe('/scripts/s/setup/plugin/MaaFW')
    )
    await router.push({ name: 'Scripts' })
    await creation.createUser({ id: 's', type: 'MaaFW', users: [], usersLoadError: null })
    await vi.waitFor(() =>
      expect(router.currentRoute.value.fullPath).toBe('/scripts/s/setup/plugin/MaaFW')
    )
    expect(addUser).not.toHaveBeenCalled()
  })

  it.each([
    { mode: 'setup', dirty: true },
    { mode: 'setup', dirty: false },
    { mode: 'script', dirty: true },
    { mode: 'cancel', dirty: false },
  ] as const)('$mode 编辑在 dirty=$dirty 时仅在向导完成后创建首账号', async ({ mode, dirty }) => {
    vi.spyOn(message, 'success').mockImplementation(vi.fn())
    vi.spyOn(message, 'error').mockImplementation(vi.fn())
    vi.stubGlobal(
      'window',
      Object.assign(new EventTarget(), { electronAPI: { getLogger: () => ({ error: vi.fn() }) } })
    )
    const settings: Record<string, Record<string, unknown>> = { Setup: { name: 'initial' } }
    const state = {
      code: 200,
      data: {
        s: {
          ...settings,
          ui: {
            hints: { Setup: [{ field: 'name' }], run: [{ field: 'Count' }] },
            tables: [],
            steps: [{ key: 'setup' }, { key: 'run' }],
            sections: { 'group:run': { step: 'run' } },
          },
        },
      },
      index: [],
      editor: { configUid: 'uid' },
    }
    vi.spyOn(Service, 'getScriptApiScriptsGetPost').mockResolvedValue(state)
    vi.spyOn(Service, 'getScriptLockApiScriptsLockPost').mockResolvedValue({
      code: 200,
      locked: false,
    })
    vi.spyOn(Service, 'getUserApiScriptsUserGetPost').mockResolvedValue({
      code: 200,
      index: [],
      data: { first: {} },
    })
    const write = vi
      .spyOn(Service, 'updateScriptApiScriptsUpdatePost')
      .mockResolvedValueOnce({
        code: 422,
        fieldErrors: { 'Setup.name': 'invalid' },
      })
      .mockResolvedValue({ code: 200 })
    const create = vi
      .spyOn(Service, 'addUserApiScriptsUserAddPost')
      .mockResolvedValue({ code: 200, userId: 'first', data: {} })
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const view = await editorView(
      `/scripts/s/${mode === 'script' ? 'edit' : 'setup'}/plugin/Demo15`,
      client
    )
    view.mount()
    try {
      await vi.waitFor(() => expect(view.find('input')?.props.value).toBe('initial'))
      if (mode === 'cancel') {
        await view.click('core.comp.back')
        await vi.waitFor(() => expect(view.router.currentRoute.value.name).toBe('Scripts'))
        expect(write).not.toHaveBeenCalled()
        expect(create).not.toHaveBeenCalled()
        return
      }
      if (dirty) {
        await fire(view.find('input')!, 'onUpdate:value', 'invalid')
        await view.click('core.edit.next')
        await view.click('core.taskboard.complete')
        await vi.waitFor(() => expect(view.find('p', 'invalid')?.props.role).toBe('alert'))
        expect(view.find('steps')?.props.current).toBe(0)
        expect(create).not.toHaveBeenCalled()
        await fire(view.find('input')!, 'onUpdate:value', 'valid')
      }
      await view.click('core.edit.next')
      expect(view.find('button', 'core.taskboard.complete')!.props.disabled).toBe(false)
      await view.click('core.taskboard.complete')
      if (dirty)
        await vi.waitFor(() =>
          expect(write).toHaveBeenLastCalledWith({
            scriptId: 's',
            data: { Setup: { name: 'valid' } },
          })
        )
      else expect(write).not.toHaveBeenCalled()
      if (mode === 'script') {
        await vi.waitFor(() =>
          expect(view.find('button', 'core.taskboard.complete')!.props.loading).toBe(false)
        )
        expect(view.router.currentRoute.value.name).toBe('GenericScriptEdit')
        expect(create).not.toHaveBeenCalled()
        return
      }
      await vi.waitFor(() =>
        expect(view.router.currentRoute.value.fullPath).toBe(
          '/scripts/s/users/first/edit/plugin/Demo15'
        )
      )
      expect(create.mock.calls).toEqual([[{ scriptId: 's', firstOnly: true }]])
    } finally {
      view.app.unmount()
      client.clear()
    }
  })

  it.each([
    [true, false],
    [false, true],
  ])('按声明独立投影账号 %s 和密码 %s', (hasAccountField, hasPasswordField) => {
    const plugins = indexPluginScriptTypes({
      demo: {
        ...demo,
        providedScript: { ...demo.providedScript, hasAccountField, hasPasswordField },
      },
    })
    const index = { uid: 'u', type: 'Demo15LoginConfig' }
    const user = toScriptListUser(
      's',
      index,
      { info: { id: 'login', password: 'example' } },
      plugins.byUserConfigType.get(index.type)
    )
    expect(user).toMatchObject({
      id: 'u',
      scriptId: 's',
      showAccount: hasAccountField,
      info: {
        id: hasAccountField ? 'login' : undefined,
        password: hasPasswordField ? 'example' : undefined,
      },
    })
  })

  it('通用托管列表显示内置配置的托管名称', async () => {
    vi.stubGlobal('window', { electronAPI: { getLogger: () => ({}) } })
    vi.spyOn(Service, 'getScriptApiScriptsGetPost').mockResolvedValue({
      code: 200,
      index: [{ uid: 's', type: 'GeneralConfig' }],
      data: { s: { Info: { Name: '日常托管' } } },
    })
    const { useScriptApi } = await import('@/composables/useScriptApi')
    const [script] = await useScriptApi().getScripts()
    expect(toScriptListItem(script!, [])).toMatchObject({ type: 'General', name: '日常托管' })
  })

  it('通用账号列表显示名称、启用状态、配置来源与标签', () => {
    const tags = [{ text: '已完成', color: 'green' }]
    const user = toScriptListUser(
      's',
      { uid: 'u', type: 'GeneralUserConfig' },
      { Info: { Name: '夜间方案', Status: false, Base: 'native', Tag: JSON.stringify(tags) } }
    )
    expect(user).toMatchObject({
      name: '夜间方案',
      showAccount: false,
      statusBinding: { group: 'Info', field: 'Status' },
      info: { name: '夜间方案', enabled: false, mode: 'native', tags },
    })
  })

  it('声明式插件账号按声明字段名读取名称与启用状态', () => {
    const index = { uid: 'u', type: 'Demo15LoginConfig' }
    const user = toScriptListUser(
      's',
      index,
      { info: { name: '夜间方案', enabled: false } },
      types.byUserConfigType.get(index.type)
    )
    expect(user).toMatchObject({
      name: '夜间方案',
      statusBinding: { group: 'info', field: 'enabled' },
      info: { name: '夜间方案', enabled: false },
    })
    expect(
      toScriptListUser('s', index, { info: {} }, types.byUserConfigType.get(index.type))
    ).toMatchObject({ name: '账号u', info: { name: '账号u', enabled: true } })
  })

  it('账号仍声明大写 Info 时按大写字段启停，不显示基类默认的配置来源', () => {
    const user = toScriptListUser(
      's',
      { uid: 'u', type: 'MaaFWUserConfig' },
      {
        info: { name: '夜间', enabled: false, mode: 'shared', if_quick_config: true },
        Info: { Name: '夜间', Status: false },
        ui: {
          hints: {
            info: [{ field: 'mode', options: [{ value: 'shared' }] }],
            Info: [{ field: 'Name' }, { field: 'Status' }],
          },
        },
      }
    )!
    expect(user).toMatchObject({
      name: '夜间',
      statusBinding: { group: 'Info', field: 'Status' },
      info: { enabled: false },
    })
    expect(getUserConfigSummary(user)).toBe('')
  })

  it('MFW 托管显示项目名和项目图标，其余专项显示插件自己的', () => {
    const item = (type: string, project_label = '') =>
      toScriptListItem(
        {
          uid: 's',
          name: '日常',
          type,
          scriptConfigType: `${type}Config`,
          config: { info: { project_label } as Record<string, unknown> },
        },
        [],
        null,
        { ...demo.providedScript, displayName: 'MFW 专项', iconSrc: '/plugin.png' }
      )
    expect(getScriptTypeLabel(item('MaaFW', 'MAA_bbb'))).toBe('MAA_bbb')
    expect(getScriptTypeLabel(item('MaaFW'))).toBe('MFW')
    expect(getScriptTypeLabel(item('Demo15', 'MAA_bbb'))).toBe('MFW 专项')
    expect(getMaaFWScriptLogo(item('MaaFW'))).toContain('/api/scripts/project-icon?scriptId=s')
    expect(getMaaFWScriptLogo(item('M9A'))).toBe('/plugin.png')
  })

  it('新建时 MFW 插件排在通用脚本一栏，仍能用宿主的别名搜到', () => {
    const provide = (scriptKey: string) => ({
      uid: scriptKey,
      ui: {},
      info: { display_name: scriptKey, description: '' },
      providedScript: { ...demo.providedScript, scriptKey, userConfigType: `${scriptKey}User` },
    })
    const options = getScriptTypeOptions(
      ['MaaFW', 'M9A'],
      indexPluginScriptTypes({ maafw: provide('MaaFW'), m9a: provide('M9A') }),
      key => key
    )
    const columns = splitScriptTypeOptions(options)
    expect(columns.general.map(option => option.value)).toEqual(['MaaFW'])
    expect(columns.specialized.map(option => option.value)).toEqual(['M9A'])
    expect(filterScriptTypeOptions(options, 'interface.json')).toEqual(columns.general)
    expect(filterScriptTypeOptions(options, '1999')).toEqual(columns.specialized)
  })

  it('没有专用表格的计划可列出和创建，停用后退出新建菜单', () => {
    const configType = 'Demo15PlanConfig'
    const data: Record<string, Record<string, unknown>> = { p: { info: { name: 'Nightly' } } }
    const { nextPlanList } = projectPlanList(
      {
        index: [{ uid: 'p', type: configType }],
        data,
      },
      types,
      message => {
        throw new Error(message)
      }
    )
    expect(nextPlanList).toEqual([
      { id: 'p', type: configType, typeLabel: 'Demo Runner', name: 'Nightly' },
    ])
    expect(getPlanTypeDescriptor(configType)).toBeNull()
    expect(getAvailablePlanTypes(['Demo15'], types)).toContainEqual(
      expect.objectContaining({
        configType,
        createType: configType,
        displayName: 'Demo Runner',
      })
    )
    expect(getAvailablePlanTypes([], types).map(option => option.configType)).not.toContain(
      configType
    )
  })
})
