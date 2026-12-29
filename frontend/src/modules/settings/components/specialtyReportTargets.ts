import type { ElectronAPI } from '@/core/types/electron'

interface ReportScript {
  uid: string
  type: string
  name?: string
  project?: string
}

type ReportOptions = Awaited<ReturnType<ElectronAPI['specialtyIssueReportOptions']>>

export function specialtyReportTargets(scripts: readonly ReportScript[], options: ReportOptions) {
  const seen = new Set<string>()
  const counts = new Map<string, number>()
  const targets = scripts.flatMap(({ uid, type, name, project }, index) => {
    const rule = options[type]
    if (!rule) return []
    // 专项级入口会收集整个专项。项目归属由主进程按真实安装识别，不能按显示名合并。
    let projectLabel = ''
    if (rule.scope === 'specialty') {
      if (seen.has(type)) return []
      seen.add(type)
    } else {
      const label = project && name && project !== name ? `${project} · ${name}` : project || name
      projectLabel = `${rule.displayName} · ${label || uid}`
      counts.set(projectLabel, (counts.get(projectLabel) ?? 0) + 1)
    }
    return [{ uid, scriptConfigType: type, projectLabel, position: index + 1 }]
  })

  // 过滤无导出规则的托管、合并专项入口后，按钮位置不再等于原托管列表中的序号。
  for (const target of targets) {
    if ((counts.get(target.projectLabel) ?? 0) > 1) {
      target.projectLabel += ` #${target.position}`
    }
  }
  return targets
}
