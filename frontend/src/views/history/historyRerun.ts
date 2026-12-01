import { TaskMode, type TaskCreateIn } from '@/api'
import type { TaskTarget } from '@/composables/useTaskOptions'

/** 历史记录只保存显示名，重跑前要回到当前配置重新认出托管与账号。 */
export interface RerunUser {
  uid: string
  name: string
  enabled: boolean
  remainedDay: number
}

export interface RerunTarget {
  scriptId: string
  scriptName: string
  userId: string
  userName: string
}

export type HistoryRerunProblem =
  | { kind: 'scriptMissing'; scriptName: string }
  | { kind: 'userMissing'; scriptName: string; userName: string }
  | { kind: 'userDisabled'; scriptName: string; userName: string }
  | { kind: 'ambiguous'; scriptName: string; userName: string }

/** 记录对应的配置已不存在或无法唯一确定；调用方负责翻译成提示。 */
export class HistoryRerunError extends Error {
  readonly problem: HistoryRerunProblem

  constructor(problem: HistoryRerunProblem) {
    super(problem.kind)
    this.name = 'HistoryRerunError'
    this.problem = problem
  }
}

/** 同名托管逐个读取账号，只有唯一命中才允许重跑。 */
export async function resolveRerunTarget(
  record: { script_name: string; username: string },
  targets: TaskTarget[],
  loadUsers: (scriptId: string) => Promise<RerunUser[]>
): Promise<RerunTarget> {
  const scripts = targets.filter(item => item.kind === 'script' && item.name === record.script_name)
  if (!scripts.length)
    throw new HistoryRerunError({ kind: 'scriptMissing', scriptName: record.script_name })

  const matches: { target: RerunTarget; user: RerunUser }[] = []
  for (const script of scripts) {
    for (const user of await loadUsers(script.value)) {
      if (user.name !== record.username) continue
      matches.push({
        target: {
          scriptId: script.value,
          scriptName: script.name,
          userId: user.uid,
          userName: user.name,
        },
        user,
      })
    }
  }

  if (matches.length > 1)
    throw new HistoryRerunError({
      kind: 'ambiguous',
      scriptName: record.script_name,
      userName: record.username,
    })
  if (!matches.length)
    throw new HistoryRerunError({
      kind: 'userMissing',
      scriptName: record.script_name,
      userName: record.username,
    })
  const { target, user } = matches[0]
  // 精简显示的账号同样会被执行层跳过，直接说明原因，避免重跑出一次「跳过」。
  if (!user.enabled || user.remainedDay === 0)
    throw new HistoryRerunError({
      kind: 'userDisabled',
      scriptName: record.script_name,
      userName: record.username,
    })
  return target
}

/** 只重跑这条记录对应的托管与账号，不经过队列，也不带队列的前后置动作。 */
export function rerunRequest(target: Pick<RerunTarget, 'scriptId' | 'userId'>): TaskCreateIn {
  return {
    mode: TaskMode.AUTO_PROXY,
    tasks: {
      '0': {
        uid: '-',
        children: {
          '0': { uid: target.scriptId, children: { '0': { uid: target.userId } } },
        },
      },
    },
  }
}
