import { observePreference } from '@/core/telemetry/preferenceAnalytics'
import { observeFeature } from '@/core/telemetry/featureAnalytics'
import { computed, ref, shallowRef, watch } from 'vue'
import { theme } from 'ant-design-vue'
import { ptilopsisColors, themeColors, type ThemeColor } from './themeColors'
import { getConfig, saveConfig, type FrontendConfig } from '@/core/config/config'
import {
  createAppearanceCursorApplier,
  normalizeCursorSize,
} from '@/core/appearance/appearanceCursor'
import { createAppearanceBackgroundApplier } from './appearanceBackground'
import { createAppearanceSurfaceColor, getAppearanceSurfaceOpacity } from './appearanceSurfaces'
import {
  supportsBothModes,
  type AppearanceSummary,
  type InstalledAppearance,
  type MarketplaceRemovalTarget,
  type OnlineAppearanceInstallResult,
} from '@/core/appearance/appearance'
import {
  clampCustomSurfaceOpacity,
  createCustomBackgroundDataUrl,
  CUSTOM_BACKGROUND_MAX_BYTES,
  hasCustomBackgroundExtension,
} from '@/core/appearance/customBackground'

type AntTokens = ReturnType<typeof theme.useToken>['token']['value']
const resolvedAntTokens = shallowRef<AntTokens>()

export type ThemeMode = 'system' | 'light' | 'dark'
export type { ThemeColor } from './themeColors'

const themeMode = ref<ThemeMode>('system')
const themeColor = ref<ThemeColor>('blue')
const appearanceId = ref<string | null>(null)
const persistedAppearance = ref<InstalledAppearance | null>(null)
// 试穿沙盒纯内存态：绝不写入配置或磁盘，重启/崩溃自动回到 persistedAppearance。
const tryOnAppearance = ref<InstalledAppearance | null>(null)
const tryOnComparing = ref(false)
const mediaQuery = window.matchMedia('(prefers-color-scheme: dark)')
const systemDark = ref(mediaQuery.matches)
const preferredMode = computed(() =>
  themeMode.value === 'system' ? (systemDark.value ? 'dark' : 'light') : themeMode.value
)

function resolveAppearance(pack: InstalledAppearance | null): InstalledAppearance | null {
  if (!pack?.variants) return pack
  const mode = preferredMode.value
  const variant = pack.variants[mode]
  if (!variant || mode === pack.mode) return pack
  // 从目标模式独立构建，避免沿用另一模式的背景、图标或光标。
  const { id, name, description, formatVersion, preview, previewUrl, variants } = pack
  return { ...variant, id, name, description, formatVersion, preview, previewUrl, variants, mode }
}

const selectedAppearance = computed(() => resolveAppearance(persistedAppearance.value))
const activeAppearance = computed(() =>
  tryOnAppearance.value && !tryOnComparing.value
    ? resolveAppearance(tryOnAppearance.value)
    : selectedAppearance.value
)
const cursorSizePx = ref<number | null>(null)
let savedCursorSizePx: number | null = null
let cursorSizeSaveTimer: ReturnType<typeof setTimeout> | undefined
let cursorSizeRevision = 0
let cursorSizeBroadcastRevision = 0
let cursorSizePending = false
const applyAppearanceCursor = createAppearanceCursorApplier()

const previewCursorSize = (value: number | null, onError: () => void) => {
  cursorSizePx.value = normalizeCursorSize(value)
  const next = cursorSizePx.value
  const revision = ++cursorSizeRevision
  cursorSizePending = true
  clearTimeout(cursorSizeSaveTimer)
  cursorSizeSaveTimer = setTimeout(async () => {
    const broadcastRevision = cursorSizeBroadcastRevision
    try {
      await observePreference('cursor_size', next === null ? 'auto' : 'custom', () =>
        saveConfig({ cursorSizePx: next })
      )
      if (broadcastRevision === cursorSizeBroadcastRevision) savedCursorSizePx = next
    } catch {
      onError()
    } finally {
      if (revision === cursorSizeRevision) {
        cursorSizePending = false
        cursorSizePx.value = savedCursorSizePx
      }
    }
  }, 300)
}

const appearances = ref<AppearanceSummary[]>([])
// 完整资源不进入列表。已读的包可直接用于明暗切换、试穿和保存失败后的回滚。
const appearanceCache = new Map<string, InstalledAppearance>()

async function loadAppearance(id: string): Promise<InstalledAppearance | null> {
  const cached = appearanceCache.get(id)
  if (cached) return cached
  const revision = appearanceLoadRevision
  const pack = await window.electronAPI.getAppearance?.(id)
  if (revision !== appearanceLoadRevision || !pack || pack.id !== id) return null
  appearanceCache.set(id, pack)
  return pack
}

const customBackgroundPath = ref('')
const customBackgroundUrl = ref('')
const customBackgroundLoadFailed = ref(false)
const customSurfaceOpacity = ref(1)
const customSurfaceOpacityPreview = ref<number | null>(null)
const displayedCustomSurfaceOpacity = computed(
  () => customSurfaceOpacityPreview.value ?? customSurfaceOpacity.value
)
const isDark = ref(false)
const ptilopsis = computed(() =>
  activeAppearance.value?.id === 'builtin:ptilopsis'
    ? ptilopsisColors[isDark.value ? 'dark' : 'light']
    : undefined
)

const logger = window.electronAPI.getLogger('主题')
const applyAppearanceBackground = createAppearanceBackgroundApplier({ logger })
let appearanceListenerInitialized = false
let themeConfigListenerInitialized = false
let themeRevision = 0
let configRevision = 0
let appearanceLoadRevision = 0
let customBackgroundRevision = 0
let customSurfaceRevision = 0
let themeChangeQueue: Promise<void> = Promise.resolve()
let themeTransitionTimer: ReturnType<typeof setTimeout> | undefined
const THEME_TRANSITION_DURATION_MS = 220
const LINK_CONTRAST_STEPS = 1000

// 连续操作按顺序完成状态变更和持久化，失败回退后再处理下一项设置。
const queueThemeChange = (change: () => Promise<void>): Promise<void> => {
  const pending = themeChangeQueue.then(change)
  themeChangeQueue = pending.catch(() => undefined)
  return pending
}
type ThemeSnapshot = {
  themeMode: ThemeMode
  themeColor: ThemeColor
  appearanceId: string | null
}

let persistedThemeSnapshot: ThemeSnapshot = {
  themeMode: 'system',
  themeColor: 'blue',
  appearanceId: null,
}

