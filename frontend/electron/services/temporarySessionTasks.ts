import type { DesktopQueueResult } from './desktopSessionProtocol'
import { beginMainFeature } from './featureAnalytics'

type Candidate = {
  itemId: string
  scriptId: string
  label: string
  reason?: DesktopQueueResult['reason']
}
export type TemporaryPlan = DesktopQueueResult & { items?: Candidate[]; planRevision?: string }

type Command = <T extends object>(action: string, body: object, signal?: AbortSignal) => Promise<T>
type Options = { channelId?: string; signal?: AbortSignal }

export async function previewTargets(post: Command, targets: string[], options: Options) {
  const { results, code, channelId } = await post<{
    results: TemporaryPlan[]
    code?: string
    channelId?: string
  }>(
    'temporary',
    { targets, preview: true, ...(options.channelId ? { channelId: options.channelId } : {}) },
    options.signal
  )
  if (code) throw new Error(code)
  // 旧版宿主可能忽略 channelId；拒绝这样的预览，不用未确认的目的地启动任务。
  if (options.channelId && channelId !== options.channelId)
    throw new Error('local_channel_unavailable')
  // A previous backend may ignore the submitted revision. Never connect or dispatch a
  // temporary selection unless that backend included its own preview revision.
  return results.map(row =>
    row.code || (typeof row.planRevision === 'string' && row.planRevision)
      ? row
      : { ...row, code: 'temporary_preview_unsupported' }
  )
}

export async function dispatchTargets(
  post: Command,
  targets: TemporaryPlan[],
  confirmedMain: [string, string][],
  options: Options & { mainOnly?: boolean }
) {
  const operations = targets.map(() => beginMainFeature('task_start_result'))
  let queues: DesktopQueueResult[] = []
  try {
    const result = await post<{ results: DesktopQueueResult[]; code?: string }>(
      'temporary',
      {
        targets: targets.map(row => row.queueId),
        confirmedMain,
        expectedRevisions: Object.fromEntries(targets.map(row => [row.queueId, row.planRevision])),
        ...(options.channelId ? { channelId: options.channelId } : {}),
        ...(options.mainOnly ? { mainOnly: true } : {}),
      },
      options.signal
    )
    if (result.code) throw new Error(result.code)
    queues = result.results
    return queues
  } finally {
    targets.forEach((row, i) =>
      operations[i].finish({
        source: 'desktop_session',
        mode: 'AutoProxy',
        target_kind: row.targetKind,
        outcome: queues[i]?.taskId ? 'accepted' : 'failure',
      })
    )
  }
}

/** 本次启动只投递到指定通道。不能在该通道运行的项不自动改派到主桌面。 */
export async function startTemporaryChannelTask(
  post: Command,
  channelId: string,
  target: string,
  stillAllowed: () => boolean
) {
  const options = { channelId }
  const plan = await previewTargets(post, [target], options)
  const row = plan.find(item => item.queueId === target)
  if (!row) throw new Error('target_missing')
  if (row.code)
    throw new Error(row.code === 'unsupported_target' ? row.reason || row.code : row.code)
  if (!row.items?.length) throw new Error('no_runnable_tasks')
  if (row.items.some(item => item.reason === 'plugin_unsupported'))
    throw new Error('plugin_unsupported')
  if (row.items.some(item => item.reason)) throw new Error('unsupported_target')
  if (!stillAllowed()) throw new Error('local_channel_unavailable')
  const [started] = await dispatchTargets(post, [row], [], options)
  if (!started?.taskId || started.queueId !== target) {
    const code = started?.code
    throw new Error((code === 'unsupported_target' && started?.reason) || code || 'dispatch_failed')
  }
  return started
}
