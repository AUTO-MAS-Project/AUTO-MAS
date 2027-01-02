import type { SchedulerSessionHint, SchedulerTaskTree, TaskScriptItem_info } from '@/api'
import type {
  TaskSessionView,
  WSTaskCompletedData,
  WSTaskScriptInfoData,
} from '@/core/websocket/types'

export interface TaskOverviewProjection {
  task_info: WSTaskScriptInfoData[]
}

/** 面板内部完成数据；task_info 由树投影生成，不属于 WS 契约。 */
export type TaskCompletionView = Omit<WSTaskCompletedData, 'task'> & TaskOverviewProjection

/** 只读本次受理的快照，不从当前配置、选项列表或运行状态文本倒推目标。 */
function projectSession(
  info?: TaskScriptItem_info | null,
  hint?: SchedulerSessionHint
): TaskSessionView | undefined {
  if (!info?.execution_session) return undefined
  const target = info.execution_session.kind ?? 'main'
  const temporary = hint?.temporaryKind
  const fallback = info.execution_session_fallback
  const requested = fallback?.requested.kind ?? temporary
  return {
    target,
    username: hint?.username || undefined,
    temporary: !!temporary,
    fallback:
      target === 'main' && requested && requested !== target
        ? {
            requested,
            reason: fallback
              ? (fallback.reason ?? 'mode_changed') === 'mode_changed'
                ? 'mode_changed'
                : fallback.reason === 'platform_unsupported'
                  ? 'platform_unsupported'
                  : 'unknown'
              : 'unsupported_config',
          }
        : undefined,
  }
}

/** 展示以运行 UUID 为键；原配置 UUID 只从 info 属性读取。 */
export function projectTaskTree(tree: SchedulerTaskTree): WSTaskScriptInfoData[] {
  return (tree.scripts?.order ?? []).flatMap(s => {
    const script = tree.scripts?.data?.[s.uid]
    if (!script) return []
    return [
      {
        script_id: s.uid,
        config_id: script.info?.script_id ?? '',
        name: script.info?.name ?? '',
        status: script.info?.status ?? '等待',
        session: projectSession(script.info, tree.sessionHints?.[s.uid]),
        current: tree.current?.index === s.uid,
        currentUserName: script.current?.index
          ? (script.users?.data?.[script.current.index]?.info?.name ?? undefined)
          : undefined,
        userList: (script.users?.order ?? []).flatMap(u => {
          const user = script.users?.data?.[u.uid]
          return user
            ? [
                {
                  user_id: u.uid,
                  config_id: user.info?.user_id ?? '',
                  name: user.info?.name ?? '',
                  status: user.info?.status ?? '等待',
                },
              ]
            : []
        }),
      },
    ]
  })
}