// 更新主题
const updateTheme = () => {
  const shouldBeDark = (activeAppearance.value?.mode ?? preferredMode.value) === 'dark'

  // 首次挂载前只恢复主题；后续明暗切换才启用颜色过渡。
  if (resolvedAntTokens.value && isDark.value !== shouldBeDark) {
    clearTimeout(themeTransitionTimer)
    document.documentElement.classList.add('theme-transition')
    themeTransitionTimer = setTimeout(() => {
      document.documentElement.classList.remove('theme-transition')
    }, THEME_TRANSITION_DURATION_MS + 80)
  }
  isDark.value = shouldBeDark

  // 更新HTML类名
  if (shouldBeDark) {
    document.documentElement.classList.add('dark')
  } else {
    document.documentElement.classList.remove('dark')
  }

  // 更新CSS变量
  updateCSSVariables()
}

const commitPersistedThemeSnapshot = () => {
  persistedThemeSnapshot = {
    themeMode: themeMode.value,
    themeColor: themeColor.value,
    appearanceId: appearanceId.value,
  }
}

const setPersistedThemeSnapshot = (snapshot: ThemeSnapshot) => {
  persistedThemeSnapshot = { ...snapshot }
}

const restorePersistedThemeSnapshot = () => {
  themeMode.value = persistedThemeSnapshot.themeMode
  themeColor.value = persistedThemeSnapshot.themeColor
  appearanceId.value = persistedThemeSnapshot.appearanceId
  persistedAppearance.value = persistedThemeSnapshot.appearanceId
    ? (appearanceCache.get(persistedThemeSnapshot.appearanceId) ?? null)
    : null
  updateTheme()
}

const clearTryOnState = () => {
  tryOnAppearance.value = null
  tryOnComparing.value = false
}

