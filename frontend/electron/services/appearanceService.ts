import * as fs from 'fs'
import * as path from 'path'
import type {
  AppearanceMode,
  AppearanceSummary,
  AppearanceManifest,
  AppearanceVariant,
  AppearanceBackground,
  AppearanceMenuIconKey,
  AppearanceMenuIcons,
  AppearanceCursorKey,
  AppearanceCursor,
  AppearanceCursors,
  AppearanceTokens,
  InstalledAppearance,
  InstalledVariant,
} from '../../src/core/types/appearancePackage'
import {
  AssetPackageError as AppearanceError,
  AssetPackageStore,
  assertAssetPath,
  assertOptionalNumber,
  assertPlainObject,
  assertString,
  fail,
  type LoadedAssetPackage,
  type PackageErrorCode,
} from './assetPackageService'
import { normalizeMascot, validateMascotAssets } from './mascotManifest'
import { getImageDimensions, type ImageDimensions } from './imageDimensions'
import { getLogger } from './logger'
export {
  ASSET_PACKAGE_LIMITS as APPEARANCE_LIMITS,
  AssetPackageError as AppearanceError,
} from './assetPackageService'

export const APPEARANCE_MENU_ICON_KEYS = [
  'home',
  'scripts',
  'plugins',
  'plans',
  'emulators',
  'queue',
  'scheduler',
  'history',
  'tools',
  'themeStore',
  'settings',
  'testRouter',
  'ocrDev',
  'overlayMaskDev',
  'updateDownloadDev',
] as const satisfies readonly AppearanceMenuIconKey[]
const APPEARANCE_CURSOR_KEYS = [
  'default',
  'pointer',
  'text',
] as const satisfies readonly AppearanceCursorKey[]
interface AppearanceImportResult {
  success: boolean
  appearance?: InstalledAppearance
  code?: PackageErrorCode
  error?: string
  existing?: InstalledAppearance
}

const logger = getLogger('外观包')
const HEX_COLOR = /^#[0-9a-f]{6}$/i
const APPEARANCE_ID = /^[a-z0-9][a-z0-9_-]{0,63}$/
const WINDOWS_DEVICE_NAME = /^(?:con|prn|aux|nul|clock\$|com[1-9]|lpt[1-9])(?:\..*)?$/i
const POSITION = /^(?:left|center|right)(?:\s+(?:top|center|bottom))?$/

function assertOptionalHex(value: unknown, name: string): string | undefined {
  if (value === undefined) return undefined
  if (typeof value !== 'string' || !HEX_COLOR.test(value)) fail(`${name} 必须是 #rrggbb 颜色`)
  return value.toLowerCase()
}

function assertHotspot(value: unknown, name: string): number {
  if (
    value === undefined ||
    typeof value !== 'number' ||
    !Number.isSafeInteger(value) ||
    value < 0 ||
    value > 63
  ) {
    if (value === undefined) return 0
    fail(`${name} 必须是 0 到 63 的整数`)
  }
  return value
}

function normalizeManifest(value: unknown, ignoredPaths = new Set<string>()): AppearanceManifest {
  const raw = assertPlainObject(value, 'theme.json')
  if (raw.formatVersion !== 1 && raw.formatVersion !== 2) fail('不支持的外观包版本')

  const id = assertString(raw.id, 'id', 64)
  if (!APPEARANCE_ID.test(id)) fail('id 只能包含小写字母、数字、下划线和短横线')
  if (WINDOWS_DEVICE_NAME.test(id)) fail('id 不能使用 Windows 保留名')
  const name = assertString(raw.name, 'name', 80)
  const description =
    raw.description === undefined ? undefined : assertString(raw.description, 'description', 300)

  const preview = raw.preview === undefined ? undefined : assertAssetPath(raw.preview, false)
  const info = {
    id,
    name,
    ...(description === undefined ? {} : { description }),
    ...(preview ? { preview } : {}),
  }
  if (raw.formatVersion === 1) {
    if (raw.mode !== 'light' && raw.mode !== 'dark') fail('mode 必须是 light 或 dark')
    return { ...info, formatVersion: 1, mode: raw.mode, ...normalizeStyle(raw, ignoredPaths) }
  }

  const input = assertPlainObject(raw.variants, 'variants')
  const variants: Partial<Record<AppearanceMode, AppearanceVariant>> = {}
  for (const [mode, value] of Object.entries(input)) {
    if (mode !== 'light' && mode !== 'dark') fail('variants 仅支持 light 和 dark')
    const variant = assertPlainObject(value, 'variants.' + mode)
    variants[mode] = {
      ...normalizeStyle(variant, ignoredPaths),
      ...(variant.name === undefined
        ? {}
        : { name: assertString(variant.name, 'variants.' + mode + '.name', 80) }),
    }
  }
  if (!variants.light && !variants.dark) fail('variants 至少需要一个模式')
  return { ...info, formatVersion: 2, variants }
}

