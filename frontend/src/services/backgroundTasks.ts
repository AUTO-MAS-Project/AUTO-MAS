import { Service, type BackgroundTaskResult, type ComponentHint, type UiHintsMap } from '@/api'

export const triggerBusy = (hint?: ComponentHint) =>
  hint?.state === 'busy' || hint?.state === 'cancelling'

export function activeActions(hints?: UiHintsMap | null) {
  return Object.entries(hints ?? {}).flatMap(([group, fields]) =>
    fields.flatMap(hint =>
      hint.field && triggerBusy(hint)
        ? [
            {
              group,
              field: hint.field,
              cancelling: hint.state === 'cancelling',
              cancellable: hint.cancellable === true,
            },
          ]
        : []
    )
  )
}

/** 仅发起方等本次回执。查询失败不重发命令，过期或离开页面时不可推断成功。 */
export async function waitForBackgroundTask(
  taskId?: string,
  disposed?: () => boolean,
  onUpdate?: (result: BackgroundTaskResult) => void
) {
  let misses = 0
  while (taskId && !disposed?.()) {
    try {
      const { code, data } = await Service.getBackgroundTaskApiBackgroundTasksGetPost({ taskId })
      if (code !== 200 || !data) return
      if (data.state !== 'running' && data.state !== 'cancelling') return data
      onUpdate?.(data)
      misses = 0
    } catch {
      if (++misses >= 3) return
    }
    await new Promise(resolve => setTimeout(resolve, 500))
  }
}