// 更新CSS变量
const updateCSSVariables = () => {
  const root = document.documentElement
  root.classList.toggle('appearance-custom', Boolean(activeAppearance.value))
  root.classList.toggle('appearance-ptilopsis', Boolean(ptilopsis.value))
  if (ptilopsis.value) {
    root.style.setProperty('--app-on-primary', ptilopsis.value.onPrimary)
  } else {
    root.style.removeProperty('--app-on-primary')
  }
  const backgroundSource =
    activeAppearance.value?.backgroundUrl ?? (customBackgroundUrl.value || undefined)
  const surfaceOpacity =
    getAppearanceSurfaceOpacity(activeAppearance.value) ??
    (backgroundSource ? clampCustomSurfaceOpacity(displayedCustomSurfaceOpacity.value) : undefined)
  if (surfaceOpacity !== undefined) {
    root.classList.add('appearance-background-custom')
  } else {
    root.classList.remove('appearance-background-custom')
  }
  // 素材和开关独立于 token bridge，清除外观时立即恢复，不依赖下一次组件渲染。
  // 背景只在图片真的变了时才写，避免每次换主题色都重新解码。
  applyAppearanceBackground(root.style, backgroundSource)
  root.style.setProperty(
    '--app-appearance-background-opacity',
    String(activeAppearance.value?.background?.opacity ?? 1)
  )
  root.style.setProperty(
    '--app-appearance-background-position',
    activeAppearance.value?.background?.position ??
      (customBackgroundUrl.value ? 'center' : 'right bottom')
  )
  root.style.setProperty(
    '--app-appearance-background-size',
    activeAppearance.value?.background?.size ?? 'cover'
  )
  // 仅覆盖页面大标题；未设置时保留各页原有的渐变或文字色。
  const pageTitleColor = activeAppearance.value?.tokens.colorPageTitle
  if (pageTitleColor) {
    root.style.setProperty('--app-page-title-color', pageTitleColor)
  } else {
    root.style.removeProperty('--app-page-title-color')
  }
  // 第二主题色：外观包指定了就用它，没指定时回到样式里的默认推导（主题色往正文色靠一半）。
  const secondaryColor = activeAppearance.value?.tokens.colorSecondary
  if (secondaryColor) {
    root.style.setProperty('--app-theme-secondary-color', secondaryColor)
  } else {
    root.style.removeProperty('--app-theme-secondary-color')
  }
  // 页头放在表面上时的标题色：显式的第二主题色优先，其次是旧包自己设的标题色；
  // 两者都没有时不写，样式里回落到推导出的第二主题色。
  const headerTitleColor = secondaryColor ?? pageTitleColor
  if (headerTitleColor) {
    root.style.setProperty('--app-page-header-title-color', headerTitleColor)
  } else {
    root.style.removeProperty('--app-page-header-title-color')
  }
  if (!resolvedAntTokens.value) return
  const customTokens = activeAppearance.value?.tokens
  const primaryColor = customTokens?.colorPrimary ?? themeColors[themeColor.value]
  // 由 ConfigProvider 内的 ThemeTokenBridge 传入最终 token，包含包内的 alias overrides。
  const antTokens = resolvedAntTokens.value

  // 基础背景（用于估算混合）
  const baseLightBg = '#ffffff'
  const baseDarkBg = '#141414'
  const baseMenuBg = isDark.value ? baseDarkBg : baseLightBg

  // 侧栏与卡片同属表面层，不跟随主题色：只保留"画布 / 表面"两级明度，
  // 避免侧栏被染成既不是画布也不是卡片的第三种灰阶。
  const siderBg = antTokens.colorBgContainer
  const siderBorder = antTokens.colorBorderSecondary

  // 基础文字候选色
  const candidateTextLight = 'rgba(255,255,255,0.88)'
  const candidateTextDark = 'rgba(0,0,0,0.88)'

  // 选菜单文字颜色：对 siderBg 计算对比度，优先满足 >=4.5
  const menuTextColor = pickAccessibleColor(candidateTextDark, candidateTextLight, siderBg)
  const iconColor = menuTextColor

  // ===== AntD token 变量 =====
  // 与 ConfigProvider 使用同一套 seed 和算法，避免 CSS 变量与组件主题分叉。
  root.style.setProperty('--ant-color-primary', antTokens.colorPrimary)
  root.style.setProperty('--ant-color-primary-hover', antTokens.colorPrimaryHover)
  root.style.setProperty('--ant-color-primary-active', antTokens.colorPrimaryActive)
  root.style.setProperty('--ant-color-primary-bg', antTokens.colorPrimaryBg)
  root.style.setProperty('--ant-color-primary-bg-hover', antTokens.colorPrimaryBgHover)
  root.style.setProperty('--ant-color-primary-border', antTokens.colorPrimaryBorder)
  root.style.setProperty('--ant-color-link', antTokens.colorLink)

  root.style.setProperty('--ant-color-text', antTokens.colorText)
  root.style.setProperty('--ant-color-text-secondary', antTokens.colorTextSecondary)
  root.style.setProperty('--ant-color-text-tertiary', antTokens.colorTextTertiary)
  root.style.setProperty('--ant-color-text-quaternary', antTokens.colorTextQuaternary)
  root.style.setProperty('--ant-color-text-heading', antTokens.colorTextHeading)
  root.style.setProperty('--ant-color-text-description', antTokens.colorTextDescription)
  root.style.setProperty('--ant-color-text-placeholder', antTokens.colorTextPlaceholder)
  root.style.setProperty('--ant-color-text-disabled', antTokens.colorTextDisabled)
  root.style.setProperty('--ant-color-text-light-solid', antTokens.colorTextLightSolid)

  root.style.setProperty('--ant-color-bg-container', antTokens.colorBgContainer)
  root.style.setProperty('--ant-color-bg-layout', antTokens.colorBgLayout)
  root.style.setProperty('--ant-color-bg-elevated', antTokens.colorBgElevated)
  root.style.setProperty('--ant-box-shadow-secondary', antTokens.boxShadowSecondary)
  root.style.setProperty('--ant-box-shadow-tertiary', antTokens.boxShadowTertiary)
  root.style.setProperty('--ant-color-border', antTokens.colorBorder)
  root.style.setProperty('--ant-color-border-secondary', antTokens.colorBorderSecondary)
  root.style.setProperty('--ant-border-radius', `${antTokens.borderRadius}px`)
  root.style.setProperty('--ant-border-radius-sm', `${antTokens.borderRadiusSM}px`)
  root.style.setProperty('--ant-border-radius-lg', `${antTokens.borderRadiusLG}px`)
  root.style.setProperty('--ant-color-bg-container-disabled', antTokens.colorBgContainerDisabled)
  root.style.setProperty('--ant-color-bg-mask', antTokens.colorBgMask)
  root.style.setProperty('--ant-color-split', antTokens.colorSplit)
  root.style.setProperty('--ant-border-color-split', antTokens.colorSplit)
  const surfaceBg = createAppearanceSurfaceColor(antTokens.colorBgContainer, surfaceOpacity)
  const elevatedSurfaceBg = createAppearanceSurfaceColor(antTokens.colorBgElevated, surfaceOpacity)
  root.style.setProperty('--app-appearance-surface-bg', surfaceBg)
  root.style.setProperty('--app-appearance-elevated-surface-bg', elevatedSurfaceBg)
  root.style.setProperty('--app-background-card-bg', surfaceBg)
  root.style.setProperty('--app-background-card-elevated-bg', elevatedSurfaceBg)
  root.style.setProperty(
    '--ant-font-family-code',
    'ui-monospace, SFMono-Regular, Consolas, monospace'
  )
  root.style.setProperty('--font-monospace', 'ui-monospace, SFMono-Regular, Consolas, monospace')

  root.style.setProperty('--ant-color-fill', antTokens.colorFill)
  root.style.setProperty('--ant-color-fill-secondary', antTokens.colorFillSecondary)
  root.style.setProperty('--ant-color-fill-tertiary', antTokens.colorFillTertiary)
  root.style.setProperty('--ant-color-fill-quaternary', antTokens.colorFillQuaternary)

  root.style.setProperty('--ant-color-error', antTokens.colorError)
  root.style.setProperty('--ant-error-color', antTokens.colorError)
  root.style.setProperty('--ant-color-error-bg', antTokens.colorErrorBg)
  root.style.setProperty('--ant-color-error-bg-hover', antTokens.colorErrorBgHover)
  root.style.setProperty('--ant-color-error-border', antTokens.colorErrorBorder)
  root.style.setProperty('--ant-color-success', antTokens.colorSuccess)
  root.style.setProperty('--ant-color-success-bg', antTokens.colorSuccessBg)
  root.style.setProperty('--ant-color-success-bg-hover', antTokens.colorSuccessBgHover)
  root.style.setProperty('--ant-color-success-border', antTokens.colorSuccessBorder)
  root.style.setProperty('--ant-color-warning', antTokens.colorWarning)
  root.style.setProperty('--ant-color-warning-text', antTokens.colorWarningText)
  root.style.setProperty('--ant-color-warning-bg', antTokens.colorWarningBg)
  root.style.setProperty('--ant-color-warning-bg-hover', antTokens.colorWarningBgHover)
  root.style.setProperty('--ant-color-warning-border', antTokens.colorWarningBorder)

  root.style.setProperty('--ant-color-info', antTokens.colorInfo)
  root.style.setProperty('--ant-color-info-hover', antTokens.colorInfoHover)
  root.style.setProperty('--ant-color-info-bg', antTokens.colorInfoBg)

  // ===== 自定义菜单配色 =====
  // 动态 Alpha：根据主色亮度调整透明度以保持区分度
  const lumPrim = getLuminance(primaryColor)
  const hoverAlphaBase = isDark.value ? 0.22 : 0.14
  const selectedAlphaBase = isDark.value ? 0.38 : 0.26
  const hoverAlpha = clamp01(
    hoverAlphaBase + (isDark.value ? (lumPrim > 0.65 ? -0.04 : 0) : lumPrim < 0.3 ? 0.04 : 0)
  )
  const selectedAlpha = clamp01(
    selectedAlphaBase + (isDark.value ? (lumPrim > 0.65 ? -0.05 : 0) : lumPrim < 0.3 ? 0.05 : 0)
  )

  // 估算最终选中背景（混合算实际颜色用于对比度计算）
  const estimatedSelectedBg = blendColors(baseMenuBg, primaryColor, selectedAlpha)
  const selectedTextColor = pickAccessibleColor(
    'rgba(0,0,0,0.90)',
    'rgba(255,255,255,0.92)',
    estimatedSelectedBg
  )
  const hoverTextColor = menuTextColor

  root.style.setProperty('--app-sider-bg', siderBg)
  root.style.setProperty('--app-sider-border-color', siderBorder)
  root.style.setProperty('--app-menu-text-color', menuTextColor)
  root.style.setProperty('--app-menu-icon-color', iconColor)
  root.style.setProperty('--app-menu-item-hover-text-color', hoverTextColor)
  root.style.setProperty('--app-menu-item-selected-text-color', selectedTextColor)

  // 背景同时提供 rgba 与 hex alpha（兼容处理）
  const hoverRgba = hexToRgba(primaryColor, hoverAlpha)
  const selectedRgba = hexToRgba(primaryColor, selectedAlpha)
  root.style.setProperty('--app-menu-item-hover-bg', hoverRgba)
  root.style.setProperty('--app-menu-item-hover-bg-hex', addAlpha(primaryColor, hoverAlpha))
  root.style.setProperty('--app-menu-item-selected-bg', selectedRgba)
  root.style.setProperty('--app-menu-item-selected-bg-hex', addAlpha(primaryColor, selectedAlpha))

  // ===== 四层冷石墨中性表面与语义派生令牌 =====
  root.style.setProperty(
    '--app-surface-canvas',
    customTokens?.colorBgLayout ?? (isDark.value ? '#0f1116' : '#eef1f6')
  )
  root.style.setProperty(
    '--app-surface-chrome',
    customTokens?.colorBgContainer ?? (isDark.value ? '#161921' : '#ffffff')
  )
  root.style.setProperty(
    '--app-surface-panel',
    customTokens?.colorBgContainer ?? (isDark.value ? '#1a1e28' : '#ffffff')
  )
  root.style.setProperty(
    '--app-surface-elevated',
    customTokens?.colorBgElevated ?? (isDark.value ? '#222735' : '#f6f8fb')
  )
  root.style.setProperty(
    '--app-surface-popover',
    customTokens?.colorBgElevated ?? (isDark.value ? '#1d222e' : '#ffffff')
  )
  root.style.setProperty('--app-surface-log', isDark.value ? '#12151c' : '#f7f8fa')
  root.style.setProperty(
    '--app-primary-soft',
    hexToRgba(primaryColor, isDark.value ? 0.17 : 0.11)
  )
  root.style.setProperty(
    '--app-primary-soft-hover',
    hexToRgba(primaryColor, isDark.value ? 0.24 : 0.17)
  )
  root.style.setProperty(
    '--app-primary-border',
    hexToRgba(primaryColor, isDark.value ? 0.38 : 0.32)
  )
  // 暗色模式下将强调文字适度提亮并与白混合，保证 13 套主题色（含深紫、深蓝）在深色胶囊内达到 WCAG AA
  root.style.setProperty(
    '--app-primary-text',
    isDark.value
      ? `color-mix(in srgb, ${antTokens.colorPrimaryHover} 72%, #ffffff)`
      : antTokens.colorPrimaryActive
  )
}

