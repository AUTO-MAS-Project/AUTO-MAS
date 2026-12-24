import {
  configOperations,
  supportsSharedConfig,
  type ConfigOperation,
} from '@/composables/scriptConfig'
import type { ComponentHint, GeneralUserConfig, PluginProvidedScriptType, UserGetOut } from '@/api'
import { parseStatusTagList } from '@/composables/useStatusTag'
import type { ScriptDetail, ScriptType } from '@/types/script'
import { isMaaFWFamily } from '@/plugins/maafwFamily'
import { declarativeGroups } from '@/components/declarative/declarativeLayout'
import { legacyAccountGroups } from '@/components/blocks/internal/legacyAccount'

/** 列表只读投影；用户操作用 scriptId / id 定位，不能作为配置整体回写。 */
export interface ScriptListUser {
  id: string
  scriptId: string
  showAccount: boolean
  name: string
  namespace?: string
  hints?: ComponentHint[]
  statusBinding?: { group: string; field: string }
  info: {
    name?: string | null
    enabled?: boolean | null
    id?: string | null
    password?: string | null
    mode?: string | null
    server?: string | null
    if_quick_config?: boolean | null
    tags?: ReturnType<typeof parseStatusTagList> | null
  }
}

export interface ScriptListItem {
  id: string
  scriptConfigType: string
  type: ScriptType
  name: string
  iconSrc?: string
  typeLabel?: string
  projectLabel?: string | null
  configActions?: ConfigOperation[]
  users: ScriptListUser[]
  /** null 表示读取成功；失败原因与真正的空账号列表分开。 */
  usersLoadError: string | null
}

type Provided = PluginProvidedScriptType & {
  i18nNamespace?: string
  displayName?: string
  iconSrc?: string
}

// 账号基本信息允许专项在公共字段之外声明自己的字段。
type UserDocument = UserGetOut['data'][string] & { info?: Record<string, unknown> | null }

export function toScriptListUser(
  scriptId: string,
  index: { uid: string; type: string },
  document: UserDocument | undefined,
  provided?: Provided
): ScriptListUser | null {
  if (!document) return null
  const general =
    index.type === 'GeneralUserConfig' && !document.info
      ? (document as GeneralUserConfig).Info
      : undefined
  if (general) {
    const { Name, Status, Base, Tag } = general
    const name = Name ?? `账号${index.uid}`
    return {
      id: index.uid,
      scriptId,
      name,
      showAccount: false,
      statusBinding: { group: 'Info', field: 'Status' },
      info: { name, enabled: Status ?? true, mode: Base, tags: parseStatusTagList(Tag) },
    }
  }
  const info = document.info ?? {}
  // 即将移除：账号字段还没迁到小写的专项，小写 info 里只有只读镜像，启停要读写大写 Info。
  const legacy = legacyAccountGroups(declarativeGroups(document.ui)).info
    ? (document as { Info?: Record<string, unknown> }).Info
    : undefined
  const name = (legacy?.Name ?? info.name ?? `账号${index.uid}`) as string
  const hints = document.ui?.hints?.info ?? []
  return {
    id: index.uid,
    scriptId,
    name,
    showAccount:
      provided?.hasAccountField !== false && Object.prototype.hasOwnProperty.call(info, 'id'),
    namespace: provided?.i18nNamespace,
    hints,
    statusBinding: legacy
      ? { group: 'Info', field: 'Status' }
      : Object.prototype.hasOwnProperty.call(info, 'enabled')
        ? { group: 'info', field: 'enabled' }
        : undefined,
    info: {
      name,
      enabled: ((legacy ? legacy.Status : info.enabled) ?? true) as boolean,
      id: provided?.hasAccountField === false ? undefined : (info.id as string | undefined),
      password:
        provided?.hasPasswordField === false ? undefined : (info.password as string | undefined),
      mode: (legacy ? legacy.Base : info.mode) as string | undefined,
      server: info.server as string | undefined,
      if_quick_config: (legacy ? legacy.IfQuickConfig : info.if_quick_config) as
        | boolean
        | undefined,
      tags: parseStatusTagList(info.tags),
    },
  }
}

export function toScriptListItem(
  script: ScriptDetail,
  users: ScriptListUser[],
  usersLoadError: string | null = null,
  provided?: Provided
): ScriptListItem {
  const shared = supportsSharedConfig(provided)
  const config = script.config as Record<string, unknown>
  const info = config?.info as Record<string, unknown> | undefined
  return {
    id: script.uid,
    scriptConfigType: script.scriptConfigType,
    type: script.type,
    name: script.name,
    typeLabel: provided?.displayName,
    iconSrc: provided?.iconSrc,
    projectLabel:
      isMaaFWFamily(script.type) && typeof info?.project_label === 'string'
        ? info.project_label
        : undefined,
    // 能力取自账号类型声明，与是否已经创建账号、当前选了哪个来源无关。
    configActions: shared ? configOperations(info) : [],
    users,
    usersLoadError,
  }
}
