import type { BackendService } from './backendService'

export async function drainStatus(
  backend: Pick<BackendService, 'requestHandoffControl'>,
  action: 'change-drain' | 'change-drain/begin',
  body?: object,
  signal?: AbortSignal
) {
  const response = await backend.requestHandoffControl(action, body, signal)
  const value = await response.json()
  if (!response.ok) throw new Error(value?.detail?.message || '无法确认后端的任务受理状态')
  if (
    typeof value?.instanceId !== 'string' ||
    !value.instanceId ||
    typeof value.active !== 'boolean' ||
    typeof value.isDrained !== 'boolean' ||
    (value.active ? typeof value.leaseId !== 'string' || !value.leaseId : value.leaseId !== null) ||
    value.exitReason !== null ||
    (value.stopError !== null && typeof value.stopError !== 'string') ||
    (value.timedResumeFrom !== null &&
      (typeof value.timedResumeFrom !== 'string' ||
        !Number.isFinite(Date.parse(value.timedResumeFrom))))
  )
    throw new Error('后端状态已变化，请重新预览')
  return value
}

export async function resume(
  backend: Pick<BackendService, 'requestHandoffControl'>,
  ownerId: string,
  instanceId: string,
  leaseId?: string
) {
  const response = await backend.requestHandoffControl('change-drain/abort', {
    ownerId,
    instanceId,
    leaseId,
  })
  const receipt = await response.json()
  if (!response.ok || receipt?.instanceId !== instanceId || receipt.releasedOwnerId !== ownerId)
    throw new Error('未确认本次封口已解除')
}