// ===== 颜色辅助函数 =====
const addAlpha = (hex: string, alpha: number) => {
  const a = alpha > 1 ? alpha / 100 : alpha
  const clamped = Math.min(1, Math.max(0, a))
  const alphaHex = Math.round(clamped * 255)
    .toString(16)
    .padStart(2, '0')
  return `${hex}${alphaHex}`
}

const blendColors = (color1: string, color2: string, ratio: number) => {
  const r1 = hexToRgb(color1)
  const r2 = hexToRgb(color2)
  if (!r1 || !r2) return color1
  const r = Math.round(r1.r * (1 - ratio) + r2.r * ratio)
  const g = Math.round(r1.g * (1 - ratio) + r2.g * ratio)
  const b = Math.round(r1.b * (1 - ratio) + r2.b * ratio)
  return rgbToHex(r, g, b)
}

const getLuminance = (hex: string) => {
  const rgb = hexToRgb(hex)
  if (!rgb) return 0
  const transform = (v: number) => {
    const srgb = v / 255
    return srgb <= 0.03928 ? srgb / 12.92 : Math.pow((srgb + 0.055) / 1.055, 2.4)
  }
  const r = transform(rgb.r)
  const g = transform(rgb.g)
  const b = transform(rgb.b)
  return 0.2126 * r + 0.7152 * g + 0.0722 * b
}

// ===== 新增/改进的颜色工具 =====
const clamp01 = (v: number) => Math.min(1, Math.max(0, v))

const hexToRgb = (hex: string) => {
  const result = /^#?([a-f\d]{2})([a-f\d]{2})([a-f\d]{2})$/i.exec(hex)
  return result
    ? {
        r: parseInt(result[1], 16),
        g: parseInt(result[2], 16),
        b: parseInt(result[3], 16),
      }
    : null
}

const rgbToHex = (r: number, g: number, b: number) => {
  return '#' + ((1 << 24) + (r << 16) + (g << 8) + b).toString(16).slice(1)
}

// 新增：hex -> rgba 字符串
const hexToRgba = (hex: string, alpha: number) => {
  const rgb = hexToRgb(hex)
  if (!rgb) return 'rgba(0,0,0,0)'
  const a = alpha > 1 ? alpha / 100 : alpha
  return `rgba(${rgb.r},${rgb.g},${rgb.b},${clamp01(a)})`
}

// HSL 转换（感知更平滑）
const rgbToHsl = (r: number, g: number, b: number) => {
  r /= 255
  g /= 255
  b /= 255
  const max = Math.max(r, g, b),
    min = Math.min(r, g, b)
  let h = 0,
    s = 0
  const l = (max + min) / 2
  const d = max - min
  if (d !== 0) {
    s = l > 0.5 ? d / (2 - max - min) : d / (max + min)
    switch (max) {
      case r:
        h = (g - b) / d + (g < b ? 6 : 0)
        break
      case g:
        h = (b - r) / d + 2
        break
      case b:
        h = (r - g) / d + 4
        break
    }
    h /= 6
  }
  return { h: h * 360, s, l }
}

const hslToRgb = (h: number, s: number, l: number) => {
  h /= 360
  if (s === 0) {
    const val = Math.round(l * 255)
    return { r: val, g: val, b: val }
  }
  const hue2rgb = (p: number, q: number, t: number) => {
    if (t < 0) t += 1
    if (t > 1) t -= 1
    if (t < 1 / 6) return p + (q - p) * 6 * t
    if (t < 1 / 2) return q
    if (t < 2 / 3) return p + (q - p) * (2 / 3 - t) * 6
    return p
  }
  const q = l < 0.5 ? l * (1 + s) : l + s - l * s
  const p = 2 * l - q
  const r = hue2rgb(p, q, h + 1 / 3)
  const g = hue2rgb(p, q, h)
  const b = hue2rgb(p, q, h - 1 / 3)
  return { r: Math.round(r * 255), g: Math.round(g * 255), b: Math.round(b * 255) }
}

const hslAdjust = (hex: string, dl: number) => {
  const rgb = hexToRgb(hex)
  if (!rgb) return hex
  const { h, s, l } = rgbToHsl(rgb.r, rgb.g, rgb.b)
  const nl = clamp01(l + dl)
  const nrgb = hslToRgb(h, s, nl)
  return rgbToHex(nrgb.r, nrgb.g, nrgb.b)
}

// 对比度 (WCAG)
const contrastRatio = (hex1: string, hex2: string) => {
  const L1 = getLuminance(hex1)
  const L2 = getLuminance(hex2)
  const light = Math.max(L1, L2)
  const dark = Math.min(L1, L2)
  return (light + 0.05) / (dark + 0.05)
}

const rgbaExtractHex = (color: string) => {
  // 只支持 hex(#rrggbb) 直接返回；若 rgba 则忽略 alpha 并合成背景为黑假设
  if (color.startsWith('#') && color.length === 7) return color
  // 简化：返回黑或白占位
  return '#000000'
}

