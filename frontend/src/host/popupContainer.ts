export const DEFAULT_DROPDOWN_LIST_HEIGHT = 256
export const DEFAULT_DROPDOWN_OVERLAY_STYLE = Object.freeze({
  maxHeight: '256px',
  overflowY: 'auto',
})

export function resolvePluginPopupContainer(triggerNode?: HTMLElement): HTMLElement {
  const scopedPanel = triggerNode?.closest?.(
    '.mas-plugin-root[data-plugin-id], [data-plugin-ui]'
  ) as HTMLElement | null
  if (scopedPanel) return scopedPanel

  if (typeof document === 'undefined') {
    return triggerNode as HTMLElement
  }
  if (!triggerNode) return document.body

  let current = triggerNode.parentElement
  while (current && current !== document.body) {
    const style =
      typeof window !== 'undefined' && typeof window.getComputedStyle === 'function'
        ? window.getComputedStyle(current)
        : null
    if (style && (style.overflowY === 'auto' || style.overflowY === 'scroll')) {
      return current
    }
    current = current.parentElement
  }
  return triggerNode.parentElement ?? document.body
}
