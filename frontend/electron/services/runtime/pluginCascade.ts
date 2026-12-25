import {
  canonicalPackage,
  type ConflictPlugin,
  type PluginConflictRow,
} from './pluginConflictReport'

/** 旧版依赖只用于列出可授权范围，不能把旧关系当成最终求解结果。 */
export function linkedRemovals(
  choices: readonly Pick<ConflictPlugin, 'pluginName' | 'dependents'>[],
  roots: readonly string[]
) {
  const graph = new Map(choices.map(item => [item.pluginName, item.dependents]))
  const linked = new Map<string, string[]>()
  for (const root of roots) {
    const seen = new Set([root])
    for (const name of seen) {
      for (const child of graph.get(name) ?? []) {
        if (seen.has(child)) continue
        seen.add(child)
        if (!roots.includes(child)) linked.set(child, [...(linked.get(child) ?? []), root])
      }
    }
  }
  return linked
}

/** 一次只放宽一个有冲突证据的直接依赖者，下一轮依然先尝试保留其下游。 */
export function nextRemoval(
  choices: readonly ConflictPlugin[],
  conflicts: readonly PluginConflictRow[],
  selected: readonly string[],
  allowed: readonly string[],
  requested: readonly string[]
) {
  const involved = new Set(conflicts.map(row => canonicalPackage(row.packageName)))
  for (const root of choices) {
    if (!selected.includes(root.pluginName) || !involved.has(canonicalPackage(root.packageName)))
      continue
    const choice = choices.find(
      p =>
        root.dependents.includes(p.pluginName) &&
        !!p.installedVersion &&
        involved.has(canonicalPackage(p.packageName)) &&
        allowed.includes(p.pluginName) &&
        !selected.includes(p.pluginName) &&
        !requested.includes(p.pluginName) &&
        !p.protected &&
        p.affectedData &&
        !p.affectedData.scripts &&
        !p.affectedData.plans
    )
    if (choice) return choice.pluginName
  }
}

/** 只保留用户明确授权且仍由至少一个移除项关联的下游。 */
export function remainingCascade(
  graph: readonly Pick<ConflictPlugin, 'pluginName' | 'dependents' | 'protected'>[],
  roots: readonly string[],
  installs: readonly { pluginName: string }[],
  allowed: readonly string[] = []
) {
  const linked = linkedRemovals(graph, roots)
  return allowed.filter(
    name =>
      linked.has(name) &&
      !installs.some(p => p.pluginName === name) &&
      !graph.some(p => p.pluginName === name && p.protected)
  )
}