const pickAccessibleColor = (c1: string, c2: string, bg: string, minRatio = 4.5) => {
  const hexBg = rgbaExtractHex(bg)
  const hex1 = rgbaExtractHex(
    c1 === 'rgba(255,255,255,0.88)' ? '#ffffff' : c1.includes('255,255,255') ? '#ffffff' : '#000000'
  )
  const hex2 = rgbaExtractHex(
    c2 === 'rgba(255,255,255,0.88)' ? '#ffffff' : c2.includes('255,255,255') ? '#ffffff' : '#000000'
  )
  const r1 = contrastRatio(hex1, hexBg)
  const r2 = contrastRatio(hex2, hexBg)
  // 优先满足 >= minRatio；都满足取更高；否则取更高
  if (r1 >= minRatio && r2 >= minRatio) return r1 >= r2 ? c1 : c2
  if (r1 >= minRatio) return c1
  if (r2 >= minRatio) return c2
  return r1 >= r2 ? c1 : c2
}

// 监听系统主题变化
const handleSystemThemeChange = () => {
  systemDark.value = mediaQuery.matches
  if (themeMode.value === 'system') {
    updateTheme()
    void loadCustomBackgroundIfNeeded()
  }
}
mediaQuery.addEventListener('change', handleSystemThemeChange)

// 监听主题模式和颜色变化
watch(
  [activeAppearance, cursorSizePx],
  ([appearance, size]) => {
    const root = document.documentElement
    root.classList.toggle(
      'appearance-cursor-custom',
      Boolean(Object.keys(appearance?.cursors ?? {}).length)
    )
    applyAppearanceCursor(root.style, appearance?.cursorUrls, appearance?.cursors, size)
  },
  { immediate: true }
)

watch(themeMode, updateTheme, { immediate: true })
watch(themeColor, updateTheme)

// Ant Design 主题配置
function getThemeConfig() {
  const algorithm = isDark.value ? theme.darkAlgorithm : theme.defaultAlgorithm
  const primaryColor = activeAppearance.value?.tokens.colorPrimary ?? themeColors[themeColor.value]
  const token = {
    colorPrimary: primaryColor,
    ...ptilopsis.value?.tokens,
    // 四层冷石墨中性表面阶梯（未启用自定义外观包时应用，避免覆盖主题商店配色）
    ...(!isDark.value
      ? {
          colorBgLayout: '#eef1f6',
          colorBgContainer: '#ffffff',
          colorBgElevated: '#ffffff',
          colorBorderSecondary: '#e5e9f0',
          borderRadius: 8,
          borderRadiusLG: 12,
        }
      : {
          colorBgLayout: '#0f1116',
          colorBgContainer: '#1a1e28',
          colorBgElevated: '#1d222e',
          colorBorder: 'rgba(255, 255, 255, 0.14)',
          colorBorderSecondary: 'rgba(255, 255, 255, 0.09)',
          borderRadius: 8,
          borderRadiusLG: 12,
        }),
    ...(activeAppearance.value?.tokens.colorBgLayout
      ? { colorBgLayout: activeAppearance.value.tokens.colorBgLayout }
      : {}),
    ...(activeAppearance.value?.tokens.colorBgContainer
      ? { colorBgContainer: activeAppearance.value.tokens.colorBgContainer }
      : {}),
    ...(activeAppearance.value?.tokens.colorBgElevated
      ? { colorBgElevated: activeAppearance.value.tokens.colorBgElevated }
      : {}),
    ...(activeAppearance.value?.tokens.colorText
      ? { colorText: activeAppearance.value.tokens.colorText }
      : {}),
    ...(activeAppearance.value?.tokens.colorTextSecondary
      ? { colorTextSecondary: activeAppearance.value.tokens.colorTextSecondary }
      : {}),
    ...(activeAppearance.value?.tokens.colorBorder
      ? { colorBorder: activeAppearance.value.tokens.colorBorder }
      : {}),
    ...(activeAppearance.value?.tokens.colorBorderSecondary
      ? { colorBorderSecondary: activeAppearance.value.tokens.colorBorderSecondary }
      : {}),
    ...(activeAppearance.value?.tokens.borderRadius !== undefined
      ? { borderRadius: activeAppearance.value.tokens.borderRadius }
      : {}),
  }
  const colorTokens = algorithm({ ...theme.defaultSeed, ...token })
  const linkBackground = token.colorBgContainer ?? colorTokens.colorBgContainer
  const linkBackgrounds = [
    token.colorBgLayout ?? colorTokens.colorBgLayout,
    linkBackground,
    token.colorBgElevated ?? colorTokens.colorBgElevated,
  ]
  const linkDirection =
    contrastRatio('#ffffff', linkBackground) > contrastRatio('#000000', linkBackground) ? 1 : -1
  const minimumLinkContrast = (color: string) =>
    Math.min(...linkBackgrounds.map(background => contrastRatio(color, background)))
  // 三种链接状态分别微调亮度，保持主题色相并兼顾页面、卡片与浮层表面。
  const [linkColor, linkHover, linkActive] = [
    primaryColor,
    colorTokens.colorPrimaryHover,
    colorTokens.colorPrimaryActive,
  ].map(initialColor => {
    let color = initialColor
    let bestContrast = minimumLinkContrast(color)
    // 双向细步进寻找窄可行区；未找到共同解时保留最佳候选，避免退化。
    for (let step = 1; bestContrast < 4.5 && step <= LINK_CONTRAST_STEPS; step++) {
      for (const direction of [linkDirection, -linkDirection]) {
        const candidate = hslAdjust(initialColor, (step / LINK_CONTRAST_STEPS) * direction)
        const candidateContrast = minimumLinkContrast(candidate)
        if (candidateContrast > bestContrast) {
          color = candidate
          bestContrast = candidateContrast
        }
      }
    }
    return color
  })
  // 静止态保留主题色相，对比不足时才调整明度。
  const sliderBackground = token.colorBgContainer ?? colorTokens.colorBgContainer
  let sliderColor = colorTokens.colorPrimary
  const sliderDirection =
    contrastRatio('#ffffff', sliderBackground) > contrastRatio('#000000', sliderBackground) ? 1 : -1
  for (let step = 1; contrastRatio(sliderColor, sliderBackground) < 3 && step <= 100; step++) {
    sliderColor = hslAdjust(colorTokens.colorPrimary, (step / 100) * sliderDirection)
  }
  return {
    algorithm,
    token: {
      ...token,
      colorLink: linkColor,
      colorLinkHover: linkHover,
      colorLinkActive: linkActive,
    },
    components: {
      ...(ptilopsis.value && {
        Radio: {
          colorWhite: ptilopsis.value.onPrimary,
          colorTextLightSolid: ptilopsis.value.onPrimary,
        },
        Checkbox: { colorWhite: ptilopsis.value.onPrimary },
      }),
      Slider: {
        colorPrimaryBorder: sliderColor,
        colorPrimaryBorderHover: sliderColor,
        colorPrimary: sliderColor,
        colorFillTertiary: colorTokens.colorTextQuaternary,
        colorFillSecondary: colorTokens.colorTextTertiary,
      },
      Segmented: {
        colorBgElevated: ptilopsis.value ? colorTokens.colorPrimary : colorTokens.colorPrimaryBg,
        ...(ptilopsis.value && { colorTextLabel: token.colorTextSecondary }),
        boxShadow: 'none',
      },
      InputNumber: {
        // 步进按钮（▲▼）常驻显示：antd 默认悬停才出现，快速连续调整不直观
        handleVisible: true as const,
      },
    },
  }
}

