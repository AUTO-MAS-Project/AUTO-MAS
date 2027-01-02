// @vitest-environment vue-client
import { afterEach, beforeEach, describe, expect, it, vi } from 'vite-plus/test'
import { defineComponent, h } from 'vue'
import { createMemoryHistory, createRouter, RouterView } from 'vue-router'
import { testView } from '../../../tests/vueRenderer'
import { GetService, Service } from '@/api'
import {
  resolveScriptEditorAccountReturn,
  scriptEditorAccountReturnState,
  useScriptEditorNavigation,
} from '../../modules/scripts/scriptEditorRoutes'

vi.mock('@/core/services/useAudioPlayer', () => ({
  useAudioPlayer: () => ({ playSound: vi.fn() }),
}))
vi.mock('vue-router', async importOriginal => {
  const router = await importOriginal<typeof import('vue-router')>()
  return { ...router, createWebHashHistory: router.createMemoryHistory }
})

beforeEach(() => vi.stubGlobal('window', { electronAPI: { getLogger: () => ({ info: vi.fn() }) } }))
afterEach(() => {
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

describe('应用路由', () => {
  it.each([
    ['Demo15', 'GenericScriptEdit'],
    ['General', 'GenericScriptEdit'],
  ])('%s 编辑器导航透传账号来源', async (scriptType, name) => {
    const component = { render: () => null }
    const router = createRouter({
      history: createMemoryHistory(),
      routes: [
        { path: '/', component },
        { path: '/:scriptType/:scriptId/edit', name: 'GenericScriptEdit', component },
      ],
    })
    const view = testView(component)
    view.app.use(router)
    const open = view.app.runWithContext(useScriptEditorNavigation)
    const returnTarget = { scriptId: 's', scriptType, userId: 'u' }
    const state = scriptEditorAccountReturnState(returnTarget)

    expect(open(scriptType, 'script', { id: 's' }, state)).toBe(true)
    await vi.waitFor(() => expect(router.currentRoute.value.name).toBe(name))
    expect(router.options.history.state).toEqual(state)
    expect(resolveScriptEditorAccountReturn(router, 's')).toEqual(returnTarget)
    expect(resolveScriptEditorAccountReturn(router, 'another')).toBeUndefined()
  })

  it('重新载入在线修复地址不跳首页或启动后端', async () => {
    const { default: router } = await import('./index')
    const decision = vi.spyOn(
      await import('@/app/bootstrap/initializationDecision'),
      'getInitializationDecision'
    )
    const skip = vi.spyOn(
      await import('@/app/bootstrap/skippedInitializationStartup'),
      'startSkippedInitializationStartup'
    )
    vi.stubGlobal('sessionStorage', { removeItem: vi.fn() })
    await router.push('/initialization?pluginBatchRepair=same-batch')
    expect(router.currentRoute.value.name).toBe('Initialization')
    expect(decision).not.toHaveBeenCalled()
    expect(skip).not.toHaveBeenCalled()
  }, 15000)

  it('安全忽略畸形账号来源', () => {
    const history = createMemoryHistory()
    const router = createRouter({ history, routes: [] })
    const state = scriptEditorAccountReturnState({
      scriptId: 's',
      scriptType: 'General',
      userId: 'u',
    })
    expect(structuredClone(state)).toEqual(state)
    const [key] = Object.keys(state)
    for (const target of [
      null,
      [],
      'account',
      { scriptId: 's' },
      { scriptId: ['s'], scriptType: 'General', userId: 'u' },
      { scriptId: 's', scriptType: 1, userId: 'u' },
      { scriptId: 's', scriptType: 'General', userId: '' },
    ]) {
      history.replace('/edit', { [key!]: target })
      expect(resolveScriptEditorAccountReturn(router, 's')).toBeUndefined()
    }
  })

  it('保留插件专属设置和游戏管理入口，移除任意插件页面入口', async () => {
    const { default: router } = await import('./index')
    expect(router.resolve('/plugins/demo/settings')).toMatchObject({
      name: 'PluginSettings',
      params: { pluginId: 'demo' },
    })
    expect(router.resolve('/scripts/s/users/u/edit/plugin/MAA/page/cultivation')).toMatchObject({
      name: 'GenericUserSubPage',
      params: { scriptId: 's', userId: 'u', scriptType: 'MAA', pageId: 'cultivation' },
    })
    expect(router.resolve('/scripts/s/edit/plugin/MAA/page/extra')).toMatchObject({
      name: 'GenericScriptSubPage',
      params: { scriptId: 's', scriptType: 'MAA', pageId: 'extra' },
    })
    expect(router.resolve('/games').name).toBe('Games')
    expect(router.resolve('/emulators').matched).toHaveLength(0)
    expect(router.resolve('/plugins/demo/legacy').matched).toHaveLength(0)
  }, 15000)

  it.each(['Monday', '3'])(
    'OK-NTE 旧计划书签保留计划与槽位 %s',
    async day => {
      const { default: router } = await import('./index')
      const old = router.resolve('/plans/p/oknte/Monday').matched[0]!
      const navigation = createRouter({
        history: createMemoryHistory(),
        routes: [
          { path: old.path, redirect: old.redirect! },
          { path: '/plans', name: 'Plans', component: { render: () => null } },
        ],
      })
      await navigation.push(`/plans/p/oknte/${day}?from=bookmark#section`)
      expect(navigation.currentRoute.value).toMatchObject({
        name: 'Plans',
        query: { planId: 'p', day, from: 'bookmark' },
        hash: '#section',
      })
    },
    15000
  )

  it.each([
    ['General', 'general', false],
    ['MAA', 'maa', false],
    ['MaaFW', 'maafw', true],
  ] as const)(
    '%s 旧地址进入插件编辑器并保留参数、查询与锚点',
    async (scriptType, suffix, setup) => {
      const { default: router } = await import('./index')
      vi.spyOn(GetService, 'getScriptTypesApiScriptsTypesGet').mockResolvedValue({
        code: 200,
        types: [scriptType],
      })
      for (const [oldPath, newPath, name] of [
        [`/scripts/s/edit/${suffix}`, `/scripts/s/edit/plugin/${scriptType}`, 'GenericScriptEdit'],
        [
          `/scripts/s/users/add/${suffix}`,
          `/scripts/s/users/add/plugin/${scriptType}`,
          'GenericUserAdd',
        ],
        ...(setup
          ? [
              [
                '/scripts/s/setup/' + suffix,
                '/scripts/s/setup/plugin/' + scriptType,
                'GenericScriptSetup',
              ] as const,
            ]
          : []),
        [
          `/scripts/s/users/u/edit/${suffix}`,
          `/scripts/s/users/u/edit/plugin/${scriptType}`,
          'GenericUserEdit',
        ],
      ] as const) {
        const record = router.getRoutes().find(route => route.name === name)!
        record.meta.skipGuard = true
        try {
          await router.push(`${oldPath}?from=bookmark#section`)
          expect(router.currentRoute.value).toMatchObject({
            name,
            fullPath: `${newPath}?from=bookmark#section`,
            params: {
              scriptId: 's',
              scriptType,
              ...(name === 'GenericUserEdit' && { userId: 'u' }),
            },
          })
        } finally {
          delete record.meta.skipGuard
        }
      }
    },
    15000
  )

  it('子页直达地址保留账号来源', async () => {
    const { default: router } = await import('./index')
    const subPage = router.getRoutes().find(route => route.name === 'GenericScriptSubPage')!
    vi.spyOn(GetService, 'getScriptTypesApiScriptsTypesGet').mockResolvedValue({
      code: 200,
      types: ['Whimbox'],
    })
    const account = { scriptId: 'id', scriptType: 'Whimbox', userId: 'u' }
    subPage.meta.skipGuard = true
    try {
      await router.push({
        path: '/scripts/id/edit/plugin/Whimbox/page/detail',
        state: scriptEditorAccountReturnState(account),
      })
      expect(router.currentRoute.value.name).toBe('GenericScriptSubPage')
      expect(resolveScriptEditorAccountReturn(router, 'id')).toEqual(account)
    } finally {
      delete subPage.meta.skipGuard
    }
  })

  it('旧新增账号链接只创建一次账号并保留查询和锚点', async () => {
    const { default: router } = await import('./index')
    const { genericEditorRoutes } = await import('../../modules/scripts/scriptEditorRoutes')
    const component = { render: () => null }
    const add = genericEditorRoutes.find(route => route.name === 'GenericUserAdd')!
    router.addRoute({ ...add, meta: { ...add.meta, skipGuard: true } })
    router.addRoute({
      path: '/whimbox-edit/:scriptId/:scriptType/:userId',
      name: 'GenericUserEdit',
      component,
      meta: { skipGuard: true, scriptPage: 'userEdit' },
    })
    const create = vi.spyOn(Service, 'addUserApiScriptsUserAddPost').mockResolvedValue({
      code: 200,
      userId: 'new-user',
      data: {},
    })
    vi.spyOn(GetService, 'getScriptTypesApiScriptsTypesGet').mockResolvedValue({
      code: 200,
      types: ['Whimbox'],
    })
    const view = testView(defineComponent(() => () => h(RouterView)))
    view.app.use(router)
    view.stub({ ASpin: 'div' })
    try {
      await router.push('/scripts/s/users/add/whimbox?from=bookmark#account')
      view.mount()
      await vi.waitFor(() =>
        expect(router.currentRoute.value).toMatchObject({
          name: 'GenericUserEdit',
          params: { scriptId: 's', scriptType: 'Whimbox', userId: 'new-user' },
          query: { from: 'bookmark' },
          hash: '#account',
        })
      )
      expect(create).toHaveBeenCalledExactlyOnceWith({ scriptId: 's', firstOnly: undefined })
    } finally {
      view.app.unmount()
    }
  })

  it('按后端当前能力放行插件直达地址', async () => {
    const { default: router } = await import('./index')
    const component = {}
    router.addRoute({ path: '/demo15', component, meta: { skipGuard: true, scriptType: 'Demo15' } })
    router.addRoute({
      path: '/general-probe',
      component,
      meta: { skipGuard: true, scriptType: 'General' },
    })
    router.addRoute({
      path: '/plugins/market',
      name: 'PluginMarket',
      component,
      meta: { skipGuard: true },
    })
    const capabilities = vi.spyOn(GetService, 'getScriptTypesApiScriptsTypesGet')
    capabilities.mockResolvedValue({ code: 200, types: [] })
    await router.push('/general-probe')
    expect(router.currentRoute.value.path).toBe('/plugins/market')
    expect(capabilities).toHaveBeenCalledOnce()
    await router.push('/demo15')
    expect(router.currentRoute.value.path).toBe('/plugins/market')
    capabilities.mockResolvedValue({ code: 200, types: ['Demo15', 'General'] })
    await router.push('/general-probe')
    expect(router.currentRoute.value.path).toBe('/general-probe')
    await router.push('/demo15')
    expect(router.currentRoute.value.path).toBe('/demo15')
  })
})
