import type { MascotAssets, MascotDefinition } from './mascotPack'

export type AppearanceMode = 'light' | 'dark'
export type AppearanceMenuIconKey =
  | 'home'
  | 'scripts'
  | 'plugins'
  | 'plans'
  | 'emulators'
  | 'queue'
  | 'scheduler'
  | 'history'
  | 'tools'
  | 'themeStore'
  | 'settings'
  | 'testRouter'
  | 'ocrDev'
  | 'overlayMaskDev'
  | 'updateDownloadDev'
export type AppearanceCursorKey = 'default' | 'pointer' | 'text'

export interface AppearanceTokens {
  colorPrimary: string
  /** 第二主题色：带背景图时页头的标题和文档链接用它；不填时取主题色往正文色靠一半。 */
  colorSecondary?: string
  /** 页面大标题的颜色。带背景图时页头在表面上，标题先取 colorSecondary，没有才取它。 */
  colorPageTitle?: string
  colorBgLayout?: string
  colorBgContainer?: string
  colorBgElevated?: string
  colorText?: string
  colorTextSecondary?: string
  colorBorder?: string
  colorBorderSecondary?: string
  borderRadius?: number
}

export interface AppearanceBackground {
  path: string
  opacity?: number
  surfaceOpacity?: number
  position?: string
  size?: 'cover' | 'contain' | 'auto'
}

export type AppearanceMascot = MascotDefinition

export type AppearanceMenuIcons = Partial<Record<AppearanceMenuIconKey | 'default', string>>

export interface AppearanceCursor {
  path: string
  hotspotX?: number
  hotspotY?: number
}

export type AppearanceCursors = Partial<Record<AppearanceCursorKey, AppearanceCursor>>

interface AppearanceInfo {
  id: string
  name: string
  description?: string
  preview?: string
}

/** 列表只用于选择外观，图片和明暗资源在启用或试穿时按 ID 读取。 */
export type AppearanceSummary = Pick<AppearanceInfo, 'id' | 'name'>

export interface AppearanceVariant {
  name?: string
  tokens: AppearanceTokens
  background?: AppearanceBackground
  mascot?: AppearanceMascot
  menuIcons?: AppearanceMenuIcons
  cursors?: AppearanceCursors
}

export type AppearanceManifest = AppearanceInfo &
  (
    | (AppearanceVariant & { formatVersion: 1; mode: AppearanceMode })
    | { formatVersion: 2; variants: Partial<Record<AppearanceMode, AppearanceVariant>> }
  )

export interface InstalledVariant extends AppearanceVariant, MascotAssets {
  backgroundUrl?: string
  menuIconUrls?: AppearanceMenuIcons
  cursorUrls?: Partial<Record<AppearanceCursorKey, string>>
}

/** 顶层为当前显示的样式，双模式包保留两套完整资源供无 IO 切换。 */
export interface InstalledAppearance extends InstalledVariant {
  id: string
  name: string
  description?: string
  preview?: string
  previewUrl?: string
  formatVersion: 1 | 2
  mode: AppearanceMode
  variants?: Partial<Record<AppearanceMode, InstalledVariant>>
}

/** 商店删除确认时显示的本机包和来源版本。 */
export interface MarketplaceRemovalTarget {
  fileKey: string
  versionNo: number
  name: string
}
