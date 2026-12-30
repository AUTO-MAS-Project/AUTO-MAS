import { message } from 'ant-design-vue'
import { useI18n } from 'vue-i18n'
import { Service } from '@/core/config/useTimeSetApi'
import { queueApi } from '@/core/tasks/useQueueApi'
import { displayUtcOffset } from '@/core/runtime/hostTime'
import { parseConfigTime, serializeConfigTime } from '@/core/runtime/configDateTime'
import type { QueueConfig_Info, QueueUpdateIn } from '@/api'
import type { QueueItemRow } from './useQueueItems'
import type { QueueTimeSet } from './useQueueTimeSets'
import {
  runInQueueOrder,
  type QueueChangeLog,
  type QueueWorkspaceRecord,
} from './useQueueWorkspace'
import { sortWeekdays } from './queueFormat'

export interface WorkspaceMutationDeps {
  queues: { value: QueueWorkspaceRecord[] }
  getScriptName: (id: string | null | undefined) => string
  loadQueueLists: (queueId: string) => Promise<void>
  refreshQueueConfig: (queueId: string) => Promise<void>
  recordChange: (entry: QueueChangeLog) => void
  persistQueueOrder: () => void
  onQueueCreated: (q: QueueWorkspaceRecord) => void
  onQueueDeleted: (queueId: string, fallback: QueueWorkspaceRecord | undefined) => void
  onItemAdded: (q: QueueWorkspaceRecord, row: QueueItemRow) => void
  onItemRemoved: (q: QueueWorkspaceRecord, index: number) => void
}