function normalizeStyle(
  raw: Record<string, unknown>,
  ignoredPaths: Set<string>
): Omit<AppearanceVariant, 'name'> {
  const rawTokens = assertPlainObject(raw.tokens, 'tokens')
  const colorPrimary = assertOptionalHex(rawTokens.colorPrimary, 'tokens.colorPrimary')
  if (!colorPrimary) fail('tokens.colorPrimary 是必填项')

  const tokens: AppearanceTokens = {
    colorPrimary,
    colorSecondary: assertOptionalHex(rawTokens.colorSecondary, 'tokens.colorSecondary'),
    colorPageTitle: assertOptionalHex(rawTokens.colorPageTitle, 'tokens.colorPageTitle'),
    colorBgLayout: assertOptionalHex(rawTokens.colorBgLayout, 'tokens.colorBgLayout'),
    colorBgContainer: assertOptionalHex(rawTokens.colorBgContainer, 'tokens.colorBgContainer'),
    colorBgElevated: assertOptionalHex(rawTokens.colorBgElevated, 'tokens.colorBgElevated'),
    colorText: assertOptionalHex(rawTokens.colorText, 'tokens.colorText'),
    colorTextSecondary: assertOptionalHex(
      rawTokens.colorTextSecondary,
      'tokens.colorTextSecondary'
    ),
    colorBorder: assertOptionalHex(rawTokens.colorBorder, 'tokens.colorBorder'),
    colorBorderSecondary: assertOptionalHex(
      rawTokens.colorBorderSecondary,
      'tokens.colorBorderSecondary'
    ),
    borderRadius: assertOptionalNumber(rawTokens.borderRadius, 'tokens.borderRadius', 0, 32),
  }

  const background = normalizeBackground(raw.background)
  const mascot = normalizeMascot(raw.mascot)
  const menuIcons = normalizeMenuIcons(raw.menuIcons, ignoredPaths)
  const cursors = normalizeCursors(raw.cursors)

  return {
    tokens,
    ...(background === undefined ? {} : { background }),
    ...(mascot === undefined ? {} : { mascot }),
    ...(menuIcons === undefined ? {} : { menuIcons }),
    ...(cursors === undefined ? {} : { cursors }),
  }
}

function normalizeMenuIcons(
  value: unknown,
  ignoredPaths: Set<string>
): AppearanceMenuIcons | undefined {
  if (value === undefined) return undefined
  const raw = assertPlainObject(value, 'menuIcons')
  const menuIcons: AppearanceMenuIcons = {}
  for (const [key, assetPath] of Object.entries(raw)) {
    // 不显示已移除或新版才有的菜单，但其图片仍是清单声明的资源。
    if (key !== 'default' && !(APPEARANCE_MENU_ICON_KEYS as readonly string[]).includes(key)) {
      try {
        ignoredPaths.add(assertAssetPath(assetPath, true).toLowerCase())
      } catch (error) {
        // 未知菜单的值可能使用新版格式，沿用跳过行为，不为它放行任何文件。
        if (!(error instanceof AppearanceError)) throw error
      }
      logger.warn(`外观包 menuIcons 含本版本不认识的菜单键，已忽略: ${key}`)
      continue
    }
    menuIcons[key as keyof AppearanceMenuIcons] = assertAssetPath(assetPath, true)
  }
  return menuIcons
}

