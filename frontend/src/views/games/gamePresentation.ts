import {
  declarativeGroups,
  declarativeValues,
  resolveActionOwner,
  visibleGroups,
} from '@/components/declarative/declarativeLayout'
import type { ComponentHint, DeviceStatus } from '@/api'
import {
  gameActionHint,
  gameDevices,
  gameInfoText,
  type GameDevice,
  type GameDeviceRow,
  type GameRow,
  type GameOperation,
} from '@/types/games'

import { activeActions } from '@/services/backgroundTasks'
import { isRefreshingGame } from '@/services/gameOperations'

const reserved = new Set(['ui', 'action', 'creation', 'devices'])

/** 已有入口和行内动作由各自控件承载，只把剩余触发器放到操作分组。 */
export function gameGroups(game: GameRow) {
  const all = declarativeGroups(game.document.ui)
  const visible = visibleGroups(all, declarativeValues(all, game.document))
  const fields = visible.filter(
    ({ name, hints }) =>
      !reserved.has(name) &&
      hints.some(hint => hint.field && !hint.state && hint.component !== 'button')
  )
  const actions = (visible.find(group => group.name === 'action')?.hints ?? []).filter(
    hint => hint.field && hint.state && !['refresh', 'create_instance'].includes(hint.field)
  )
  const configGroups = fields.map(({ name }) => ({ name, actions: [] as ComponentHint[] }))
  configGroups.sort((a, b) => Number(b.name === 'info') - Number(a.name === 'info'))
  const buttons = actions.filter(hint => {
    const owner = resolveActionOwner(visible, 'action', hint.field!)
    const group = configGroups.find(item => item.name === owner?.group)
    if (group) group.actions.push(hint)
    return !group
  })
  return { actions, buttons, configGroups }
}

export type StatusTone = 'success' | 'processing' | 'warning' | 'error' | 'neutral'

export interface TargetPriorityBadge {
  kind: 'operating' | 'error' | 'recovery' | 'inUse'
  labelKey: string
  tone: StatusTone
  spinning?: boolean
}

function asRecord(value: unknown): Record<string, unknown> | undefined {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : undefined
}

/** 插件扩展信息沿用配置字段及 UI 提示，不另建实例详情接口。 */
export function deviceReadOnlyFields(device: GameDeviceRow) {
  const document = asRecord(device.document)
  const standardInfo = new Set(['name', 'status', 'index', 'adb_address', 'slot'])
  return Object.entries(device.document.ui?.hints ?? {}).flatMap(([group, hints]) => {
    const values = asRecord(document?.[group])
    return hints.flatMap(hint => {
      const field = hint.field
      if (
        !field ||
        hint.editable !== false ||
        hint.secret ||
        hint.masked ||
        hint.component === 'button' ||
        (group === 'info' && standardInfo.has(field)) ||
        !values ||
        !(field in values)
      )
        return []
      return [
        { key: `${group}.${field}`, field, description: hint.description, value: values[field] },
      ]
    })
  })
}

export function countOnlineDevices(row: GameRow): number {
  return gameDevices(row).filter(device => device.document.info?.status === 0).length
}

export function countActiveDevices(row: GameRow): number {
  return gameDevices(row).length
}

/** 按游戏目标归属聚合正在执行的触发器操作（含目标本身与其下属设备）。 */
export function buildTargetOperationsMap(rows: readonly GameRow[]) {
  const result = new Map<string, GameOperation[]>()
  for (const row of rows) {
    const operations = [row, ...gameDevices(row)].flatMap(({ uid, document }) =>
      activeActions(document.ui?.hints)
        .filter(
          item => !(item.group === 'action' && item.field === 'refresh' && isRefreshingGame(uid))
        )
        .map(item => ({ ...item, configUid: uid, gameId: row.uid }))
    )
    if (operations.length) result.set(row.uid, operations)
  }
  return result
}

/** 插件提供配置守卫时后端才下发 capture 提示。 */
export function supportsConfigGuard(row: GameRow): boolean {
  return !!gameActionHint(row, row.uid, 'capture')
}

export function isTargetInUse(row: GameRow): boolean {
  return Boolean(row.document.ui?.in_use)
}

