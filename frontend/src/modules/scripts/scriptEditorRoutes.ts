import { useRouter, type HistoryState, type Router, type RouteRecordRaw } from 'vue-router'
import { isMaaFWFamily } from '@/core/scripts/maafwFamily'
import { PLUGIN_EDITOR_SCRIPT_TYPES, type PluginEditorScriptType } from '@/core/scripts/script'

const editorPaths = {
  script: (suffix: string) => `/scripts/:id/edit/${suffix}`,
  userAdd: (suffix: string) => `/scripts/:scriptId/users/add/${suffix}`,
  userEdit: (suffix: string) => `/scripts/:scriptId/users/:userId/edit/${suffix}`,
}

export type ScriptEditorKind = keyof typeof editorPaths
const genericPanelRoute = {
  script: 'GenericScriptEdit',
  setup: 'GenericScriptSetup',
  user: 'GenericUserEdit',
} as const

const accountReturnStateKey = 'autoMasScriptEditorAccountReturn'

export interface ScriptEditorAccountReturnTarget {
  scriptId: string
  scriptType: string
  userId: string
}

export function scriptEditorAccountReturnState({
  scriptId,
  scriptType,
  userId,
}: ScriptEditorAccountReturnTarget): HistoryState {
  return { [accountReturnStateKey]: { scriptId, scriptType, userId } }
}

export function resolveScriptEditorAccountReturn(
  router: Router,
  currentScriptId: string
): ScriptEditorAccountReturnTarget | undefined {
  const state = router.options.history.state ?? globalThis.window?.history?.state
  const target: unknown = state?.[accountReturnStateKey]
  if (!target || typeof target !== 'object' || Array.isArray(target)) return
  const { scriptId, scriptType, userId } = target as Record<string, unknown>
  if (
    typeof scriptId === 'string' &&
    scriptId.trim() &&
    scriptId === currentScriptId &&
    typeof scriptType === 'string' &&
    scriptType.trim() &&
    typeof userId === 'string' &&
    userId.trim()
  ) {
    return { scriptId, scriptType, userId }
  }
}

type ScriptEditorParams = {
  setup: { id: string }
  script: { id: string }
  userAdd: { scriptId: string }
  user: { scriptId: string; userId: string }
  userEdit: { scriptId: string; userId: string }
}

declare module 'vue-router' {
  interface RouteMeta {
    scriptType?: string
    scriptPage?: ScriptEditorKind | 'setup'
  }
}

const genericEditor = () => import('@/modules/scripts/configEditor/ConfigEditor.vue')
// 仅保留已发布旧地址的兼容跳转，不承载专项显示资料。
const pluginRouteSuffixes: Record<PluginEditorScriptType, string> = {
  General: 'general',
  MAA: 'maa',
  SRC: 'src',
  Whimbox: 'whimbox',
  BetterGI: 'bettergi',
  MaaFW: 'maafw',
  M9A: 'm9a',
  MSS: 'mss',
  OkNte: 'oknte',
  MaaEnd: 'maaend',
  ZzzOd: 'zzzod',
  BAAH: 'baah',
  Okww: 'okww',
  HSR: 'hsr',
}

export const pluginEditorRedirects: RouteRecordRaw[] = [
  ...PLUGIN_EDITOR_SCRIPT_TYPES.flatMap<RouteRecordRaw>(scriptType => [
    {
      path: editorPaths.script(pluginRouteSuffixes[scriptType]),
      redirect: to => ({
        name: genericPanelRoute.script,
        params: { scriptId: to.params.id, scriptType },
      }),
    },
    {
      path: editorPaths.userAdd(pluginRouteSuffixes[scriptType]),
      redirect: to => ({
        name: 'GenericUserAdd',
        params: { scriptId: to.params.scriptId, scriptType },
      }),
    },
    {
      path: editorPaths.userEdit(pluginRouteSuffixes[scriptType]),
      redirect: to => ({
        name: genericPanelRoute.user,
        params: { scriptId: to.params.scriptId, userId: to.params.userId, scriptType },
      }),
    },
  ]),
  ...PLUGIN_EDITOR_SCRIPT_TYPES.filter(isMaaFWFamily).map<RouteRecordRaw>(scriptType => ({
    path: '/scripts/:id/setup/' + pluginRouteSuffixes[scriptType],
    redirect: to => ({
      name: genericPanelRoute.setup,
      params: { scriptId: to.params.id, scriptType },
    }),
  })),
  {
    path: '/scripts/:scriptId/users/:userId/cultivate/maa',
    redirect: to => ({
      name: 'GenericUserSubPage',
      params: {
        scriptId: to.params.scriptId,
        userId: to.params.userId,
        scriptType: 'MAA',
        pageId: 'cultivation',
      },
    }),
  },
]

