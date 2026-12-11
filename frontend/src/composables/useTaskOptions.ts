import { GetService, TaskMode, type PowerSignal, type TaskCreateIn } from '@/api'
import { queryClient } from '@/services/queryClient'
import { queryRequest } from '@/utils/queryRequest'
import { translate as t } from '@/i18n'
import { indexed, targetRequest, type TaskScopeDraft, type TaskScopeEntry } from './taskSelection'
import type { ConfigSnapshot } from '@/services/configUiSync'

export interface TaskTarget {
  value: string
  label: string
  name: string
  kind: 'queue' | 'script'
  afterAccomplish?: PowerSignal
}

export interface TaskTargetSnapshot extends ConfigSnapshot {
  targets: TaskTarget[]
}

/** 声明式插件按声明字段名返回（info.name / info.enabled），原生专项仍是 Info.Name / Info.Status。 */
interface ContractAccountInfo {
  Name?: string | null
  name?: string | null
  Status?: boolean | null
  enabled?: boolean | null
  RemainedDay?: number | null
}

const readAccountInfo = (config: unknown) => {
  const declared = config as
    | { Info?: ContractAccountInfo; info?: ContractAccountInfo }
    | undefined
  const info = declared?.Info ?? declared?.info ?? {}
  return {
    name: info.Name ?? info.name ?? '',
    enabled: (info.Status ?? info.enabled) !== false,
    remainedDay: info.RemainedDay ?? -1,
  }
}

/** 队列与托管候选来自同一次读取。 */
export function fetchTaskTargetSnapshot(): Promise<TaskTargetSnapshot> {
  return queryClient.fetchQuery({
    queryKey: ['task-config-targets'],
    staleTime: 0,
    queryFn: async ({ signal }) => {
      const [queues, scripts] = await Promise.all([
        queryRequest(signal, () => GetService.getQueuesApiQueueGetPost({})),
        queryRequest(signal, () => GetService.getScriptApiScriptsGetPost({})),
      ])
      if (queues.code !== 200) throw new Error(queues.message)
      if (scripts.code !== 200) throw new Error(scripts.message)
      const targets = [
        ...queues.index.map(item => ({
          value: item.uid,
          name: queues.data[item.uid]?.Info?.Name ?? item.uid,
          label: `${t('core.scheduler.scope.queue')} · ${queues.data[item.uid]?.Info?.Name ?? item.uid}`,
          kind: 'queue' as const,
          afterAccomplish: queues.data[item.uid]?.Info?.AfterAccomplish ?? undefined,
        })),
        ...scripts.index.map(item => {
          const name = readAccountInfo(scripts.data[item.uid]).name || item.uid
          return {
            value: item.uid,
            name,
            label: `${t('core.scheduler.scope.script')} · ${name}`,
            kind: 'script' as const,
          }
        }),
      ]
      return {
        targets,
        uiSources: [...(queues.uiSources ?? []), ...(scripts.uiSources ?? [])],
      }
    },
  })
}

/** 候选目标只读取配置，不因运行锁而消失；共享同一轮在途查询。 */
export async function fetchTaskTargets(
  read?: (snapshot: ConfigSnapshot) => void
): Promise<TaskTarget[]> {
  const snapshot = await fetchTaskTargetSnapshot()
  read?.(snapshot)
  return snapshot.targets
}

export async function configuredTaskRequest(
  uid: string,
  mode = TaskMode.AUTO_PROXY
): Promise<TaskCreateIn> {
  const target = (await fetchTaskTargets()).find(item => item.value === uid)
  if (!target) throw new Error(t('core.scheduler.scope.targetMissing'))
  return targetRequest(target, mode)
}

/** 每个队列项独立展开；重复托管共享用户名单读取，不共享选择状态。 */
export async function fetchTaskScope(target: TaskTarget, targets: TaskTarget[]) {
  const scripts = new Map(
    targets.filter(item => item.kind === 'script').map(item => [item.value, item])
  )
  const entries: { uid: string; scriptId: string }[] = []
  if (target.kind === 'queue') {
    const response = await GetService.getItemApiQueueItemGetPost({ queueId: target.value })
    if (response.code !== 200) throw new Error(response.message)
    for (const item of response.index) {
      const scriptId = response.data[item.uid]?.Info?.ScriptId
      if (!scriptId || scriptId === '-') continue
      entries.push({ uid: item.uid, scriptId })
    }
  } else entries.push({ uid: target.value, scriptId: target.value })
  const pending = new Map<string, Promise<TaskScopeEntry['users']>>()
  const users = (scriptId: string) => {
    let request = pending.get(scriptId)
    if (!request) {
      request = queryClient.fetchQuery({
        queryKey: ['task-config-users', scriptId],
        staleTime: 0,
        queryFn: async ({ signal }) => {
          const response = await queryRequest(signal, () =>
            GetService.getUserApiScriptsUserGetPost({ scriptId })
          )
          if (response.code !== 200) throw new Error(response.message)
          return response.index.map(item => {
            const config = response.data[item.uid]
            if (!config) throw new Error(t('core.scheduler.scope.targetMissing'))
            const info = readAccountInfo(config)
            return {
              uid: item.uid,
              name: info.name || item.uid,
              enabled: info.enabled,
              remainedDay: info.remainedDay,
            }
          })
        },
      })
      pending.set(scriptId, request)
    }
    return request
  }
  const scope: TaskScopeDraft = {
    uid: target.value,
    kind: target.kind,
    selection: 'all',
    params: {},
    entries: await Promise.all(
      entries.map(async entry => {
        const script = scripts.get(entry.scriptId)
        if (!script) throw new Error(t('core.scheduler.scope.targetMissing'))
        return {
          ...entry,
          name: script.name,
          selection: 'all' as const,
          selected: [],
          params: {},
          users: await users(entry.scriptId),
        }
      })
    ),
  }
  return scope
}

/** [兼容旧专项] 存量配置按钮只携带目标 UUID；插件入口直接提供托管及用户要求树。 */
export async function configSessionRequest(
  uid: string,
  mode: TaskMode,
  kind: 'queue' | 'script' | 'user' | 'unknown',
  params: NonNullable<TaskCreateIn['tasks']['0']['params']> = {}
): Promise<TaskCreateIn> {
  const targets = await fetchTaskTargets()
  const script = targets.find(item => item.kind === 'script' && item.value === uid)
  if (script && kind !== 'user')
    return { mode, tasks: indexed([{ uid, params, children: indexed([{ uid: 'default' }]) }]) }
  for (const target of targets.filter(item => item.kind === 'script')) {
    const response = await GetService.getUserApiScriptsUserGetPost({ scriptId: target.value })
    if (response.code !== 200) throw new Error(response.message)
    if (response.index.some(item => item.uid === uid)) {
      return { mode, tasks: indexed([{ uid: target.value, params, children: indexed([{ uid }]) }]) }
    }
  }
  throw new Error(t('core.scheduler.scope.targetMissing'))
}
