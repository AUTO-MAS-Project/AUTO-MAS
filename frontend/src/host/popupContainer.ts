export const DEFAULT_DROPDOWN_LIST_HEIGHT = 256
export const DEFAULT_DROPDOWN_OVERLAY_STYLE = Object.freeze({
  maxHeight: '256px',
  overflowY: 'auto',
})

export const PLUGIN_POPUP_SCOPE_ATTR = 'data-mas-popup-scope'
export const PLUGIN_POPUP_HOST_ATTR = 'data-mas-popup-host'
const POPUP_SCOPE_SELECTOR = `.mas-plugin-root[data-plugin-id], [data-plugin-ui], [${PLUGIN_POPUP_SCOPE_ATTR}]`
const POPUP_HOST_SELECTOR = `:scope > [${PLUGIN_POPUP_HOST_ATTR}]`

/**
 * 为插件与声明式表单解析显式注册的专用弹层宿主；未命中时回落到 document.body。
 *
 * 禁止将 Ant Design Vue Portal 直接挂到任意滚动祖先（如 .content-area 本体）或
 * triggerNode.parentElement 这类由 Vue 管理动态子节点的容器：卸载移除 Portal 时
 * 会让 Vue patch 预捕获的 nextSibling 锚点失效并触发 insertBefore 崩溃。
 */
export function resolvePluginPopupContainer(triggerNode?: HTMLElement): HTMLElement {
  const scope = triggerNode?.closest?.(POPUP_SCOPE_SELECTOR) as HTMLElement | null
  const dedicatedHost = scope?.querySelector?.(POPUP_HOST_SELECTOR) as HTMLElement | null
  if (dedicatedHost) return dedicatedHost

  if (typeof document === 'undefined') {
    return triggerNode as HTMLElement
  }
  return document.body
}
