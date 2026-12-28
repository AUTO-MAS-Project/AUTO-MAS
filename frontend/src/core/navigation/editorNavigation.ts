import { onScopeDispose } from 'vue'
import type { RouteLocation, RouteLocationNormalized, Router } from 'vue-router'

type NavigationTarget = RouteLocationNormalized | RouteLocation

export function routeViewKey({ meta, params, path }: RouteLocationNormalized) {
  const key = meta.viewKey
  if (key !== 'config-script' && key !== 'config-user') return key ?? path
  // 主、子页共享草稿和会话，切换配置时让旧实例独立收尾。
  return JSON.stringify([key, params.scriptType, params.scriptId, params.userId])
}

// 切换账号会复用路由记录，不触发组件离页守卫。必须先于插件能力查询记录本次导航。
const editors = new WeakMap<Router, (target: NavigationTarget) => void>()

export function registerEditorNavigation(router: Router) {
  router.beforeEach(to => editors.get(router)?.(to.redirectedFrom ?? to))
}

export function useEditorNavigation(router: Router, invalidations: () => number) {
  const starts = new WeakMap<NavigationTarget, number>()
  const record = (target: NavigationTarget) => {
    // 重定向仍是同一次离页。用户重新点击相同地址会获得新的路由对象。
    if (!starts.has(target)) starts.set(target, invalidations())
  }
  editors.set(router, record)
  onScopeDispose(() => {
    if (editors.get(router) === record) editors.delete(router)
  })
  return (to: RouteLocationNormalized) => {
    const version = starts.get(to.redirectedFrom ?? to)
    return version === undefined || version === invalidations()
  }
}
