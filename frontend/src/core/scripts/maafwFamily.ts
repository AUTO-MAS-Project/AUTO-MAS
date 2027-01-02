import m9aIcon from '@/shared/assets/M9A.ico'
import maafwIcon from '@/shared/assets/maafw.png'
import mssIcon from '@/shared/assets/mss.png'

export const MAAFW_FAMILY = ['MaaFW', 'M9A', 'MSS'] as const
export type MaaFWFamilyType = (typeof MAAFW_FAMILY)[number]

/** 是否由 MaaFW 引擎运行（MaaFW 本身或 M9A、MSS） */
export const isMaaFWFamily = (type: string | null | undefined): type is MaaFWFamilyType =>
  MAAFW_FAMILY.some(member => member === type)

/** 通用 MFW 使用项目图标，取不到时回退到 MFW 图标。 */
export const maafwUsesProjectIcon = (type: string | null | undefined): boolean => type === 'MaaFW'

export const maafwLabel = (type: MaaFWFamilyType): string => (type === 'MaaFW' ? 'MFW' : type)

export const maafwLogo = (type: MaaFWFamilyType): string =>
  ({ MaaFW: maafwIcon, M9A: m9aIcon, MSS: mssIcon })[type]
