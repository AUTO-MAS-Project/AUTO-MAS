import { TaskMode, type TaskCreateIn } from '@/api'
import type { TaskTarget } from '@/composables/useTaskOptions'

/** 历史记录归档时保存的托管/账号标识；旧记录没有，不能按名字猜。 */
export interface RerunRecordIdentity {
  script_name: string
  username: string
  script_id?: string | null
  user_id?: string | null
}

/** 历史记录只保存显示名；重跑必须回到当前配置按归档 ID 找回目标。 */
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
  | { kind: 'missingIdentity'; scriptName: string; userName: string }
  | { kind: 'scriptMissing'; scriptName: string }
  | { kind: 'userMissing'; scriptName: string; userName: string }
  | { kind: 'userDisabled'; scriptName: string; userName: string }

/** 记录缺少标识或对应配置已不存在；调用方负责翻译成提示。 */
export class HistoryRerunError extends Error {
  readonly problem: HistoryRerunProblem

  constructor(problem: HistoryRerunProblem) {
    super(problem.kind)
    this.name = 'HistoryRerunError'
    this.problem = problem
  }
}

/** 按归档 ID 找回托管与账号，并校验归属和可执行状态；名字只用于展示。 */
export async function resolveRerunTarget(
  record: RerunRecordIdentity,
  targets: TaskTarget[],
  loadUsers: (scriptId: string) => Promise<RerunUser[]>
): Promise<RerunTarget> {
  const scriptId = record.script_id
  const userId = record.user_id
  if (!scriptId || !userId)
    throw new HistoryRerunError({
      kind: 'missingIdentity',
      scriptName: record.script_name,
      userName: record.username,
    })

  const script = targets.find(item => item.kind === 'script' && item.value === scriptId)
  if (!script)
    throw new HistoryRerunError({ kind: 'scriptMissing', scriptName: record.script_name })

  const users = await loadUsers(scriptId)
  const user = users.find(item => item.uid === userId)
  if (!user)
    throw new HistoryRerunError({
      kind: 'userMissing',
      scriptName: script.name,
      userName: record.username,
    })
  // 精简显示的账号同样会被执行层跳过，直接说明原因，避免重跑出一次「跳过」。
  if (!user.enabled || user.remainedDay === 0)
    throw new HistoryRerunError({
      kind: 'userDisabled',
      scriptName: script.name,
      userName: user.name,
    })

  return { scriptId, scriptName: script.name, userId, userName: user.name }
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
