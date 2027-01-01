import {
  canonicalPackage,
  type PluginBatchSelection,
  type PluginConflictReport,
  type StartupPlan,
} from '../../../electron/services/runtime/pluginConflictReport'
import { resolvePluginIcon, type PluginView } from './pluginCenterModel'

/** 草稿展示请求版本。确认时只用锁定的实际变更，市场数据只补充名称和图标。 */
export function pluginBatchRows(
  views: readonly PluginView[],
  draft: PluginBatchSelection,
  plan?: StartupPlan,
  report?: PluginConflictReport
) {
  const byId = new Map(views.map(view => [view.pluginId, view]))
  const choices = plan?.choices ?? report?.choices ?? []
  const byPackage = new Map(choices.map(p => [canonicalPackage(p.packageName), p]))
  const byName = new Map(choices.map(p => [p.pluginName, p]))
  const issues = new Map(report?.conflicts.map(issue => [issue.pluginName, issue]))
  const packageIssues = new Map(
    report?.conflicts.map(issue => [canonicalPackage(issue.packageName), issue])
  )
  function row(
    pluginName: string,
    target?: { packageName: string; version: string; installedVersion?: string }
  ) {
    const choice = byName.get(pluginName)
    const view = byId.get(pluginName)
    const packageName = target?.packageName ?? choice?.packageName ?? view?.packageName
    const issue =
      issues.get(pluginName) ??
      (packageName ? packageIssues.get(canonicalPackage(packageName)) : undefined)
    const name = view?.name || choice?.displayName || issue?.displayName || pluginName
    const previous =
      target?.installedVersion ??
      choice?.installedVersion ??
      (plan ? null : view?.kind === 'installed' ? view.version : view?.installedVersion)
    const action: 'install' | 'update' | 'uninstall' = !target
      ? 'uninstall'
      : previous || (!plan && (view?.kind === 'installed' || view?.installed))
        ? 'update'
        : 'install'
    return {
      pluginName,
      packageName,
      name,
      previous,
      next: target?.version,
      action,
      issue,
      protected: choice?.protected,
      affectedData: choice?.affectedData ?? issue?.affectedData ?? null,
      icon:
        view?.icon ??
        resolvePluginIcon({
          uid: pluginName,
          pluginId: pluginName,
          displayName: name,
          core: false,
          appIcon: '',
        }),
    }
  }
  const requested = new Set(draft.installs.map(item => item.pluginName))
  const optional =
    report?.choices?.filter(p => !requested.has(p.pluginName)).map(p => row(p.pluginName)) ?? []
  // 可选卸载项只在复选列表出现一次。未列在报告里的原有卸载项仍可撤回。
  const uninstalls = plan?.changes.uninstalls ?? draft.uninstalls
  const removals = uninstalls.filter(name => plan || !byName.has(name)).map(name => row(name))
  const related = optional.filter(item => item.issue || uninstalls.includes(item.pluginName))
  const dependencies: StartupPlan['changes']['resolved'] = []
  const installs = plan
    ? plan.changes.resolved.flatMap(item => {
        const plugin = byPackage.get(canonicalPackage(item.packageName))
        if (plugin) return [row(plugin.pluginName, item)]
        dependencies.push(item)
        return []
      })
    : draft.installs.map(item => row(item.pluginName, item))
  return {
    items: [...installs, ...removals],
    optional,
    related,
    dependencies,
    removed: plan?.changes.removed ?? [],
    uninstalls,
  }
}
export type BatchRow = ReturnType<typeof pluginBatchRows>['items'][number]