function normalizeCursors(value: unknown): AppearanceCursors | undefined {
  if (value === undefined) return undefined
  const raw = assertPlainObject(value, 'cursors')
  const cursors: AppearanceCursors = {}
  for (const [key, cursorValue] of Object.entries(raw)) {
    if (!(APPEARANCE_CURSOR_KEYS as readonly string[]).includes(key)) {
      fail(`cursors 包含未知光标键: ${key}`)
    }
    const cursor = assertPlainObject(cursorValue, `cursors.${key}`)
    const assetPath = assertAssetPath(cursor.path, true)
    if (path.posix.extname(assetPath).toLowerCase() !== '.png') {
      fail(`cursors.${key}.path 必须是 PNG 图片`)
    }
    cursors[key as AppearanceCursorKey] = {
      path: assetPath,
      hotspotX: assertHotspot(cursor.hotspotX, `cursors.${key}.hotspotX`),
      hotspotY: assertHotspot(cursor.hotspotY, `cursors.${key}.hotspotY`),
    }
  }
  return cursors
}

function normalizeBackground(value: unknown): AppearanceBackground | undefined {
  if (value === undefined) return undefined
  const raw = assertPlainObject(value, 'background')
  const pathValue = assertAssetPath(raw.path, true)
  const opacity = assertOptionalNumber(raw.opacity, 'background.opacity', 0, 1)
  const surfaceOpacity = assertOptionalNumber(raw.surfaceOpacity, 'background.surfaceOpacity', 0, 1)
  const position =
    raw.position === undefined ? undefined : assertString(raw.position, 'background.position', 32)
  if (position !== undefined && !POSITION.test(position)) fail('background.position 不受支持')
  const size = raw.size === undefined ? undefined : raw.size
  if (size !== undefined && size !== 'cover' && size !== 'contain' && size !== 'auto') {
    fail('background.size 不受支持')
  }
  return {
    path: pathValue,
    ...(opacity === undefined ? {} : { opacity }),
    ...(surfaceOpacity === undefined ? {} : { surfaceOpacity }),
    ...(position === undefined ? {} : { position }),
    ...(size === undefined ? {} : { size }),
  }
}

function pngDimensions(relativePath: string, data: Buffer): { width: number; height: number } {
  if (
    (path.posix.extname(relativePath).toLowerCase() === '.png' ? 'image/png' : '') !== 'image/png'
  ) {
    fail(`光标资源必须是 PNG 图片: ${relativePath}`)
  }
  if (
    data.length < 33 ||
    data.readUInt32BE(8) !== 13 ||
    data.subarray(12, 16).toString('ascii') !== 'IHDR'
  ) {
    fail(`PNG 缺少有效 IHDR: ${relativePath}`)
  }
  const width = data.readUInt32BE(16)
  const height = data.readUInt32BE(20)
  if (width < 1 || width > 64 || height < 1 || height > 64) {
    fail(`光标图片尺寸必须在 1 到 64 像素之间: ${relativePath}`)
  }
  return { width, height }
}

function validateCursorData(
  key: AppearanceCursorKey,
  cursor: AppearanceCursor,
  data: Buffer
): void {
  const { width, height } = pngDimensions(cursor.path, data)
  if ((cursor.hotspotX ?? 0) >= width || (cursor.hotspotY ?? 0) >= height) {
    fail(`cursors.${key} 的热点必须位于图片范围内`)
  }
}

function styles(manifest: AppearanceManifest): AppearanceVariant[] {
  return manifest.formatVersion === 1 ? [manifest] : Object.values(manifest.variants)
}

function referencedPaths(manifest: AppearanceManifest): string[] {
  const paths = styles(manifest).flatMap(stylePaths)
  if (manifest.preview) paths.push(manifest.preview)
  return [...new Set(paths)]
}

function stylePaths(manifest: AppearanceVariant): string[] {
  return [
    manifest.background?.path,
    manifest.mascot?.path,
    manifest.mascot?.animation?.path,
    manifest.mascot?.animation?.lookPath,
    manifest.mascot?.animation?.resultPath,
    manifest.mascot?.animation?.dragPath,
    ...Object.values(manifest.menuIcons ?? {}),
    ...Object.values(manifest.cursors ?? {}).map(cursor => cursor.path),
  ].filter((value): value is string => Boolean(value))
}

