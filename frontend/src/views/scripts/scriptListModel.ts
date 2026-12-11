import type { PluginProvidedScriptType } from '@/api'
import { UserIndexItem } from '@/api'
import type { MaaUserConfig_Info, UserGetOut } from '@/api'
import type { ScriptDetail, ScriptType } from '@/types/script'
import { isMaaFWFamily, maafwUserConfigTypes } from '@/plugins/maafwFamily'

/** 列表只读投影；用户操作用 scriptId / id 定位，不能作为配置整体回写。 */
export interface ScriptListUser {
  id: string
  scriptId: string
  showAccount: boolean
  name: string
  Info: Pick<
    MaaUserConfig_Info,
    'Name' | 'Id' | 'Password' | 'Status' | 'Tag' | 'IfQuickConfig'
  > & {
    Base?: string | null
    Server?: string | null
    Resource?: string | null
  }
  Game?: {
    GameRegion?: string | null
    BilibiliAccountName?: string | null
  }
}

export interface ScriptListItem {
  id: string
  scriptConfigType: string
  type: ScriptType
  name: string
  iconSrc?: string
  projectLabel?: string | null
  controllerType?: string | null
  users: ScriptListUser[]
  /** null 表示读取成功；失败原因与真正的空账号列表分开。 */
  usersLoadError: string | null
}

const ACCOUNT_CONFIG_TYPES = new Set([
  'MaaUserConfig',
  'SrcUserConfig',
  'MaaEndUserConfig',
  'OkwwUserConfig',
  'OkNteUserConfig',
  'HSRUserConfig',
  'BetterGIUserConfig',
])

const PASSWORD_CONFIG_TYPES = new Set(['MaaUserConfig', 'SrcUserConfig', 'MaaEndUserConfig'])

const BASE_DEFAULTS: Partial<Record<string, string>> = {
  MaaUserConfig: 'shared',
  SrcUserConfig: 'shared',
  MaaEndUserConfig: 'shared',
  OkwwUserConfig: 'shared',
  OkNteUserConfig: 'shared',
  WhimboxUserConfig: 'shared',
  ZzzOdUserConfig: 'independent',
}

const SERVER_DEFAULTS: Partial<Record<string, string>> = {
  MaaUserConfig: 'Official',
  SrcUserConfig: 'CN-Official',
}

const USER_CONFIG_TYPES: ReadonlySet<string> = new Set([
  ...Object.values(UserIndexItem.type),
  ...maafwUserConfigTypes(),
])

// 老列表对普通专项只补 undefined，MaaFW 的名称则把 null / 空串也当作缺省。
const defaultIfMissing = <T>(value: T | undefined, fallback: T): T =>
  value === undefined ? fallback : value

/** 声明式插件账号按声明字段名返回（info.name / info.enabled），原生专项仍是 Info.Name / Info.Status。 */
interface ContractUserInfo {
  name?: string | null
  enabled?: boolean | null
  if_quick_config?: boolean | null
}

const readUserInfo = (config: UserGetOut['data'][string]) => {
  const legacy = (config as { Info?: Record<string, unknown> }).Info ?? {}
  const declared = (config as { info?: ContractUserInfo }).info ?? {}
  return {
    name: (legacy.Name ?? declared.name) as string | null | undefined,
    status: (legacy.Status ?? declared.enabled) as boolean | null | undefined,
    quickConfig: legacy.IfQuickConfig ?? declared.if_quick_config,
  }
}

export function toScriptListUser(
  scriptId: string,
  index: { uid: string; type: string },
  config: UserGetOut['data'][string] | undefined,
  provided?: PluginProvidedScriptType
): ScriptListUser | null {
  if (!config || (!provided && !USER_CONFIG_TYPES.has(index.type))) return null
  const info = config.Info
  const declaredInfo = readUserInfo(config)
  const fallbackName = `账号${index.uid}`
  const isMaaFW = maafwUserConfigTypes().has(index.type)
  const hasAccount = provided?.hasAccountField ?? ACCOUNT_CONFIG_TYPES.has(index.type)
  const hasPassword = provided?.hasPasswordField ?? PASSWORD_CONFIG_TYPES.has(index.type)
  const baseDefault = BASE_DEFAULTS[index.type]
  const serverDefault = SERVER_DEFAULTS[index.type]
  const quickConfig =
    info && 'IfQuickConfig' in info ? info.IfQuickConfig : declaredInfo.quickConfig
  const game =
    index.type === 'ZzzOdUserConfig' && 'Game' in config
      ? (config.Game as ScriptListUser['Game'])
      : undefined

  return {
    id: index.uid,
    scriptId,
    // 旧宿主只在账密专项展示账号标签，其余 Id 仍参与搜索。
    showAccount: provided?.hasAccountField ?? hasPassword,
    name: declaredInfo.name || fallbackName,
    Info: {
      Name: isMaaFW
        ? declaredInfo.name || fallbackName
        : defaultIfMissing(declaredInfo.name, fallbackName),
      Status: isMaaFW ? (declaredInfo.status ?? true) : defaultIfMissing(declaredInfo.status, true),
      Id: hasAccount ? defaultIfMissing(info && 'Id' in info ? info.Id : undefined, '') : undefined,
      Password: hasPassword
        ? defaultIfMissing(info && 'Password' in info ? info.Password : undefined, '')
        : undefined,
      // 账号配置里的配置来源：有该字段的专项取真实值，没有的按列表默认展示
      Base: 'Base' in (info ?? {}) ? (info as { Base?: string }).Base : baseDefault,
      Server:
        serverDefault === undefined
          ? undefined
          : defaultIfMissing(info && 'Server' in info ? info.Server : undefined, serverDefault),
      Resource:
        index.type === 'MaaEndUserConfig'
          ? defaultIfMissing(info && 'Resource' in info ? info.Resource : undefined, '')
          : undefined,
      IfQuickConfig:
        typeof quickConfig === 'boolean'
          ? quickConfig
          : quickConfig === undefined && index.type === 'OkwwUserConfig'
            ? true
            : undefined,
      Tag: defaultIfMissing(info?.Tag, null),
    },
    ...(index.type === 'ZzzOdUserConfig'
      ? {
          Game: {
            GameRegion: defaultIfMissing(game?.GameRegion, 'cn'),
            BilibiliAccountName: defaultIfMissing(game?.BilibiliAccountName, ''),
          },
        }
      : {}),
  }
}

export function toScriptListItem(
  script: ScriptDetail,
  users: ScriptListUser[],
  usersLoadError: string | null = null
): ScriptListItem {
  const config = script.config
  return {
    id: script.uid,
    scriptConfigType: script.scriptConfigType,
    type: script.type,
    name: script.name,
    projectLabel:
      isMaaFWFamily(script.type) && config?.Info && 'ProjectLabel' in config.Info
        ? config.Info.ProjectLabel
        : undefined,
    controllerType:
      script.type === 'MaaEnd' &&
      config &&
      'Game' in config &&
      config.Game &&
      'ControllerType' in config.Game
        ? config.Game.ControllerType
        : undefined,
    users,
    usersLoadError,
  }
}
