import { message } from 'ant-design-vue'
import { useI18n } from 'vue-i18n'
import { Service } from '@/core/config/useTimeSetApi'
import { queueApi } from '@/core/tasks/useQueueApi'
import { displayUtcOffset } from '@/core/runtime/hostTime'
import { parseConfigTime, serializeConfigTime } from '@/core/runtime/configDateTime'
import { Service as ApiService, type QueueConfig_Info, type QueueUpdateIn } from '@/api'
import type { QueueItemRow } from './useQueueItems'
import type { QueueTimeSet, QueueTimeSetPatch } from './useQueueTimeSets'
import {
  runInQueueOrder,
  type QueueChangeLog,
  type QueueWorkspaceRecord,
} from './useQueueWorkspace'
import { sortWeekdays, normalizeClockInput } from './queueFormat'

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

  // 维护最后一次服务端确认态，避免连续操作的旧快照互相覆盖；派生时间单独回读。
  const confirmedItemOrder = new Map<string, string[]>()
  const confirmedItems = new Map<
    string,
    { script: string; userIds: string[] | null; session: string; days: string[] }
  >()
  const confirmedTimes = new Map<string, Omit<QueueTimeSet, 'id' | 'nextRunAt'>>()
  const timeRevisions = new Map<string, number>()
  const confirmedQueueInfo = new Map<string, { info: Partial<QueueConfig_Info>; name: string }>()
  const confirmedQueueCycle = new Map<
    string,
    Partial<NonNullable<QueueUpdateIn['data']['Cycle']>>
  >()

  const applyIdOrder = <T extends { id: string }>(items: T[], order: readonly string[]): T[] => {
    const rank = new Map<string, number>()
    order.forEach((id, index) => {
      if (!rank.has(id)) rank.set(id, index)
    })
    return items
      .map((item, originalIndex) => ({
        item,
        order: rank.get(item.id) ?? Number.MAX_SAFE_INTEGER,
        originalIndex,
      }))
      .sort((a, b) => a.order - b.order || a.originalIndex - b.originalIndex)
      .map(entry => entry.item)
  }

  const getConfirmedItem = (row: QueueItemRow) => {
    let entry = confirmedItems.get(row.id)
    if (!entry) {
      entry = {
        script: row.script,
        userIds: row.userIds ? [...row.userIds] : null,
        session: row.session,
        days: sortWeekdays(row.schedule?.Days ?? []),
      }
      confirmedItems.set(row.id, entry)
    }
    return entry
  }

  const getConfirmedTime = (ts: QueueTimeSet) => {
    let entry = confirmedTimes.get(ts.id)
    if (!entry) {
      entry = {
        time: ts.time,
        localTime: ts.localTime,
        enabled: ts.enabled,
        days: [...ts.days],
        scheduleType: ts.scheduleType,
        startDate: ts.startDate,
        intervalDays: ts.intervalDays,
      }
      confirmedTimes.set(ts.id, entry)
    }
    return entry
  }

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
    let confirmed = confirmedQueueInfo.get(q.id)
    if (!confirmed) {
      confirmed = { info: { ...q.info }, name: q.name }
      confirmedQueueInfo.set(q.id, confirmed)
    }
    Object.assign(q.info, patch)
    if (typeof patch.Name === 'string' && patch.Name.trim()) q.name = patch.Name.trim()

    return runInQueueOrder(`queue:${q.id}`, async () => {
      try {
        const res = await queueApi.updateQueue({ queueId: q.id, data: { Info: patch } })
        if (res.code !== 200) throw new Error(res.message || t('core.queue.toast.saveFailed'))
        Object.assign(confirmed.info, patch)
        Object.assign(q.info, patch)
        if (typeof patch.Name === 'string' && patch.Name.trim()) {
          const trimmed = patch.Name.trim()
          confirmed.name = trimmed
          q.name = trimmed
        }
        if (fieldLabel && afterText !== undefined) {
          deps.recordChange({
            key: q.id,
            queueName: q.name,
            itemName: q.name,
            field: fieldLabel,
            before: beforeText ?? '',
            after: afterText,
          })
        }
        return true
      } catch (error) {
        const msg = error instanceof Error ? error.message : String(error)
        logger.error(`保存队列设置失败: ${msg}`)
        message.error(msg)
        for (const key of Object.keys(patch) as Array<keyof QueueConfig_Info>) {
          ;(q.info as Record<string, unknown>)[key] = confirmed.info[key]
        }
        if (patch.Name !== undefined) q.name = confirmed.name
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
    let confirmed = confirmedQueueCycle.get(q.id)
    if (!confirmed) {
      confirmed = {
        IntervalMinutes: q.cycle?.IntervalMinutes,
        NextRunAtOverride: q.cycle?.NextRunAtOverride,
      }
      confirmedQueueCycle.set(q.id, confirmed)
    }
    if (patch.IntervalMinutes !== undefined) q.cycle.IntervalMinutes = patch.IntervalMinutes
    if (patch.NextRunAtOverride !== undefined) q.cycle.NextRunAtOverride = patch.NextRunAtOverride
    return runInQueueOrder(`queue:${q.id}:cycle`, async () => {
      try {
        const res = await queueApi.updateQueue({ queueId: q.id, data: { Cycle: patch } })
        if (res.code !== 200) throw new Error(res.message || t('core.queue.toast.saveFailed'))
        if (patch.IntervalMinutes !== undefined) {
          confirmed.IntervalMinutes = patch.IntervalMinutes
          q.cycle.IntervalMinutes = patch.IntervalMinutes
        }
        if (patch.NextRunAtOverride !== undefined) {
          confirmed.NextRunAtOverride = patch.NextRunAtOverride
          q.cycle.NextRunAtOverride = patch.NextRunAtOverride
        }
        if (fieldLabel && afterText !== undefined && !patch.ResetTimer) {
          deps.recordChange({
            key: q.id,
            queueName: q.name,
            itemName: q.name,
            field: fieldLabel,
            before: beforeText ?? '',
            after: afterText,
          })
        }
        void deps.refreshQueueConfig(q.id)
        return { ok: true, taskId: res.triggerTasks?.['Cycle.ResetTimer'] }
      } catch (error) {
        const msg = error instanceof Error ? error.message : String(error)
        message.error(msg)
        if (patch.IntervalMinutes !== undefined) q.cycle.IntervalMinutes = confirmed.IntervalMinutes
        if (patch.NextRunAtOverride !== undefined) {
          q.cycle.NextRunAtOverride = confirmed.NextRunAtOverride
        }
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
      })
      return record
    } catch (error) {
      const msg = error instanceof Error ? error.message : String(error)
      message.error(t('core.queue.toast.addQueueFailed', { error: msg }))
      return null
    }
  }

  async function deleteQueue(queueId: string): Promise<boolean> {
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
      await playCue('delete_queue')
      const idx = deps.queues.value.findIndex(item => item.id === queueId)
      if (idx >= 0) deps.queues.value.splice(idx, 1)
      deps.persistQueueOrder()
      const fallback = deps.queues.value[Math.min(idx, deps.queues.value.length - 1)]
      deps.onQueueDeleted(queueId, fallback)
      message.success(t('core.queue.toast.deleted'))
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
      })
      return row
    } catch (error) {
      const msg = error instanceof Error ? error.message : String(error)
      message.error(t('core.queue.toast.addTaskFailed2', { error: msg }))
      return null
    }
  }

  async function deleteItem(q: QueueWorkspaceRecord, itemId: string): Promise<boolean> {
    if (!q.items.some(item => item.id === itemId)) return false
    try {
      const res = await queueApi.deleteItem({ queueId: q.id, queueItemId: itemId })
      if (res.code !== 200) throw new Error(res.message || t('core.queue.toast.unknownError'))
      // 回包时按 ID 重新定位，避免连续删除乱序回包时用旧下标误删相邻项
      const currentIdx = q.items.findIndex(item => item.id === itemId)
      if (currentIdx < 0) return true
      const [removed] = q.items.splice(currentIdx, 1)
      confirmedItems.delete(itemId)
      const order = confirmedItemOrder.get(q.id)
      if (order)
        confirmedItemOrder.set(
          q.id,
          order.filter(id => id !== itemId)
        )
      deps.onItemRemoved(q, currentIdx)
      deps.recordChange({
        key: removed.id,
        queueName: q.name,
        itemName: deps.getScriptName(removed.script),
        field: t('core.queue.flow.changeRemoveItem'),
        before: t('core.queue.flow.stepLabel', { step: currentIdx + 1 }),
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
    if (applyLocal) {
      q.items.splice(to, 0, ...q.items.splice(from, 1))
    } else {
      // vuedraggable 的 v-model 已先将元素从 from 移到 to；逆移一次得到真正的拖前顺序
      snapshot.splice(from, 0, ...snapshot.splice(to, 1))
    }
    if (!confirmedItemOrder.has(q.id)) {
      confirmedItemOrder.set(
        q.id,
        snapshot.map(item => item.id)
      )
    }
    const movedRow = q.items[to]
    if (!movedRow) return false
    const ids = q.items.map(item => item.id)

    return runInQueueOrder(`queue:${q.id}:order`, async () => {
      try {
        const res = await queueApi.reorderItems({ queueId: q.id, indexList: ids })
        if (res.code !== 200) throw new Error(res.message || t('core.queue.toast.unknownError'))
        confirmedItemOrder.set(q.id, ids)
        q.items = applyIdOrder(q.items, ids)
        deps.recordChange({
          key: movedRow.id,
          queueName: q.name,
          itemName: deps.getScriptName(movedRow.script),
          field: t('core.queue.flow.changeReorderItem'),
          before: t('core.queue.flow.stepLabel', { step: from + 1 }),
          after: t('core.queue.flow.stepLabel', { step: to + 1 }),
        })
        return true
      } catch (error) {
        const confirmedOrder = confirmedItemOrder.get(q.id) ?? snapshot.map(item => item.id)
        q.items = applyIdOrder(q.items, confirmedOrder)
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
    const confirmed = getConfirmedItem(row)
    const nextUserIds = next.userIds ? [...next.userIds] : null
    row.script = next.script
    row.userIds = nextUserIds ? [...nextUserIds] : null
    return runInQueueOrder(`${q.id}:${row.id}`, async () => {
      try {
        const res = await queueApi.updateItem({
          queueId: q.id,
          queueItemId: row.id,
          expectedScriptId: confirmed.script,
          data: { Info: { ScriptId: next.script, UserIds: nextUserIds } },
        })
        if (res.code !== 200) throw new Error(res.message || String(res.code))
        confirmed.script = next.script
        confirmed.userIds = nextUserIds ? [...nextUserIds] : null
        row.script = confirmed.script
        row.userIds = confirmed.userIds ? [...confirmed.userIds] : null
        deps.recordChange({
          key: row.id,
          queueName: q.name,
          itemName: deps.getScriptName(row.script),
          field: fieldLabel,
          before: beforeText,
          after: afterText,
        })
        return true
      } catch (error) {
        row.script = confirmed.script
        row.userIds = confirmed.userIds ? [...confirmed.userIds] : null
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
    const confirmed = getConfirmedItem(row)
    row.session = session
    return runInQueueOrder(`${q.id}:${row.id}`, async () => {
      try {
        const res = await queueApi.updateItem({
          queueId: q.id,
          queueItemId: row.id,
          data: { Info: { ExecutionSession: session } },
        })
        if (res.code !== 200) throw new Error(res.message || t('core.queue.toast.unknownError'))
        confirmed.session = session
        row.session = session
        deps.recordChange({
          key: row.id,
          queueName: q.name,
          itemName: deps.getScriptName(row.script),
          field: t('bootstrap.desktopSession.actualExecutionSession'),
          before: beforeLabel,
          after: afterLabel,
        })
        return true
      } catch (error) {
        row.session = confirmed.session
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
    const confirmed = getConfirmedItem(row)
    const sorted = sortWeekdays(days)
    row.schedule = { ...(row.schedule ?? {}), Days: sorted }
    return runInQueueOrder(`${q.id}:${row.id}`, async () => {
      try {
        const res = await queueApi.updateSchedule(q.id, row.id, { Days: sorted })
        if (res.code !== 200) throw new Error(res.message || t('core.queue.toast.unknownError'))
        confirmed.days = [...sorted]
        row.schedule = { ...(row.schedule ?? {}), Days: [...sorted] }
        deps.recordChange({
          key: row.id,
          queueName: q.name,
          itemName: deps.getScriptName(row.script),
          field: t('core.queue.item.colDays'),
          before: beforeLabel,
          after: afterLabel,
        })
        return true
      } catch (error) {
        row.schedule = { ...(row.schedule ?? {}), Days: [...confirmed.days] }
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
        localTime: res.data?.Info?.local_time ?? undefined,
        enabled: Boolean(res.data?.Info?.Enabled ?? true),
        days: sortWeekdays(res.data?.Info?.Days ?? []),
        scheduleType: res.data?.Info?.schedule_type ?? 'weekly',
        startDate: res.data?.Info?.start_date ?? undefined,
        intervalDays: res.data?.Info?.interval_days ?? 2,
        nextRunAt: res.data?.Info?.next_run_at,
      }
      q.times.push(created)
      deps.recordChange({
        key: q.id,
        queueName: q.name,
        itemName: q.name,
        field: t('core.queue.time.add'),
        before: '',
        after: created.time.slice(0, 5),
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
    patch: QueueTimeSetPatch,
    fieldLabel: string,
    beforeText: string,
    afterText: string
  ): Promise<boolean> {
    const confirmed = getConfirmedTime(ts)
    const apiInfo: Record<string, unknown> = {}
    let nextEnabled: boolean | undefined
    let nextDays: QueueTimeSet['days'] | undefined
    let nextTime: string | undefined
    let nextLocalTime: string | undefined
    if (patch.enabled !== undefined) {
      nextEnabled = patch.enabled
      ts.enabled = nextEnabled
      apiInfo.Enabled = nextEnabled
    }
    if (patch.days !== undefined) {
      nextDays = sortWeekdays(patch.days)
      ts.days = [...nextDays]
      apiInfo.Days = [...nextDays]
    }
    if (patch.timeHHmm !== undefined) {
      if ((patch.scheduleType ?? ts.scheduleType) === 'calendar_interval') {
        const clock = normalizeClockInput(patch.timeHHmm)
        if (!clock) return false
        nextLocalTime = `${clock}:00`
        ts.localTime = nextLocalTime
        apiInfo.local_time = nextLocalTime
      } else {
        const offset = displayUtcOffset()
        const parsed = parseConfigTime(patch.timeHHmm, offset)
        if (!parsed?.isValid()) return false
        nextTime = serializeConfigTime(parsed, ts.time, offset)
        ts.time = nextTime
        apiInfo.Time = nextTime
      }
    }
    const calendarKeys = ['scheduleType', 'startDate', 'intervalDays'] as const
    const apiKeys = {
      scheduleType: 'schedule_type',
      startDate: 'start_date',
      intervalDays: 'interval_days',
    }
    for (const key of calendarKeys) {
      if (patch[key] !== undefined) {
        Object.assign(ts, { [key]: patch[key] })
        apiInfo[apiKeys[key]] = patch[key]
      }
    }
    const revisionKey = `${q.id}:${ts.id}`
    const revision = (timeRevisions.get(revisionKey) ?? 0) + 1
    timeRevisions.set(revisionKey, revision)
    ts.nextRunAt = null
    return runInQueueOrder(`time:${q.id}:${ts.id}`, async () => {
      try {
        const res = await Service.updateTimeSetApiQueueTimeUpdatePost({
          queueId: q.id,
          timeSetId: ts.id,
          data: { Info: apiInfo },
        })
        if (res.code !== 200) throw new Error(res.message || t('core.queue.toast.unknownError'))
        if (nextEnabled !== undefined) {
          confirmed.enabled = nextEnabled
          ts.enabled = nextEnabled
        }
        if (nextDays !== undefined) {
          confirmed.days = [...nextDays]
          ts.days = [...nextDays]
        }
        if (nextTime !== undefined) {
          confirmed.time = nextTime
          ts.time = nextTime
        }
        if (nextLocalTime !== undefined) {
          confirmed.localTime = nextLocalTime
          ts.localTime = nextLocalTime
        }
        for (const key of calendarKeys) {
          if (patch[key] !== undefined) {
            Object.assign(confirmed, { [key]: patch[key] })
            Object.assign(ts, { [key]: patch[key] })
          }
        }
        // 写入已成功；回读失败只隐藏过期预告，不能让重试重复提交这次修改。
        try {
          const refreshed = await ApiService.getTimeSetApiQueueTimeGetPost({
            queueId: q.id,
            timeSetId: ts.id,
          })
          if (timeRevisions.get(revisionKey) === revision && refreshed.code === 200) {
            ts.nextRunAt = refreshed.data?.[ts.id]?.Info?.next_run_at ?? null
          }
        } catch {
          logger.warn('定时已保存，但下次执行时间暂不可用')
        }
        deps.recordChange({
          key: q.id,
          queueName: q.name,
          itemName: q.name,
          field: fieldLabel,
          before: beforeText,
          after: afterText,
        })
        return true
      } catch (error) {
        if (nextEnabled !== undefined) ts.enabled = confirmed.enabled
        if (nextDays !== undefined) ts.days = [...confirmed.days]
        if (nextTime !== undefined) ts.time = confirmed.time
        if (nextLocalTime !== undefined) ts.localTime = confirmed.localTime
        for (const key of calendarKeys) {
          if (patch[key] !== undefined) Object.assign(ts, { [key]: confirmed[key] })
        }
        const msg = error instanceof Error ? error.message : String(error)
        message.error(t('core.queue.toast.timeUpdateFailed', { error: msg }))
        return false
      }
    })
  }

  async function deleteTimeSet(q: QueueWorkspaceRecord, timeSetId: string): Promise<boolean> {
    if (!q.times.some(item => item.id === timeSetId)) return false
    try {
      const res = await Service.deleteTimeSetApiQueueTimeDeletePost({ queueId: q.id, timeSetId })
      if (res.code !== 200) throw new Error(res.message || t('core.queue.toast.unknownError'))
      // 回包时按 ID 重新定位，避免连续删除乱序回包时用旧下标误删相邻项
      const currentIdx = q.times.findIndex(item => item.id === timeSetId)
      if (currentIdx < 0) return true
      const [removed] = q.times.splice(currentIdx, 1)
      confirmedTimes.delete(timeSetId)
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
