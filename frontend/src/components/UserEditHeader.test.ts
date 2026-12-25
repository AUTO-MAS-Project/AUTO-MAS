// @vitest-environment vue-client
import { expect, it, vi } from 'vite-plus/test'
import { defineComponent, h } from 'vue'
import { createI18n } from 'vue-i18n'
import { createMemoryHistory, createRouter, RouterView, type RouteLocationRaw } from 'vue-router'
import { fire, testView } from '../../tests/vueRenderer'
import UserEditHeader from './UserEditHeader.vue'
import {
  genericEditorRoutes,
  resolveScriptEditorAccountReturn,
  useScriptEditorReturn,
} from '@/router/scriptEditorRoutes'

vi.mock('@/components/OpenUserConfigFolderButton.vue', () => ({ default: { render: () => null } }))

const scriptPath = '/scripts/s/edit/plugin/General'
const accountPath = '/scripts/s/users/u/edit/plugin/General'

async function mountEditors(path: string, scriptRoute?: RouteLocationRaw) {
  const accountHeader = defineComponent(
    () => () =>
      h(UserEditHeader, {
        scriptId: 's',
        scriptName: 'Script',
        isEdit: true,
        userId: 'u',
        scriptEditSegment: 'plugin/General',
        scriptRoute,
      })
  )
  const scriptHeader = defineComponent(() => {
    const returnFromEditor = useScriptEditorReturn()
    return () => h('button', { onClick: () => returnFromEditor('s') }, 'Back')
  })
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      ...genericEditorRoutes.map(({ name, path, meta }) => ({
        name,
        path,
        meta,
        component: name === 'GenericScriptEdit' ? scriptHeader : accountHeader,
      })),
      { path: '/scripts', name: 'Scripts', component: { render: () => null } },
    ],
  })
  await router.push(path)
  const view = testView(defineComponent(() => () => h(RouterView)))
  view.stub({ ABreadcrumb: 'nav', ABreadcrumbItem: 'span', ASpace: 'div', AButton: 'button' })
  view.app.use(router).use(createI18n({ legacy: false, locale: 'en', missingWarn: false }))
  view.mount()
  return { ...view, router }
}

it.each([
  ['segment', undefined, scriptPath],
  ['path', `${scriptPath}?from=account#heading`, `${scriptPath}?from=account#heading`],
  [
    'named route',
    {
      name: 'GenericScriptEdit',
      params: { scriptType: 'General', scriptId: 's' },
      state: { other: true },
    },
    scriptPath,
  ],
] as const)('通用账号通过 %s 面包屑编辑托管并返回', async (_, scriptRoute, destination) => {
  const view = await mountEditors(accountPath, scriptRoute)
  try {
    await fire(view.find('a', 'Script')!, 'onClick', { preventDefault() {} })
    await vi.waitFor(() => expect(view.router.currentRoute.value.fullPath).toBe(destination))
    expect(resolveScriptEditorAccountReturn(view.router, 's')).toEqual({
      scriptId: 's',
      scriptType: 'General',
      userId: 'u',
    })
    if (typeof scriptRoute === 'object') expect(view.router.options.history.state.other).toBe(true)
    await fire(view.find('button', 'Back')!, 'onClick')
    await vi.waitFor(() => expect(view.router.currentRoute.value.path).toBe(accountPath))
  } finally {
    view.app.unmount()
  }
})

it('直接打开通用托管设置时返回列表', async () => {
  const view = await mountEditors(scriptPath)
  try {
    await fire(view.find('button', 'Back')!, 'onClick')
    await vi.waitFor(() => expect(view.router.currentRoute.value.name).toBe('Scripts'))
  } finally {
    view.app.unmount()
  }
})
