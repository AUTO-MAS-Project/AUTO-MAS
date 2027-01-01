import type {
  AppearanceCategory,
  ResourcePackageFailureCode,
  MascotSummary,
} from '../types/mascotPack'
import type {
  AppearanceMode,
  AppearanceTokens,
  InstalledAppearance,
} from '../types/appearancePackage'

export type * from '../types/appearancePackage'

export function supportsBothModes(pack?: InstalledAppearance | null): boolean {
  return Boolean(pack?.variants?.light && pack.variants.dark)
}

/** 设置页的覆盖确认、失败提示和安装后预览都在 useAppearanceSettings 里，这里只关心结局。 */
export type OnlineAppearanceInstallOutcome = 'installed' | 'partial' | 'cancelled' | 'failed'

export interface OnlineAppearanceInstallOptions {
  /** 安装成功后立即切换为当前生效外观（如试穿后确认应用）。 */
  applyImmediately?: boolean
  /** 仅更新资源包本身，不修改当前生效的主题或桌宠选择，也不弹单项预览提示（用于批量更新）。 */
  preserveCurrentSelection?: boolean
  /** 仅当冲突的本机资源 ID 与此值完全一致时才允许静默覆盖，防止批量升级误覆盖其他本机包。 */
  allowReplaceId?: string
}

export interface AppearanceImportResult {
  success: boolean
  appearance?: InstalledAppearance
  code?:
    | ResourcePackageFailureCode
    | 'INVALID_PACKAGE'
    | 'INVALID_ANIMATION'
    | 'DUPLICATE_ID'
    | 'IMPORT_FAILED'
    | 'UNSUPPORTED'
  error?: string
  existing?: InstalledAppearance
}

export interface AppearanceCleanupResult {
  success: boolean
  cleared?: boolean
  appearanceId?: string | null
  error?: string
}

/** 数据中心上的外观包在本机的安装状态；只认通过在线安装装上、且目录仍在的包。 */
export interface OnlineAppearanceInstalled {
  appearanceId: string
  versionNo: number
}

export interface ImageDimensions {
  width: number
  height: number
}

/** 上传/在线包解析得到的机器可判定预检摘要（不含写盘状态）。 */
export interface AppearancePrecheckInfo {
  hasCustomMenuIcons: boolean
  hasDefaultMenuIcon: boolean
  menuIconCount: number
  hasBackground: boolean
  hasCursors: boolean
  hasMascot: boolean
  previewDimensions?: ImageDimensions
}

export interface OnlineAppearanceItem {
  categoryKey?: AppearanceCategory
  fileKey: string
  displayName: string
  description: string
  ownerUsername: string
  publishedVersionNo: number | null
  publishedAt: string
  updatedAt: string
  installed: OnlineAppearanceInstalled | null
  /** 发布版本有没有封面；有才去取 getOnlineAppearanceCover。 */
  hasCover: boolean
  /** 数据中心累计下载次数；旧接口缺省时按 0 处理。 */
  downloadCount?: number
  /** 数据中心标签名称列表。 */
  tags?: string[]
}

export interface OnlineAppearanceVersion {
  versionNo: number
  fileSize: number
  sha256: string
  changeNote: string
  createdAt: string
  hasCover: boolean
}

export interface OnlineAppearanceQuery {
  page?: number
  pageSize?: number
  keyword?: string
}

export type OnlineAppearanceErrorCode =
  | 'NETWORK'
  | 'NOT_FOUND'
  | 'BAD_RESPONSE'
  | 'TOO_LARGE'
  | 'CHECKSUM_MISMATCH'
  | 'EXPIRED'
  | 'UNSUPPORTED'

export interface OnlineAppearanceListResult {
  success: boolean
  items?: OnlineAppearanceItem[]
  pagination?: { page: number; pageSize: number; total: number; hasNext: boolean }
  code?: OnlineAppearanceErrorCode
  error?: string
}

export interface OnlineAppearanceDetailResult {
  success: boolean
  item?: OnlineAppearanceItem
  /** 按版本号从新到旧排列。 */
  versions?: OnlineAppearanceVersion[]
  code?: OnlineAppearanceErrorCode
  error?: string
}

/** 已下载并校验过的包里读出的外观摘要，用于安装前预览与试穿沙盒。 */
export interface OnlineAppearancePreview {
  id: string
  name: string
  description?: string
  mode?: AppearanceMode
  tokens?: AppearanceTokens
  previewUrl?: string
  /** 仅用于内存试穿沙盒的完整界面外观（不含桌宠动画帧，不落盘）。 */
  tryOnAppearance?: InstalledAppearance
  /** 主题包内是否附带配套桌宠（试穿时不切换当前桌宠，用于明确提示用户）。 */
  hasBundledMascot?: boolean
  /** 机器可判定的结构/资产预检摘要。 */
  precheck?: AppearancePrecheckInfo
}

export type OnlineAppearancePreparePhase = 'metadata' | 'downloading' | 'verifying'

export interface OnlineAppearancePrepareProgress {
  categoryKey: AppearanceCategory
  fileKey: string
  versionNo: number
  phase: OnlineAppearancePreparePhase
  loadedBytes: number
  totalBytes: number
  percent: number
}

export interface OnlineAppearancePrepareResult {
  success: boolean
  /** 主进程里这份已校验临时包的句柄，安装时只认它，不接受路径或 URL。 */
  token?: string
  fileKey?: string
  versionNo?: number
  fileSize?: number
  sha256?: string
  appearance?: OnlineAppearancePreview
  /** 本机已有同 ID 外观时给出名字，安装会走覆盖确认。 */
  existing?: { id: string; name: string } | null
  code?: OnlineAppearanceErrorCode | AppearanceImportResult['code']
  error?: string
}

export interface OnlineAppearanceInstallResult extends Omit<
  AppearanceImportResult,
  'code' | 'existing'
> {
  mascot?: MascotSummary
  existing?: InstalledAppearance | MascotSummary
  code?: AppearanceImportResult['code'] | OnlineAppearanceErrorCode
}

export interface OnlineAppearanceCoverResult {
  success: boolean
  /** 封面图片的 data URL（PNG / JPEG / WebP），主进程内存里按 fileKey + 版本号缓存。 */
  dataUrl?: string
  code?: OnlineAppearanceErrorCode
  error?: string
}

/** 上传前读取本地外观 ZIP 的结果；与导入同一套校验，不写任何目录。 */
export interface LocalAppearanceInspectResult {
  success: boolean
  appearance?: OnlineAppearancePreview
  fileSize?: number
  code?: AppearanceImportResult['code']
  error?: string
}