const antdTheme = computed(getThemeConfig)

const readCustomBackground = async (path: string, revision: number): Promise<void> => {
  if (revision === customBackgroundRevision) customBackgroundLoadFailed.value = false
  try {
    const { base64 } = await window.electronAPI.readFileBase64(path, CUSTOM_BACKGROUND_MAX_BYTES)
    if (revision !== customBackgroundRevision) return
    customBackgroundUrl.value = createCustomBackgroundDataUrl(base64, path) ?? ''
    customBackgroundLoadFailed.value = !customBackgroundUrl.value
    if (!customBackgroundUrl.value) {
      logger.warn(`自定义背景无法加载，已按无背景处理: ${path}`)
    }
    updateTheme()
  } catch (error) {
    if (revision !== customBackgroundRevision) return
    customBackgroundUrl.value = ''
    customBackgroundLoadFailed.value = true
    updateTheme()
    logger.warn(`读取自定义背景失败: ${error instanceof Error ? error.message : String(error)}`)
  }
}

const loadCustomBackgroundIfNeeded = async (): Promise<void> => {
  if (
    !customBackgroundPath.value ||
    customBackgroundUrl.value ||
    activeAppearance.value?.backgroundUrl
  ) {
    return
  }
  const revision = ++customBackgroundRevision
  await readCustomBackground(customBackgroundPath.value, revision)
}