/** 左栏每项最多显示一个最高优先状态：操作中 > 异常 > 待恢复 > 使用中，空闲时由插件标签补位。 */
export function getTargetPriorityBadge(
  row: GameRow,
  ops: readonly GameOperation[] | undefined
): TargetPriorityBadge | null {
  if (ops?.length) {
    return {
      kind: 'operating',
      labelKey: 'core.games.operating',
      tone: 'processing',
      spinning: true,
    }
  }
  const hasError = gameDevices(row).some(device => {
    const status = device.document.info?.status
    return status === 4 || status === 7
  })
  if (hasError) {
    return { kind: 'error', labelKey: 'core.games.states.4', tone: 'error' }
  }
  if (gameDevices(row).some(device => device.document.ui?.recovery_pending)) {
    return { kind: 'recovery', labelKey: 'core.games.recoveryShort', tone: 'warning' }
  }
  if (isTargetInUse(row)) {
    return { kind: 'inUse', labelKey: 'core.games.inUse', tone: 'processing' }
  }
  return null
}

export function deviceStatusTone(device: GameDevice): StatusTone {
  const status: DeviceStatus = device.info?.status ?? 10
  if (status === 0) return 'success'
  if (status === 4 || status === 7) return 'error'
  if (status === 2 || status === 3 || status === 6) return 'processing'
  if (status === 5) return 'warning'
  return 'neutral'
}

export const RAIL_SEARCH_THRESHOLD = 5

export function shouldShowTargetSearch(rowCount: number): boolean {
  return rowCount > RAIL_SEARCH_THRESHOLD
}

/** 搜索框隐藏时忽略旧关键词，避免目标数降回阈值内后列表被旧筛选藏空。 */
export function filterGameTargetRows(
  rows: readonly GameRow[],
  keyword: string,
  searchVisible = shouldShowTargetSearch(rows.length)
): readonly GameRow[] {
  if (!searchVisible) return rows
  const query = keyword.trim().toLowerCase()
  if (!query) return rows
  return rows.filter(row => {
    const name = (row.document.info?.name ?? '').toLowerCase()
    const path = gameInfoText(row.document.info, 'path').toLowerCase()
    const adapter = row.type.name.toLowerCase()
    return name.includes(query) || path.includes(query) || adapter.includes(query)
  })
}

/** 按打开确认框时固定的目标 UID 回查最新列表，目标消失或不可执行时返回 undefined。 */
export function resolveEditableGameTarget(
  rows: readonly GameRow[],
  targetUid: string,
  actionField: string
): GameRow | undefined {
  const row = rows.find(item => item.uid === targetUid)
  if (!row || gameActionHint(row, row.uid, actionField)?.editable !== true) return undefined
  return row
}

/** 按打开确认框时固定的目标与设备 UID 回查最新列表，设备消失或不可执行时返回 undefined。 */
export function resolveEditableDeviceTarget(
  rows: readonly GameRow[],
  gameUid: string,
  deviceUid: string,
  actionField: string
): GameRow | undefined {
  const row = rows.find(item => item.uid === gameUid)
  if (!row) return undefined
  if (!gameDevices(row).some(device => device.uid === deviceUid)) return undefined
  if (gameActionHint(row, deviceUid, actionField)?.editable !== true) return undefined
  return row
}

export function formatTargetConfigSummary(
  row: GameRow,
  t: (key: string) => string,
  configText: (key: string, params: Record<string, unknown>) => string | undefined
): string {
  const info = row.document.info
  const parts: string[] = []
  if (info && 'max_wait_time' in info && typeof info.max_wait_time === 'number') {
    parts.push(`${info.max_wait_time}s`)
  }
  if (info && 'concurrent_execution' in info) {
    parts.push(
      t(info.concurrent_execution ? 'core.games.summary.parallel' : 'core.games.summary.serial')
    )
  }
  if (row.type.kind === 'emulator') {
    if (info && 'stable_mode' in info && info.stable_mode) {
      parts.push(t('core.games.summary.stableMode'))
    }
    if (supportsConfigGuard(row) && info && 'config_guard' in info && info.config_guard) {
      parts.push(t('core.games.summary.configGuard'))
    }
    if (info && 'force_kill_before_launch' in info && info.force_kill_before_launch) {
      parts.push(t('core.games.summary.forceBefore'))
    }
    if (info && 'force_kill_on_close' in info && info.force_kill_on_close) {
      parts.push(t('core.games.summary.forceClose'))
    }
  }
  // 插件只提供摘要词条和插值，前端不推断插件私有配置的含义。
  const summary = asRecord(asRecord(row.document.ui)?.summary)
  for (const [key, params] of Object.entries(summary ?? {})) {
    const text = configText(`summary.${key}`, asRecord(params) ?? {})
    if (text) parts.push(text)
  }
  return parts.join(' · ')
}