function serializeStyle(
  manifest: AppearanceVariant,
  getAsset: (path?: string) => string | undefined,
  tryOn: boolean
): InstalledVariant {
  const menuIconUrls: AppearanceMenuIcons = {}
  for (const [key, assetPath] of Object.entries(manifest.menuIcons ?? {})) {
    const url = getAsset(assetPath)
    if (url) menuIconUrls[key as keyof AppearanceMenuIcons] = url
  }
  const cursorUrls: Partial<Record<AppearanceCursorKey, string>> = {}
  for (const [key, cursor] of Object.entries(manifest.cursors ?? {})) {
    const url = getAsset(cursor.path)
    if (url) cursorUrls[key as AppearanceCursorKey] = url
  }
  return {
    ...manifest,
    ...(manifest.background ? { backgroundUrl: getAsset(manifest.background.path) } : {}),
    ...(tryOn
      ? {}
      : {
          ...(manifest.mascot ? { mascotUrl: getAsset(manifest.mascot.path) } : {}),
          ...(manifest.mascot?.animation
            ? { mascotAnimationUrl: getAsset(manifest.mascot.animation.path) }
            : {}),
          ...(manifest.mascot?.animation?.lookPath
            ? { mascotLookUrl: getAsset(manifest.mascot.animation.lookPath) }
            : {}),
          ...(manifest.mascot?.animation?.resultPath
            ? { mascotResultUrl: getAsset(manifest.mascot.animation.resultPath) }
            : {}),
          ...(manifest.mascot?.animation?.dragPath
            ? { mascotDragUrl: getAsset(manifest.mascot.animation.dragPath) }
            : {}),
        }),
    ...(manifest.menuIcons ? { menuIconUrls } : {}),
    ...(manifest.cursors ? { cursorUrls } : {}),
  }
}

function resolvePackage(
  manifest: AppearanceManifest,
  getAsset: (path?: string) => string | undefined,
  tryOn = false
): InstalledAppearance {
  const preview = manifest.preview ? { previewUrl: getAsset(manifest.preview) } : {}
  if (manifest.formatVersion === 1) {
    return { ...serializeStyle(manifest, getAsset, tryOn), ...manifest, ...preview }
  }
  const { variants: input, ...info } = manifest
  const light = input.light && serializeStyle(input.light, getAsset, tryOn)
  const dark = input.dark && serializeStyle(input.dark, getAsset, tryOn)
  const primary = light ?? dark
  if (!primary) fail('variants 至少需要一个模式')
  return {
    ...primary,
    ...info,
    ...preview,
    mode: light ? 'light' : 'dark',
    variants: { ...(light ? { light } : {}), ...(dark ? { dark } : {}) },
  }
}

function serializeAppearance({
  manifest,
  assets,
}: LoadedAssetPackage<AppearanceManifest>): InstalledAppearance {
  return resolvePackage(manifest, key => (key ? assets[key] : undefined))
}

const store = new AssetPackageStore<AppearanceManifest>({
  directoryName: 'appearances',
  manifestName: 'theme.json',
  normalize: normalizeManifest,
  referencedPaths,
  validateAssets(manifest, read) {
    for (const variant of styles(manifest)) {
      for (const [key, cursor] of Object.entries(variant.cursors ?? {}))
        validateCursorData(key as AppearanceCursorKey, cursor, read(cursor.path))
      validateMascotAssets(variant.mascot, read)
    }
  },
})

export const getAppearanceRoot = (userDataPath: string): string => store.root(userDataPath)
export const validateAppearanceManifest = normalizeManifest
export const readAppearancePackage = (zipPath: string) => store.readArchive(zipPath)

