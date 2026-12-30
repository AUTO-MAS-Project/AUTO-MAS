import { SCRIPT_METADATA } from '@/core/scripts/scriptMetadata'

const FAMILY = ['MaaFW', 'M9A', 'MSS'] as const
export type MaaFWFamilyType = (typeof FAMILY)[number]

const USER_CONFIG_TYPES: ReadonlySet<string> = new Set(FAMILY.map(type => type + 'UserConfig'))

/** 是否由 MaaFW 引擎运行（MaaFW 本身或 M9A、MSS） */
export const isMaaFWFamily = (type: string | null | undefined): type is MaaFWFamilyType =>
  FAMILY.some(member => member === type)

/** 后端用户配置类名（M9A / MSS 的用户类都是 MaaFWUserConfig 的子类） */
export const maafwUserConfigTypes = (): ReadonlySet<string> => USER_CONFIG_TYPES

/** 后端脚本配置类名 → 脚本类型（脚本详情里只有配置类名） */
export const maafwScriptTypeByConfigType = (): Record<string, MaaFWFamilyType> =>
  Object.fromEntries(FAMILY.map(type => [type + 'Config', type]))

/** 通用 MFW 使用项目图标，取不到时回退到 MFW 图标。 */
export const maafwUsesProjectIcon = (type: string | null | undefined): boolean =>
  type === 'MaaFW'

export const maafwLabel = (type: MaaFWFamilyType): string => SCRIPT_METADATA[type].label

export const maafwLogo = (type: MaaFWFamilyType): string => SCRIPT_METADATA[type].logo
