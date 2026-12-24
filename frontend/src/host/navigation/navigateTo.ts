import { useRouter, type Router, type LocationQueryRaw } from 'vue-router'

export function navigatorFor(router: Router) {
  return function navigateTo(
    path: string,
    options?: { replace?: boolean; query?: LocationQueryRaw }
  ) {
    const { replace = false, query } = options || {}
    if (replace) return router.replace({ path, query })
    return router.push({ path, query })
  }
}

export function useNavigateTo() {
  return navigatorFor(useRouter())
}
