import type { ComponentHint, GameBindingOption, GameGetOut, GameTypeItem } from '@/api'

export type GameDocument = NonNullable<GameGetOut['data']>[string] & {
  creation?: Record<string, unknown>
}
export type GameDevice = NonNullable<NonNullable<GameDocument['devices']>['data']>[string]
export interface GameOperation {
  gameId: string
  configUid: string
  group: string
  field: string
  cancelling: boolean
  cancellable: boolean
}
export interface GameRow {
  uid: string
  document: GameDocument
  type: GameTypeItem
}
export interface GameDeviceRow {
  uid: string
  document: GameDevice
}
export type GameBindingValue = {
  game_id: string
  device_id: string
  unavailable_reason?: string | null
}

/** 游戏及设备的扩展字段由运行时插件提供，只读取编辑器能处理的值。 */
export function gameInfoText(info: Record<string, unknown> | null | undefined, key: string) {
  const value = info?.[key]
  return typeof value === 'string' ? value : ''
}

/** 按宿主快照中的顺序读取可用设备。 */
export function gameDevices(game: GameRow): GameDeviceRow[] {
  const devices = game.document.devices
  return (devices?.order ?? []).flatMap(item => {
    const document = devices?.data?.[item.uid]
    return document ? [{ uid: item.uid, document }] : []
  })
}

/**
 * 设备下拉的选项：可用设备，外加当前绑定但已不在其中的那台（已删除，禁用），免得下拉框里
 * 露出设备 uid。宿主不返回墓碑配置，已删除设备使用缺失占位。
 */
export function visibleDevices(
  game: GameRow | undefined,
  currentId: string
): Array<{ uid: string; document: GameDevice | null; deleted: boolean }> {
  const available = game ? gameDevices(game) : []
  const rows = available.map(device => ({ ...device, deleted: false }))
  if (!game || currentId === '-' || available.some(device => device.uid === currentId)) return rows
  return [
    ...rows,
    { uid: currentId, document: game.document.devices?.data?.[currentId] ?? null, deleted: true },
  ]
}

export interface BindingTargetOption {
  value: string
  label: string
  disabled: boolean
  /** 禁用原因或只提示不拒绝的问题，放在选项名后 */
  note: string
  /** 当前已选、但与控制方式类型不符或已不在列表里的项 */
  stale: boolean
}

/**
 * 目标下拉的选项：后端给出的目标按控制方式要求的类型（emulator / client）过滤，kind 为空时
 * 不过滤；当前已选但被过滤掉、或已不在列表里的项追加在末尾并禁用，免得下拉框里露出 uid。
 * 后端列表还没到时用游戏管理的条目兜底；两边都找不到时用 missingLabel。
 */
export function bindingTargetOptions(
  options: GameBindingOption[] | undefined,
  rows: GameRow[],
  kind: string | undefined,
  currentId: string,
  missingLabel: string
): BindingTargetOption[] {
  const kindOf = (uid: string) => rows.find(row => row.uid === uid)?.type.kind
  const source: GameBindingOption[] =
    options ?? rows.map(row => ({ value: row.uid, label: row.document.info?.name ?? '' }))
  const result = source
    .filter(option => !kind || !kindOf(option.value) || kindOf(option.value) === kind)
    .map(option => ({
      value: option.value,
      label: option.label,
      disabled: !!option.disabledReason,
      note: option.disabledReason ?? option.warning ?? '',
      stale: false,
    }))
  if (currentId === '-' || result.some(option => option.value === currentId)) return result
  const known = source.find(option => option.value === currentId)
  const row = rows.find(item => item.uid === currentId)
  return [
    ...result,
    {
      value: currentId,
      label: known?.label ?? row?.document.info?.name ?? missingLabel,
      disabled: true,
      note: '',
      stale: true,
    },
  ]
}

export function gameActionHint(
  row: GameRow,
  uid: string,
  field: string
): ComponentHint | undefined {
  const node = uid === row.uid ? row.document : row.document.devices?.data?.[uid]
  const hints = node?.ui?.hints
  const action = hints?.action?.find(hint => hint.field === field)
  if (!action || field !== 'install_app') return action

  // 模拟器安装 APK 要先写入设备的 installation.path，初始值可以为空。
  if (row.type.kind !== 'emulator' || !node?.action || !(field in node.action)) return undefined
  if (!('installation' in node)) return undefined
  const { installation } = node
  const path = hints?.installation?.find(hint => hint.field === 'path')
  if (!path || !installation || typeof installation !== 'object' || !('path' in installation))
    return undefined
  return path.editable === true ? action : { ...action, editable: false }
}