export function useQueueWorkspaceMutations(deps: WorkspaceMutationDeps) {
  const { t } = useI18n()
  const logger = window.electronAPI.getLogger('调度队列')

  const playCue = async (sound: 'add_queue' | 'delete_queue') => {
    try {
      const { useAudioPlayer } = await import('@/core/services/useAudioPlayer')
      await useAudioPlayer().playSound(sound)
    } catch {
      // 音效播放失败不影响业务结果
    }
  }

  async function updateQueueInfo(
    q: QueueWorkspaceRecord,
    patch: Partial<QueueConfig_Info>,
    fieldLabel?: string,
    beforeText?: string,
    afterText?: string
  ): Promise<boolean> {
    const previous = { ...q.info }
    const previousName = q.name
    Object.assign(q.info, patch)
    if (typeof patch.Name === 'string' && patch.Name.trim()) q.name = patch.Name.trim()

    return runInQueueOrder(`queue:${q.id}`, async () => {
      try {
        const res = await queueApi.updateQueue({ queueId: q.id, data: { Info: patch } })
        if (res.code !== 200) throw new Error(res.message || t('core.queue.toast.saveFailed'))
        if (fieldLabel && afterText !== undefined) {
          deps.recordChange({
            key: q.id,
            queueName: q.name,
            itemName: q.name,
            field: fieldLabel,
            before: beforeText ?? '',
            after: afterText,
            undo: async () => {
              const undoPatch: Partial<QueueConfig_Info> = {}
              for (const k of Object.keys(patch) as Array<keyof QueueConfig_Info>) {
                ;(undoPatch as Record<string, unknown>)[k] = previous[k]
              }
              await updateQueueInfo(q, undoPatch)
              q.name = previousName
            },
          })
        }
        return true
      } catch (error) {
        const msg = error instanceof Error ? error.message : String(error)
        logger.error(`保存队列设置失败: ${msg}`)
        message.error(msg)
        q.info = previous
        q.name = previousName
        await deps.refreshQueueConfig(q.id)
        return false
      }
    })
  }

  async function updateQueueCycle(
    q: QueueWorkspaceRecord,
    patch: NonNullable<QueueUpdateIn['data']['Cycle']>,
    fieldLabel?: string,
    beforeText?: string,
    afterText?: string
  ): Promise<{ ok: boolean; taskId?: string }> {
    const previous = { ...q.cycle }
    if (patch.IntervalMinutes !== undefined) q.cycle.IntervalMinutes = patch.IntervalMinutes
    if (patch.NextRunAtOverride !== undefined) q.cycle.NextRunAtOverride = patch.NextRunAtOverride
    return runInQueueOrder(`queue:${q.id}:cycle`, async () => {
      try {
        const res = await queueApi.updateQueue({ queueId: q.id, data: { Cycle: patch } })
        if (res.code !== 200) throw new Error(res.message || t('core.queue.toast.saveFailed'))
        if (fieldLabel && afterText !== undefined && !patch.ResetTimer) {
          deps.recordChange({
            key: q.id,
            queueName: q.name,
            itemName: q.name,
            field: fieldLabel,
            before: beforeText ?? '',
            after: afterText,
            undo: async () => {
              const undoPatch: NonNullable<QueueUpdateIn['data']['Cycle']> = {}
              if (patch.IntervalMinutes !== undefined)
                undoPatch.IntervalMinutes = previous.IntervalMinutes
              if (patch.NextRunAtOverride !== undefined)
                undoPatch.NextRunAtOverride = previous.NextRunAtOverride ?? null
              await updateQueueCycle(q, undoPatch)
            },
          })
        }
        void deps.refreshQueueConfig(q.id)
        return { ok: true, taskId: res.triggerTasks?.['Cycle.ResetTimer'] }
      } catch (error) {
        const msg = error instanceof Error ? error.message : String(error)
        message.error(msg)
        q.cycle = previous
        await deps.refreshQueueConfig(q.id)
        return { ok: false }
      }
    })
  }

  async function createQueue(): Promise<QueueWorkspaceRecord | null> {
    try {
      const res = await queueApi.createQueue()
      if (res.code !== 200 || !res.queueId) {
        message.error(
          t('core.queue.toast.createFailed', {
            error: res.message || t('core.queue.toast.unknownError'),
          })
        )
        return null
      }
      await playCue('add_queue')
      const defaultName = res.data?.Info?.Name || t('core.queue.defaultName')
      const record: QueueWorkspaceRecord = {
        id: res.queueId,
        name: defaultName,
        info: { ...(res.data?.Info ?? {}) },
        cycle: { ...(res.data?.Cycle ?? {}) },
        hints: [],
        items: [],
        times: [],
        listsLoaded: true,
      }
      deps.queues.value.unshift(record)
      deps.persistQueueOrder()
      deps.onQueueCreated(record)
      message.info(t('core.queue.toast.created'), 3)
      deps.recordChange({
        key: record.id,
        queueName: record.name,
        itemName: record.name,
        field: t('core.queue.flow.changeCreateQueue'),
        before: '',
        after: t('core.queue.flow.changeAdded'),
        undo: () => deleteQueue(record.id, true),
      })
      return record
    } catch (error) {
      const msg = error instanceof Error ? error.message : String(error)
      message.error(t('core.queue.toast.addQueueFailed', { error: msg }))
      return null
    }
  }

  async function deleteQueue(queueId: string, silent = false): Promise<boolean> {
    try {
      const res = await queueApi.deleteQueue({ queueId })
      if (res.code !== 200) {
        message.error(
          t('core.queue.toast.deleteFailed', {
            error: res.message || t('core.queue.toast.unknownError'),
          })
        )
        return false
      }
      if (!silent) await playCue('delete_queue')
      const idx = deps.queues.value.findIndex(item => item.id === queueId)
      if (idx >= 0) deps.queues.value.splice(idx, 1)
      deps.persistQueueOrder()
      const fallback = deps.queues.value[Math.min(idx, deps.queues.value.length - 1)]
      deps.onQueueDeleted(queueId, fallback)
      if (!silent) message.success(t('core.queue.toast.deleted'))
      return true
    } catch (error) {
      const msg = error instanceof Error ? error.message : String(error)
      message.error(t('core.queue.toast.deleteFailed', { error: msg }))
      return false
    }
  }

  async function addItem(q: QueueWorkspaceRecord, scriptId: string): Promise<QueueItemRow | null> {
    try {
      const createRes = await queueApi.addItem({ queueId: q.id })
      if (createRes.code !== 200 || !createRes.queueItemId) {
        throw new Error(createRes.message || t('core.queue.toast.unknownError'))
      }
      const itemId = createRes.queueItemId
      const updateRes = await queueApi.updateItem({
        queueId: q.id,
        queueItemId: itemId,
        expectedScriptId: createRes.data?.Info?.ScriptId || '-',
        data: { Info: { ScriptId: scriptId, UserIds: null } },
      })
      if (updateRes.code !== 200) {
        await deps.loadQueueLists(q.id)
        throw new Error(updateRes.message || t('core.queue.toast.unknownError'))
      }
      const row: QueueItemRow = {
        id: itemId,
        script: scriptId,
        userIds: null,
        session: createRes.data?.Info?.ExecutionSession ?? 'inherit',
        schedule: {
          ...(createRes.data?.Schedule ?? {}),
          Days: sortWeekdays(createRes.data?.Schedule?.Days ?? []),
        },
      }
      q.items.push(row)
      deps.onItemAdded(q, row)
      deps.recordChange({
        key: row.id,
        queueName: q.name,
        itemName: deps.getScriptName(scriptId),
        field: t('core.queue.flow.changeAddItem'),
        before: '',
        after: t('core.queue.flow.stepLabel', { step: q.items.length }),
        undo: () => deleteItem(q, row.id),
      })
      return row
    } catch (error) {
      const msg = error instanceof Error ? error.message : String(error)
      message.error(t('core.queue.toast.addTaskFailed2', { error: msg }))
      return null
    }
  }

  async function deleteItem(q: QueueWorkspaceRecord, itemId: string): Promise<boolean> {
    const idx = q.items.findIndex(item => item.id === itemId)
    if (idx < 0) return false
    try {
      const res = await queueApi.deleteItem({ queueId: q.id, queueItemId: itemId })
      if (res.code !== 200) throw new Error(res.message || t('core.queue.toast.unknownError'))
      const [removed] = q.items.splice(idx, 1)
      deps.onItemRemoved(q, idx)
      deps.recordChange({
        key: removed.id,
        queueName: q.name,
        itemName: deps.getScriptName(removed.script),
        field: t('core.queue.flow.changeRemoveItem'),
        before: t('core.queue.flow.stepLabel', { step: idx + 1 }),
        after: t('core.queue.flow.changeRemoved'),
      })
      return true
    } catch (error) {
      const msg = error instanceof Error ? error.message : String(error)
      message.error(t('core.queue.toast.deleteItemFailed', { error: msg }))
      return false
    }
  }

  async function reorderItems(
    q: QueueWorkspaceRecord,
    from: number,
    to: number,
    applyLocal = false
  ): Promise<boolean> {
    if (to === from || to < 0 || to >= q.items.length) return false
    const snapshot = [...q.items]
    if (applyLocal) q.items.splice(to, 0, ...q.items.splice(from, 1))
    const movedRow = q.items[to]
    if (!movedRow) return false
    const ids = q.items.map(item => item.id)

    return runInQueueOrder(`queue:${q.id}:order`, async () => {
      try {
        const res = await queueApi.reorderItems({ queueId: q.id, indexList: ids })
        if (res.code !== 200) throw new Error(res.message || t('core.queue.toast.unknownError'))
        deps.recordChange({
          key: movedRow.id,
          queueName: q.name,
          itemName: deps.getScriptName(movedRow.script),
          field: t('core.queue.flow.changeReorderItem'),
          before: t('core.queue.flow.stepLabel', { step: from + 1 }),
          after: t('core.queue.flow.stepLabel', { step: to + 1 }),
          undo: async () => {
            const cur = q.items.findIndex(item => item.id === movedRow.id)
            if (cur < 0) return
            await reorderItems(q, cur, Math.max(0, Math.min(from, q.items.length - 1)), true)
          },
        })
        return true
      } catch (error) {
        q.items = snapshot
        const msg = error instanceof Error ? error.message : String(error)
        message.error(t('core.queue.toast.reorderFailed', { error: msg }))
        return false
      }
    })
  }

  function reorderQueues(from: number, to: number, applyLocal = false): void {
    if (to === from || to < 0 || to >= deps.queues.value.length) return
    if (applyLocal) deps.queues.value.splice(to, 0, ...deps.queues.value.splice(from, 1))
    const movedQueue = deps.queues.value[to]
    if (!movedQueue) return
    deps.persistQueueOrder()
    deps.recordChange({
      key: movedQueue.id,
      queueName: movedQueue.name,
      itemName: movedQueue.name,
      field: t('core.queue.flow.changeReorderQueue'),
      before: t('core.queue.flow.positionLabel', { pos: from + 1 }),
      after: t('core.queue.flow.positionLabel', { pos: to + 1 }),
      undo: () => {
        const cur = deps.queues.value.findIndex(item => item.id === movedQueue.id)
        if (cur < 0) return
        reorderQueues(cur, Math.max(0, Math.min(from, deps.queues.value.length - 1)), true)
      },
    })
  }

  async function updateItemScope(
    q: QueueWorkspaceRecord,
    row: QueueItemRow,
    next: { script: string; userIds: string[] | null },
    fieldLabel: string,
    beforeText: string,
    afterText: string
  ): Promise<boolean> {
    const prev = { script: row.script, userIds: row.userIds ? [...row.userIds] : null }
    row.script = next.script
    row.userIds = next.userIds ? [...next.userIds] : null
    return runInQueueOrder(`${q.id}:${row.id}`, async () => {
      try {
        const res = await queueApi.updateItem({
          queueId: q.id,
          queueItemId: row.id,
          expectedScriptId: prev.script,
          data: { Info: { ScriptId: next.script, UserIds: next.userIds } },
        })
        if (res.code !== 200) throw new Error(res.message || String(res.code))
        deps.recordChange({
          key: row.id,
          queueName: q.name,
          itemName: deps.getScriptName(row.script),
          field: fieldLabel,
          before: beforeText,
          after: afterText,
          undo: () => updateItemScope(q, row, prev, fieldLabel, afterText, beforeText),
        })
        return true
      } catch (error) {
        row.script = prev.script
        row.userIds = prev.userIds
        const msg = error instanceof Error ? error.message : String(error)
        message.error(t('core.queue.toast.updateScriptFailed', { error: msg }))
        return false
      }
    })
  }

  async function updateItemSession(
    q: QueueWorkspaceRecord,
    row: QueueItemRow,
    session: string,
    beforeLabel: string,
    afterLabel: string
  ): Promise<boolean> {
    const prev = row.session
    row.session = session
    return runInQueueOrder(`${q.id}:${row.id}`, async () => {
      try {
        const res = await queueApi.updateItem({
          queueId: q.id,
          queueItemId: row.id,
          data: { Info: { ExecutionSession: session } },
        })
        if (res.code !== 200) throw new Error(res.message || t('core.queue.toast.unknownError'))
        deps.recordChange({
          key: row.id,
          queueName: q.name,
          itemName: deps.getScriptName(row.script),
          field: t('bootstrap.desktopSession.actualExecutionSession'),
          before: beforeLabel,
          after: afterLabel,
          undo: () => updateItemSession(q, row, prev, afterLabel, beforeLabel),
        })
        return true
      } catch (error) {
        row.session = prev
        const msg = error instanceof Error ? error.message : String(error)
        message.error(t('core.queue.toast.updateScriptFailed', { error: msg }))
        return false
      }
    })
  }

  async function updateItemDays(
    q: QueueWorkspaceRecord,
    row: QueueItemRow,
    days: string[],
    beforeLabel: string,
    afterLabel: string
  ): Promise<boolean> {
    const sorted = sortWeekdays(days)
    const prev = sortWeekdays(row.schedule?.Days ?? [])
    row.schedule = { ...(row.schedule ?? {}), Days: sorted }
    return runInQueueOrder(`${q.id}:${row.id}`, async () => {
      try {
        const res = await queueApi.updateSchedule(q.id, row.id, { Days: sorted })
        if (res.code !== 200) throw new Error(res.message || t('core.queue.toast.unknownError'))
        deps.recordChange({
          key: row.id,
          queueName: q.name,
          itemName: deps.getScriptName(row.script),
          field: t('core.queue.item.colDays'),
          before: beforeLabel,
          after: afterLabel,
          undo: () => updateItemDays(q, row, prev, afterLabel, beforeLabel),
        })
        return true
      } catch (error) {
        row.schedule = { ...(row.schedule ?? {}), Days: prev }
        const msg = error instanceof Error ? error.message : String(error)
        message.error(t('core.queue.toast.scheduleUpdateFailed', { error: msg }))
        return false
      }
    })
  }

  async function addTimeSet(q: QueueWorkspaceRecord): Promise<QueueTimeSet | null> {
    try {
      const res = await Service.addTimeSetApiQueueTimeAddPost({ queueId: q.id })
      if (res.code !== 200 || !res.timeSetId) {
        throw new Error(res.message || t('core.queue.toast.unknownError'))
      }
      const created: QueueTimeSet = {
        id: res.timeSetId,
        time: res.data?.Info?.Time || '09:00',
        enabled: Boolean(res.data?.Info?.Enabled ?? true),
        days: sortWeekdays(res.data?.Info?.Days ?? []),
      }
      q.times.push(created)
      deps.recordChange({
        key: q.id,
        queueName: q.name,
        itemName: q.name,
        field: t('core.queue.time.add'),
        before: '',
        after: created.time.slice(0, 5),
        undo: () => deleteTimeSet(q, created.id),
      })
      return created
    } catch (error) {
      const msg = error instanceof Error ? error.message : String(error)
      message.error(t('core.queue.toast.addTimeFailed', { error: msg }))
      return null
    }
  }

  async function updateTimeSet(
    q: QueueWorkspaceRecord,
    ts: QueueTimeSet,
    patch: { enabled?: boolean; days?: string[]; timeHHmm?: string },
    fieldLabel: string,
    beforeText: string,
    afterText: string
  ): Promise<boolean> {
    const prev = { time: ts.time, enabled: ts.enabled, days: [...ts.days] }
    const apiInfo: Record<string, unknown> = {}
    if (patch.enabled !== undefined) {
      ts.enabled = patch.enabled
      apiInfo.Enabled = patch.enabled
    }
    if (patch.days !== undefined) {
      const sorted = sortWeekdays(patch.days)
      ts.days = sorted
      apiInfo.Days = sorted
    }
    if (patch.timeHHmm !== undefined) {
      const offset = displayUtcOffset()
      const parsed = parseConfigTime(patch.timeHHmm, offset)
      if (!parsed?.isValid()) return false
      const serialized = serializeConfigTime(parsed, ts.time, offset)
      ts.time = serialized
      apiInfo.Time = serialized
    }
    return runInQueueOrder(`time:${q.id}:${ts.id}`, async () => {
      try {
        const res = await Service.updateTimeSetApiQueueTimeUpdatePost({
          queueId: q.id,
          timeSetId: ts.id,
          data: { Info: apiInfo },
        })
        if (res.code !== 200) throw new Error(res.message || t('core.queue.toast.unknownError'))
        deps.recordChange({
          key: q.id,
          queueName: q.name,
          itemName: q.name,
          field: fieldLabel,
          before: beforeText,
          after: afterText,
          undo: async () => {
            ts.time = prev.time
            ts.enabled = prev.enabled
            ts.days = prev.days
            await Service.updateTimeSetApiQueueTimeUpdatePost({
              queueId: q.id,
              timeSetId: ts.id,
              data: { Info: { Time: prev.time, Enabled: prev.enabled, Days: prev.days } },
            })
          },
        })
        return true
      } catch (error) {
        ts.time = prev.time
        ts.enabled = prev.enabled
        ts.days = prev.days
        const msg = error instanceof Error ? error.message : String(error)
        message.error(t('core.queue.toast.timeUpdateFailed', { error: msg }))
        return false
      }
    })
  }

  async function deleteTimeSet(q: QueueWorkspaceRecord, timeSetId: string): Promise<boolean> {
    const idx = q.times.findIndex(item => item.id === timeSetId)
    if (idx < 0) return false
    try {
      const res = await Service.deleteTimeSetApiQueueTimeDeletePost({ queueId: q.id, timeSetId })
      if (res.code !== 200) throw new Error(res.message || t('core.queue.toast.unknownError'))
      const [removed] = q.times.splice(idx, 1)
      deps.recordChange({
        key: q.id,
        queueName: q.name,
        itemName: q.name,
        field: t('core.queue.flow.changeRemoveTime'),
        before: removed.time.slice(0, 5),
        after: t('core.queue.flow.changeRemoved'),
      })
      return true
    } catch (error) {
      const msg = error instanceof Error ? error.message : String(error)
      message.error(t('core.queue.toast.deleteTimeFailed', { error: msg }))
      return false
    }
  }

  return {
    updateQueueInfo,
    updateQueueCycle,
    createQueue,
    deleteQueue,
    addItem,
    deleteItem,
    reorderItems,
    reorderQueues,
    updateItemScope,
    updateItemSession,
    updateItemDays,
    addTimeSet,
    updateTimeSet,
    deleteTimeSet,
  }
}