export function useTheme() {
  const resetTheme = (): Promise<void> =>
    observePreference('theme', 'auto', () =>
      queueThemeChange(async () => {
        const revision = ++themeRevision
        const savedConfigRevision = configRevision
        const defaults: ThemeSnapshot = {
          themeMode: 'system',
          themeColor: 'blue',
          appearanceId: null,
        }
        themeMode.value = defaults.themeMode
        themeColor.value = defaults.themeColor
        appearanceId.value = null
        persistedAppearance.value = null
        clearTryOnState()
        updateTheme()
        try {
          await saveConfig(defaults)
          if (configRevision === savedConfigRevision) setPersistedThemeSnapshot(defaults)
        } catch (error) {
          if (revision === themeRevision) restorePersistedThemeSnapshot()
          logger.error(`重置主题失败: ${error instanceof Error ? error.message : String(error)}`)
          throw error
        }
      })
    )

  const setThemeMode = (mode: ThemeMode): Promise<void> =>
    observePreference('theme', mode === 'system' ? 'auto' : mode, () =>
      queueThemeChange(async () => {
        const revision = ++themeRevision
        const savedConfigRevision = configRevision
        const pack = persistedAppearance.value
        if (pack && !supportsBothModes(pack)) return
        themeMode.value = mode
        clearTryOnState()
        updateTheme()
        await loadCustomBackgroundIfNeeded()
        try {
          await saveConfig({ themeMode: mode })
          if (configRevision === savedConfigRevision) {
            setPersistedThemeSnapshot({
              ...persistedThemeSnapshot,
              themeMode: mode,
            })
          }
        } catch (error) {
          if (revision === themeRevision) restorePersistedThemeSnapshot()
          logger.error(
            `保存主题模式失败: ${error instanceof Error ? error.message : String(error)}`
          )
          throw error
        }
      })
    )

  const setThemeColor = (color: ThemeColor): Promise<void> =>
    observePreference('theme', 'custom', () =>
      queueThemeChange(async () => {
        const revision = ++themeRevision
        const savedConfigRevision = configRevision
        themeColor.value = color
        updateTheme()
        try {
          await saveConfig({ themeColor: color })
          if (configRevision === savedConfigRevision) {
            setPersistedThemeSnapshot({ ...persistedThemeSnapshot, themeColor: color })
          }
        } catch (error) {
          if (revision === themeRevision) restorePersistedThemeSnapshot()
          logger.error(`保存主题色失败: ${error instanceof Error ? error.message : String(error)}`)
          throw error
        }
      })
    )

  const loadAppearances = async (): Promise<void> => {
    const loadRevision = ++appearanceLoadRevision
    try {
      const list = (await window.electronAPI.listAppearances?.()) ?? []
      if (loadRevision !== appearanceLoadRevision) return
      appearances.value = list
      // 包变更可能是同一 ID 覆盖安装，旧的图片不能跨刷新复用。
      appearanceCache.clear()
    } catch (error) {
      if (loadRevision !== appearanceLoadRevision) return
      logger.warn(`读取外观列表失败: ${error instanceof Error ? error.message : String(error)}`)
    }
    await restoreSelectedAppearance(loadRevision)
  }

  const restoreSelectedAppearance = async (loadRevision: number): Promise<void> => {
    const expectedId = appearanceId.value
    if (expectedId) {
      let loaded: InstalledAppearance | null
      try {
        loaded = await loadAppearance(expectedId)
      } catch (error) {
        // IPC 暂时失败不能作为删除已保存选择的依据。
        if (loadRevision !== appearanceLoadRevision || appearanceId.value !== expectedId) return
        logger.warn(`读取外观包失败: ${error instanceof Error ? error.message : String(error)}`)
        persistedAppearance.value = null
        updateTheme()
        await loadCustomBackgroundIfNeeded()
        return
      }
      if (loadRevision !== appearanceLoadRevision || appearanceId.value !== expectedId) return
      if (!loaded) {
        const savedThemeRevision = themeRevision
        persistedAppearance.value = null
        updateTheme()
        const savedConfigRevision = configRevision
        try {
          const result = await window.electronAPI.clearInvalidAppearance?.(expectedId)
          if (result?.success && result.appearanceId !== undefined) {
            const currentAppearance = result.appearanceId
              ? await loadAppearance(result.appearanceId)
              : null
            if (
              loadRevision !== appearanceLoadRevision ||
              themeRevision !== savedThemeRevision ||
              appearanceId.value !== expectedId
            ) {
              return
            }
            appearanceId.value = result.appearanceId
            persistedAppearance.value = currentAppearance ?? null
            if (configRevision === savedConfigRevision) {
              setPersistedThemeSnapshot({
                ...persistedThemeSnapshot,
                appearanceId: result.appearanceId,
              })
            }
          }
        } catch (error) {
          logger.warn(
            `清理失效外观配置失败: ${error instanceof Error ? error.message : String(error)}`
          )
        }
      } else {
        persistedAppearance.value = loaded
      }
    } else {
      // 跨窗口切回内置模式时必须清掉此前缓存的外观，否则 isDark 和 CSS 仍沿用旧包。
      persistedAppearance.value = null
    }
    updateTheme()
    await loadCustomBackgroundIfNeeded()
  }

  const setAppearance = (id: string | null): Promise<void> => {
    let applied = false
    return observeFeature(
      'appearance_package_finished',
      { package_kind: 'theme', action: 'enable' },
      () =>
        queueThemeChange(async () => {
          const revision = ++themeRevision
          const savedConfigRevision = configRevision
          if (!id) {
            persistedAppearance.value = null
            appearanceId.value = null
            clearTryOnState()
            updateTheme()
            await loadCustomBackgroundIfNeeded()
            try {
              await saveConfig({ appearanceId: null })
              applied = true
              if (configRevision === savedConfigRevision) {
                setPersistedThemeSnapshot({ ...persistedThemeSnapshot, appearanceId: null })
              }
            } catch (error) {
              if (revision === themeRevision) restorePersistedThemeSnapshot()
              logger.error(
                `保存默认外观失败: ${error instanceof Error ? error.message : String(error)}`
              )
              throw error
            }
            return
          }
          const appearance = await loadAppearance(id)
          if (revision !== themeRevision) return
          if (!appearance) throw new Error('外观不存在或已损坏')
          persistedAppearance.value = appearance
          appearanceId.value = appearance.id
          clearTryOnState()
          updateTheme()
          await loadCustomBackgroundIfNeeded()
          try {
            await saveConfig({ appearanceId: appearance.id })
            applied = true
            if (configRevision === savedConfigRevision) {
              setPersistedThemeSnapshot({ ...persistedThemeSnapshot, appearanceId: appearance.id })
            }
          } catch (error) {
            if (revision === themeRevision) restorePersistedThemeSnapshot()
            logger.error(
              `保存自定义外观失败: ${error instanceof Error ? error.message : String(error)}`
            )
            throw error
          }
        }),
      () => (applied ? 'success' : 'skipped')
    )
  }

  const setCustomBackground = (path: string, base64?: string): Promise<void> =>
    queueThemeChange(async () => {
      if (path && !hasCustomBackgroundExtension(path)) {
        throw new Error('自定义背景格式不受支持')
      }
      const nextUrl =
        path && base64 !== undefined ? (createCustomBackgroundDataUrl(base64, path) ?? '') : ''
      if (path && base64 !== undefined && !nextUrl) {
        throw new Error('自定义背景尺寸过大或图片无效')
      }

      const revision = ++customBackgroundRevision
      const previousPath = customBackgroundPath.value
      const previousUrl = customBackgroundUrl.value
      customBackgroundPath.value = path
      customBackgroundUrl.value = nextUrl
      customBackgroundLoadFailed.value = false
      if (path && !customBackgroundUrl.value) {
        logger.warn(`自定义背景格式不受支持，已按无背景处理: ${path}`)
      }
      updateTheme()
      if (path && base64 === undefined) {
        await readCustomBackground(path, revision)
      }

      try {
        await saveConfig({ customBackgroundPath: path })
      } catch (error) {
        if (revision === customBackgroundRevision) {
          customBackgroundPath.value = previousPath
          customBackgroundUrl.value = previousUrl
          updateTheme()
        }
        logger.error(
          `保存自定义背景失败: ${error instanceof Error ? error.message : String(error)}`
        )
        throw error
      }
    })

  const clearCustomBackground = (): Promise<void> => setCustomBackground('')

  const retryCustomBackground = async (): Promise<void> => {
    if (!customBackgroundPath.value || activeAppearance.value?.backgroundUrl) return
    const revision = ++customBackgroundRevision
    customBackgroundUrl.value = ''
    customBackgroundLoadFailed.value = false
    updateTheme()
    await readCustomBackground(customBackgroundPath.value, revision)
  }

  // 拖动只刷新本地外观；真正写入配置留给 afterChange，避免一次拖动产生大量 IPC。
  const previewCustomSurfaceOpacity = (value: number): void => {
    customSurfaceOpacityPreview.value = clampCustomSurfaceOpacity(value)
    updateTheme()
  }

  const setCustomSurfaceOpacity = (value: number): Promise<void> =>
    queueThemeChange(async () => {
      const revision = ++customSurfaceRevision
      const previousOpacity = customSurfaceOpacity.value
      customSurfaceOpacity.value = clampCustomSurfaceOpacity(value)
      customSurfaceOpacityPreview.value = null
      updateTheme()

      try {
        await saveConfig({ customSurfaceOpacity: customSurfaceOpacity.value })
      } catch (error) {
        if (revision === customSurfaceRevision) {
          customSurfaceOpacity.value = previousOpacity
          updateTheme()
        }
        logger.error(
          `保存界面透明度失败: ${error instanceof Error ? error.message : String(error)}`
        )
        throw error
      }
    })

  const upsertAppearance = (appearance: InstalledAppearance): void => {
    const { id, name } = appearance
    appearanceCache.set(id, appearance)
    const existingIndex = appearances.value.findIndex(item => item.id === id)
    if (existingIndex === -1) appearances.value.push({ id, name })
    else appearances.value[existingIndex] = { id, name }
  }

  const importAppearance = async (
    zipPath: string,
    replace = false
  ): Promise<import('@/core/appearance/appearance').AppearanceImportResult> => {
    const result = await window.electronAPI.importAppearance?.(zipPath, replace)
    if (!result) {
      return {
        success: false,
        code: 'UNSUPPORTED',
        error: '当前环境不支持导入外观包',
      }
    }
    if (result.success && result.appearance) upsertAppearance(result.appearance)
    return result
  }

  // 只交主进程里已校验的临时包句柄，路径和下载地址都不经过渲染进程。
  const installOnlineAppearance = async (
    token: string,
    replace = false
  ): Promise<OnlineAppearanceInstallResult> => {
    const result = await window.electronAPI.installOnlineAppearance?.(token, replace)
    if (!result) {
      return {
        success: false,
        code: 'UNSUPPORTED',
        error: '当前环境不支持在线外观',
      }
    }
    if (result.success && result.appearance) upsertAppearance(result.appearance)
    return result
  }

  const removeAppearance = async (
    id: string,
    expected?: MarketplaceRemovalTarget
  ): Promise<{ success: boolean; error?: string }> => {
    const result = await window.electronAPI.removeAppearance?.(id, expected)
    if (!result) return { success: false, error: '当前环境不支持移除外观包' }
    if (result.success) {
      appearanceCache.delete(id)
      appearances.value = appearances.value.filter(item => item.id !== id)
      // 主进程删除时同步清理当前选择；这里只刷新，不排入会覆盖新选择的 null 写入。
      await loadAppearances()
    }
    return result
  }

  const initAppearanceChangedListener = () => {
    if (appearanceListenerInitialized) return
    appearanceListenerInitialized = true
    const dispose = window.electronAPI.onAppearanceChanged?.(() => {
      void loadAppearances()
    })
    return dispose
  }

  const initThemeConfigListener = () => {
    if (themeConfigListenerInitialized) return
    themeConfigListenerInitialized = true
    window.electronAPI.onThemeConfigChanged?.(rawConfig => {
      if (rawConfig === null || typeof rawConfig !== 'object') return
      const config = rawConfig as Partial<FrontendConfig> & {
        customBackgroundUpdated?: boolean
        customSurfaceOpacityUpdated?: boolean
      }
      if (config.cursorSizePx !== undefined) {
        ++cursorSizeBroadcastRevision
        savedCursorSizePx = normalizeCursorSize(config.cursorSizePx)
        // 已落盘的尺寸可用于回滚，但不能覆盖本窗口尚未保存的预览。
        if (!cursorSizePending) cursorSizePx.value = savedCursorSizePx
        if (!('appearanceId' in config)) return
      }
      themeRevision += 1
      configRevision += 1
      if (
        config.themeMode === 'system' ||
        config.themeMode === 'light' ||
        config.themeMode === 'dark'
      ) {
        themeMode.value = config.themeMode
      }
      if (
        config.themeColor &&
        Object.prototype.hasOwnProperty.call(themeColors, config.themeColor)
      ) {
        themeColor.value = config.themeColor
      }
      appearanceId.value = typeof config.appearanceId === 'string' ? config.appearanceId : null
      const cached = appearanceId.value ? appearanceCache.get(appearanceId.value) : null
      if (config.customBackgroundPath !== undefined) {
        const nextPath =
          typeof config.customBackgroundPath === 'string' ? config.customBackgroundPath : ''
        if (nextPath !== customBackgroundPath.value || config.customBackgroundUpdated === true) {
          ++customBackgroundRevision
          customBackgroundPath.value = nextPath
          customBackgroundUrl.value = ''
        }
      }
      if (config.customSurfaceOpacity !== undefined) {
        if (config.customSurfaceOpacityUpdated === true) ++customSurfaceRevision
        customSurfaceOpacity.value = clampCustomSurfaceOpacity(config.customSurfaceOpacity)
      }
      commitPersistedThemeSnapshot()
      // 配置回声优先复用本窗口的完整外观，不把列表摘要当作已加载的资源。
      if (cached === undefined) {
        persistedAppearance.value = null
        void restoreSelectedAppearance(appearanceLoadRevision)
        return
      }
      persistedAppearance.value = cached
      updateTheme()
      if (!activeAppearance.value?.backgroundUrl) {
        void loadCustomBackgroundIfNeeded()
      }
    })
  }

  // 旧浏览器偏好由 getConfig 迁移；主题只从持久化配置恢复。
  const initTheme = async (preloadedConfig?: Partial<FrontendConfig>) => {
    initAppearanceChangedListener()
    initThemeConfigListener()
    const config = preloadedConfig ?? (await getConfig())
    savedCursorSizePx = normalizeCursorSize(config.cursorSizePx)
    cursorSizePx.value = savedCursorSizePx
    if (
      config.themeMode === 'system' ||
      config.themeMode === 'light' ||
      config.themeMode === 'dark'
    ) {
      themeMode.value = config.themeMode
    }
    if (config.themeColor && Object.prototype.hasOwnProperty.call(themeColors, config.themeColor)) {
      themeColor.value = config.themeColor
    }
    appearanceId.value = typeof config.appearanceId === 'string' ? config.appearanceId : null
    if (config.customBackgroundPath !== undefined) {
      customBackgroundPath.value =
        typeof config.customBackgroundPath === 'string' ? config.customBackgroundPath : ''
    }
    if (config.customSurfaceOpacity !== undefined) {
      customSurfaceOpacity.value = clampCustomSurfaceOpacity(config.customSurfaceOpacity)
    }
    commitPersistedThemeSnapshot()
    await loadAppearances()
    await loadCustomBackgroundIfNeeded()
  }

  // 内存态临时试穿：绝不写盘、绝不改 persistedAppearance，崩溃或重启自动回到原外观。
  const startAppearanceTryOn = (appearance: InstalledAppearance): void => {
    tryOnAppearance.value = appearance
    tryOnComparing.value = false
    updateTheme()
  }

  const setAppearanceTryOnCompare = (comparing: boolean): void => {
    if (!tryOnAppearance.value) return
    if (tryOnComparing.value === comparing) return
    tryOnComparing.value = comparing
    updateTheme()
  }

  const stopAppearanceTryOn = (): void => {
    if (!tryOnAppearance.value && !tryOnComparing.value) return
    clearTryOnState()
    updateTheme()
  }

  return {
    cursorSizePx: computed(() => cursorSizePx.value),
    previewCursorSize,
    themeMode: computed(() => themeMode.value),
    themeColor: computed(() => themeColor.value),
    isDark: computed(() => isDark.value),
    antdTheme,
    antTokens: computed(() => resolvedAntTokens.value),
    themeColors,
    appearances: computed(() => appearances.value),
    appearanceId: computed(() => appearanceId.value),
    activeAppearance: computed(() => activeAppearance.value),
    persistedAppearance: selectedAppearance,
    tryOnAppearance: computed(() => tryOnAppearance.value),
    tryOnComparing: computed(() => tryOnComparing.value),
    startAppearanceTryOn,
    setAppearanceTryOnCompare,
    stopAppearanceTryOn,
    customBackgroundPath: computed(() => customBackgroundPath.value),
    customBackgroundUrl: computed(() => customBackgroundUrl.value),
    customBackgroundLoadFailed: computed(() => customBackgroundLoadFailed.value),
    customSurfaceOpacity: computed(() => displayedCustomSurfaceOpacity.value),
    syncAntTokens: (tokens: AntTokens) => {
      resolvedAntTokens.value = tokens
      updateCSSVariables()
    },
    setThemeMode,
    setThemeColor,
    resetTheme,
    setAppearance,
    setCustomBackground,
    clearCustomBackground,
    retryCustomBackground,
    previewCustomSurfaceOpacity,
    setCustomSurfaceOpacity,
    loadAppearances,
    loadAppearance,
    importAppearance,
    installOnlineAppearance,
    removeAppearance,
    initAppearanceChangedListener,
    initTheme,
  }
}