export const genericEditorRoutes: RouteRecordRaw[] = [
  {
    path: editorPaths.userAdd('plugin/:scriptType'),
    name: 'GenericUserAdd',
    component: () => import('@/modules/scripts/configEditor/PluginUserAdd.vue'),
    props: true,
    meta: { title: 'core.comp.addUser', scriptPage: 'userAdd' },
  },
  {
    path: '/scripts/:scriptId/setup/plugin/:scriptType',
    name: genericPanelRoute.setup,
    component: genericEditor,
    props: { mode: 'script', setup: true },
    meta: { title: 'core.comp.editScript', scriptPage: 'setup' },
  },
  {
    path: '/scripts/:scriptId/edit/plugin/:scriptType',
    name: genericPanelRoute.script,
    component: genericEditor,
    props: { mode: 'script' },
    meta: { title: 'core.comp.editScript', scriptPage: 'script', viewKey: 'config-script' },
  },
  {
    path: '/scripts/:scriptId/edit/plugin/:scriptType/page/:pageId',
    name: 'GenericScriptSubPage',
    component: genericEditor,
    props: route => ({ mode: 'script', subPage: String(route.params.pageId ?? '') }),
    meta: { title: 'core.comp.editScript', scriptPage: 'script', viewKey: 'config-script' },
  },
  {
    path: editorPaths.userEdit('plugin/:scriptType'),
    name: genericPanelRoute.user,
    component: genericEditor,
    props: { mode: 'user' },
    meta: { title: 'core.comp.editUser', scriptPage: 'userEdit', viewKey: 'config-user' },
  },
  {
    path: '/scripts/:scriptId/users/:userId/edit/plugin/:scriptType/page/:pageId',
    name: 'GenericUserSubPage',
    component: genericEditor,
    props: route => ({ mode: 'user', subPage: String(route.params.pageId ?? '') }),
    meta: { title: 'core.comp.editUser', scriptPage: 'userEdit', viewKey: 'config-user' },
  },
]

/** 编辑器统一使用插件路由，旧书签由 pluginEditorRedirects 转入。 */
export function useScriptEditorNavigation() {
  const router = useRouter()
  return <K extends keyof ScriptEditorParams>(
    type: string,
    kind: K,
    params: ScriptEditorParams[K],
    state?: HistoryState
  ) => {
    const generic =
      kind === 'setup'
        ? genericPanelRoute.setup
        : kind === 'script'
          ? genericPanelRoute.script
          : kind === 'userEdit' || kind === 'user'
            ? genericPanelRoute.user
            : PLUGIN_EDITOR_SCRIPT_TYPES.some(scriptType => scriptType === type)
              ? 'GenericUserAdd'
              : null
    if (!generic) return false
    const ids = 'id' in params ? { scriptId: params.id } : params
    void router.push({ name: generic, params: { ...ids, scriptType: type }, state })
    return true
  }
}

export function useScriptEditorReturn() {
  const router = useRouter()
  const openEditor = useScriptEditorNavigation()
  return (currentScriptId?: string) => {
    const account = currentScriptId && resolveScriptEditorAccountReturn(router, currentScriptId)
    if (account) {
      const { scriptId, scriptType, userId } = account
      if (openEditor(scriptType, 'user', { scriptId, userId })) return
    }
    void router.push({ name: 'Scripts' })
  }
}