/** 与安装共用校验，只读预览并构建内存试穿沙盒所需资产（不含桌宠帧），不写用户目录。 */
export async function inspectAppearancePackage(zipPath: string): Promise<{
  manifest: AppearanceVariant & {
    id: string
    name: string
    description?: string
    mode: AppearanceMode
  }
  previewUrl?: string
  previewDimensions?: ImageDimensions
  tryOnAppearance: InstalledAppearance
}> {
  const pack = await store.readArchive(zipPath)
  try {
    const { manifest, files } = pack
    const fileMap = new Map(files.map(file => [file.path.toLowerCase(), file]))
    const toDataUrl = (assetPath: string | undefined): string | undefined => {
      if (!assetPath) return undefined
      const matched = fileMap.get(assetPath.toLowerCase())
      if (!matched) return undefined
      return `data:${matched.mime};base64,${fs.readFileSync(matched.source).toString('base64')}`
    }

    const previewFile = manifest.preview ? fileMap.get(manifest.preview.toLowerCase()) : undefined
    const previewBuffer = previewFile ? fs.readFileSync(previewFile.source) : undefined
    const previewUrl =
      previewFile && previewBuffer
        ? `data:${previewFile.mime};base64,${previewBuffer.toString('base64')}`
        : undefined
    const previewDimensions = previewBuffer
      ? (getImageDimensions(previewBuffer) ?? undefined)
      : undefined

    const tryOnAppearance = resolvePackage(
      manifest,
      key => (key === manifest.preview ? previewUrl : toDataUrl(key)),
      true
    )
    const variants = styles(manifest)
    // 预检汇总所有模式，试穿时仍按用户的明暗偏好解析。
    const menuIcons: AppearanceMenuIcons = Object.assign(
      {},
      ...variants.map(item => item.menuIcons)
    )
    if (
      variants.some(item => Object.keys(item.menuIcons ?? {}).length && !item.menuIcons?.default)
    ) {
      delete menuIcons.default
    }
    const summary = {
      ...manifest,
      mode: tryOnAppearance.mode,
      tokens: tryOnAppearance.tokens,
      menuIcons,
      cursors: Object.assign({}, ...variants.map(item => item.cursors)),
      background: variants.find(item => item.background)?.background,
      mascot: variants.find(item => item.mascot)?.mascot,
    }
    return {
      manifest: summary,
      ...(previewUrl ? { previewUrl } : {}),
      ...(previewDimensions ? { previewDimensions } : {}),
      tryOnAppearance,
    }
  } finally {
    await fs.promises.rm(pack.directory, { recursive: true, force: true })
  }
}

export async function importAppearancePackage(
  userDataPath: string,
  zipPath: string,
  replace = false
): Promise<AppearanceImportResult> {
  try {
    const root = store.root(userDataPath)
    const pack = await store.readArchive(zipPath, root)
    let installed: ReturnType<typeof store.install>
    try {
      installed = store.install(userDataPath, pack, replace)
    } finally {
      await fs.promises.rm(pack.directory, { recursive: true, force: true })
    }
    const { item, existing, ...result } = installed
    return {
      ...result,
      ...(item ? { appearance: serializeAppearance(item) } : {}),
      ...(existing ? { existing: serializeAppearance(existing) } : {}),
    }
  } catch (error) {
    return {
      success: false,
      code: error instanceof AppearanceError ? error.code : 'IMPORT_FAILED',
      error: error instanceof Error ? error.message : String(error),
    }
  }
}

// 只从随应用发布的只读目录加载。冒号不属于 ZIP 合法 ID，导入包不能冒充内置主题。
const builtinRoot = path.resolve(__dirname, '../../public')
const builtinIds = ['ptilopsis']
const builtins = new Map<string, InstalledAppearance>()
function getBuiltin(id: string): InstalledAppearance | null {
  const cached = builtins.get(id)
  if (cached) return cached
  const key = builtinIds.find(name => id === 'builtin:' + name)
  if (!key) return null
  const item = store.get(builtinRoot, key)
  if (!item) {
    logger.warn('内置外观缺失或损坏: ' + key)
    return null
  }
  const appearance = { ...serializeAppearance(item), id }
  builtins.set(id, appearance)
  return appearance
}

export function listAppearances(userDataPath: string): AppearanceSummary[] {
  const presets = store
    .list(builtinRoot, 'manifest')
    .filter(({ manifest }) => builtinIds.includes(manifest.id))
    .map(({ manifest: { id, name } }) => ({ id: 'builtin:' + id, name }))
  const local = store
    .list(userDataPath, 'manifest')
    .map(({ manifest: { id, name } }) => ({ id, name }))
  return [...presets, ...local]
}
export function getAppearance(userDataPath: string, id: string): InstalledAppearance | null {
  if (id.startsWith('builtin:')) return getBuiltin(id)
  const item = store.get(userDataPath, id)
  return item ? serializeAppearance(item) : null
}
export const isAppearanceGone = (userDataPath: string, id: string): boolean =>
  !id.startsWith('builtin:') && store.isGone(userDataPath, id)
export const removeAppearance = (userDataPath: string, id: string) =>
  id.startsWith('builtin:')
    ? { success: false, error: '内置外观不可删除' }
    : store.remove(userDataPath, id)
