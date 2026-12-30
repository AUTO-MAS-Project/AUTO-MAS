import {
  actionEditable,
  actionVisible,
  toggleState,
  type InstalledPluginView,
  type MarketEntryView,
} from '../pluginCenterModel'
export { installProgressPercent } from '../pluginMetrics'

/**
 * 已安装页签的批量管理与更新进度纯计算。
 * 是否可操作仍以后端界面提示为准，不在这里比较版本号或猜测依赖。
 */

/** 非核心插件且至少存在一种当前可执行的批量操作时才允许勾选。 */
export function canBatchSelect(view: InstalledPluginView): boolean {
  if (view.core) return false
  const toggle = toggleState(view)
  if (toggle.visible && toggle.editable) return true
  if (
    view.upgrade &&
    actionVisible(view.upgrade, 'install') &&
    actionEditable(view.upgrade, 'install')
  )
    return true
  return actionVisible(view, 'uninstall') && actionEditable(view, 'uninstall')
}

/** 所选插件里可以批量更新的目录条目。 */
export function batchUpdateTargets(views: readonly InstalledPluginView[]): MarketEntryView[] {
  return views.flatMap(view =>
    view.upgrade &&
    actionVisible(view.upgrade, 'install') &&
    actionEditable(view.upgrade, 'install')
      ? [view.upgrade]
      : []
  )
}

/** 所选插件里当前处于停用状态、可批量启用的插件。 */
export function batchEnableTargets(views: readonly InstalledPluginView[]): InstalledPluginView[] {
  return views.filter(view => {
    const toggle = toggleState(view)
    return !toggle.checked && toggle.visible && toggle.action === 'enable' && toggle.editable
  })
}

/** 所选插件里当前处于启用状态、可批量停用的插件。 */
export function batchDisableTargets(views: readonly InstalledPluginView[]): InstalledPluginView[] {
  return views.filter(view => {
    const toggle = toggleState(view)
    return toggle.checked && toggle.visible && toggle.action === 'disable' && toggle.editable
  })
}

/** 所选插件里可批量卸载的插件（核心插件、仅剩源码漂移和不可执行的条目排除）。 */
export function batchUninstallTargets(
  views: readonly InstalledPluginView[]
): InstalledPluginView[] {
  return views.filter(
    view =>
      !view.core &&
      view.pluginId !== null &&
      view.drift !== 'package_removed' &&
      actionVisible(view, 'uninstall') &&
      actionEditable(view, 'uninstall')
  )
}
