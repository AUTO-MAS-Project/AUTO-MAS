import { observePreference } from '@/utils/preferenceAnalytics'
import { observeFeature } from '@/utils/featureAnalytics'
import { computed, ref, shallowRef, watch } from 'vue'
import { theme } from 'ant-design-vue'
import { getConfig, saveConfig, type FrontendConfig } from '@/utils/config'
import { createAppearanceCursorApplier, normalizeCursorSize } from '@/components/appearanceCursor'
import { createAppearanceBackgroundApplier } from './appearanceBackground'
import { createAppearanceSurfaceColor, getAppearanceSurfaceOpacity } from './appearanceSurfaces'
import type { InstalledAppearance, OnlineAppearanceInstallResult } from '@/types/appearance'
import {
  clampCustomSurfaceOpacity,
  createCustomBackgroundDataUrl,
  CUSTOM_BACKGROUND_MAX_BYTES,
  hasCustomBackgroundExtension,
} from '@/utils/customBackground'

type AntTokens = ReturnType<typeof theme.useToken>['token']['value']
const resolvedAntTokens = shallowRef<AntTokens>()

export type ThemeMode = 'system' | 'light' | 'dark'
export type ThemeColor =
  | 'blue'
  | 'purple'
  | 'cyan'
  | 'green'
  | 'magenta'
  | 'pink'
  | 'red'
  | 'orange'
  | 'yellow'
  | 'volcano'
  | 'geekblue'
  | 'lime'
  | 'gold'

const themeMode = ref<ThemeMode>('system')
const themeColor = ref<ThemeColor>('blue')
const appearanceId = ref<string | null>(null)
const persistedAppearance = ref<InstalledAppearance | null>(null)
// 试穿沙盒纯内存态：绝不写入配置或磁盘，重启/崩溃自动回到 persistedAppearance。
const tryOnAppearance = ref<InstalledAppearance | null>(null)
const tryOnComparing = ref(false)
const activeAppearance = computed<InstalledAppearance | null>(() =>
  tryOnAppearance.value && !tryOnComparing.value ? tryOnAppearance.value : persistedAppearance.value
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

const appearances = ref<InstalledAppearance[]>([])
const customBackgroundPath = ref('')
const customBackgroundUrl = ref('')
const customBackgroundLoadFailed = ref(false)
const customSurfaceOpacity = ref(1)
const customSurfaceOpacityPreview = ref<number | null>(null)
const displayedCustomSurfaceOpacity = computed(
  () => customSurfaceOpacityPreview.value ?? customSurfaceOpacity.value
)
const isDark = ref(false)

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
// 实心主按钮压白字，逐级压暗主色直到白字达到 4.5:1。
const SOLID_PRIMARY_STEPS = 1000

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

// 预设主题色
const themeColors: Record<ThemeColor, string> = {
  blue: '#1677ff',
  purple: '#722ed1',
  cyan: '#13c2c2',
  green: '#52c41a',
  magenta: '#eb2f96',
  pink: '#eb2f96',
  red: '#ff4d4f',
  orange: '#fa8c16',
  yellow: '#fadb14',
  volcano: '#fa541c',
  geekblue: '#2f54eb',
  lime: '#a0d911',
  gold: '#faad14',
}

// 检测系统主题
const getSystemTheme = () => {
  return window.matchMedia('(prefers-color-scheme: dark)').matches
}

// 更新主题
const updateTheme = () => {
  let shouldBeDark: boolean

  if (activeAppearance.value) {
    shouldBeDark = activeAppearance.value.mode === 'dark'
  } else if (themeMode.value === 'system') {
    shouldBeDark = getSystemTheme()
  } else {
    shouldBeDark = themeMode.value === 'dark'
  }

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
    ? (appearances.value.find(item => item.id === persistedThemeSnapshot.appearanceId) ?? null)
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

// 实心主按钮铺主色并压白字：默认蓝 #1677ff 上白字只有 4.1:1，
// 逐级压暗到白字达到 4.5:1 为止，色相不变；悬停回到略亮色阶但不再掉到 4.5:1 以下，按下再压暗一档。
export const resolveSolidPrimary = (primary: string) => {
  // 从最浅的候选开始逐级压暗，取第一个达标的；步长小于取整精度时颜色不变，继续往下找。
  let base = primary
  // 本来就达标的主色保持原样，链接与描边仍用原色。
  if (contrastRatio('#ffffff', primary) < 4.5) {
    for (let step = 1; step <= SOLID_PRIMARY_STEPS; step++) {
      const candidate = hslAdjust(primary, -(step / SOLID_PRIMARY_STEPS) * 0.5)
      base = candidate
      if (contrastRatio('#ffffff', candidate) >= 4.5) break
    }
  }
  // 悬停优先提亮一档，但白字不得再次掉到 4.5:1 以下；
  // 没有提亮余量时（主色刚好压在阈值上）改为压暗一档，保证悬停仍有可见反馈。
  const lighter = hslAdjust(base, 0.04)
  const hover = contrastRatio('#ffffff', lighter) >= 4.5 ? lighter : hslAdjust(base, -0.04)
  // 按下比悬停再暗一档。
  return { base, hover, active: hslAdjust(base, -0.08) }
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
const mediaQuery = window.matchMedia('(prefers-color-scheme: dark)')
const handleSystemThemeChange = () => {
  if (themeMode.value === 'system' && !activeAppearance.value) updateTheme()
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
    // 中浅灰画布 + 纯白卡片：层次交给边线与阴影，页面底不再靠压暗撑出来；
    // 底色压到 #e9e9e9 时整块画布发灰，而侧栏又比画布更亮，导航反而成了最高平面。
    ...(!isDark.value
      ? {
          colorBgLayout: '#f4f4f5',
          colorBgContainer: '#ffffff',
          colorBgElevated: '#ffffff',
          // 发丝线默认 #f0f0f0 压在纯白卡片上几乎看不见，卡片内的行/列分隔会消失
          colorBorderSecondary: '#eeeef0',
        }
      : {}),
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
  // 实心主按钮单独压暗到白字可读；链接与描边仍用原主色。
  const solidPrimary = resolveSolidPrimary(colorTokens.colorPrimary)
  return {
    algorithm,
    token: {
      ...token,
      colorLink: linkColor,
      colorLinkHover: linkHover,
      colorLinkActive: linkActive,
    },
    components: {
      Button: {
        colorPrimary: solidPrimary.base,
        colorPrimaryHover: solidPrimary.hover,
        colorPrimaryActive: solidPrimary.active,
      },
      Slider: {
        colorPrimaryBorder: sliderColor,
        colorPrimaryBorderHover: sliderColor,
        colorPrimary: sliderColor,
        colorFillTertiary: colorTokens.colorTextQuaternary,
        colorFillSecondary: colorTokens.colorTextTertiary,
      },
      Segmented: {
        // 视图选中是低强调状态，与主操作按钮保持层级。
        colorBgElevated: colorTokens.colorPrimaryBg,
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
        themeMode.value = mode
        persistedAppearance.value = null
        appearanceId.value = null
        clearTryOnState()
        updateTheme()
        await loadCustomBackgroundIfNeeded()
        try {
          await saveConfig({ themeMode: mode, appearanceId: null })
          if (configRevision === savedConfigRevision) {
            setPersistedThemeSnapshot({
              ...persistedThemeSnapshot,
              themeMode: mode,
              appearanceId: null,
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
    let list: InstalledAppearance[] = []
    let listFailed = false
    try {
      list = (await window.electronAPI.listAppearances?.()) ?? []
    } catch (error) {
      listFailed = true
      logger.warn(
        `读取外观包失败，回落默认外观: ${error instanceof Error ? error.message : String(error)}`
      )
    }
    if (loadRevision !== appearanceLoadRevision) return
    appearances.value = list
    if (listFailed) {
      persistedAppearance.value = null
      updateTheme()
      await loadCustomBackgroundIfNeeded()
      return
    }
    if (appearanceId.value) {
      const loaded = appearances.value.find(item => item.id === appearanceId.value)
      if (!loaded) {
        const expectedId = appearanceId.value
        const savedThemeRevision = themeRevision
        persistedAppearance.value = null
        updateTheme()
        const savedConfigRevision = configRevision
        try {
          const result = await window.electronAPI.clearInvalidAppearance?.(expectedId)
          if (result?.success && result.appearanceId !== undefined) {
            const currentAppearance = result.appearanceId
              ? (appearances.value.find(item => item.id === result.appearanceId) ??
                (await window.electronAPI.getAppearance?.(result.appearanceId)))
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
          const appearance =
            appearances.value.find(item => item.id === id) ??
            (await window.electronAPI.getAppearance?.(id))
          if (!appearance) throw new Error('外观不存在或已损坏')
          if (revision !== themeRevision) return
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
    const existingIndex = appearances.value.findIndex(item => item.id === appearance.id)
    if (existingIndex === -1) appearances.value.push(appearance)
    else appearances.value[existingIndex] = appearance
  }

  const importAppearance = async (
    zipPath: string,
    replace = false
  ): Promise<import('@/types/appearance').AppearanceImportResult> => {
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

  const removeAppearance = async (id: string): Promise<{ success: boolean; error?: string }> => {
    const result = await window.electronAPI.removeAppearance?.(id)
    if (!result) return { success: false, error: '当前环境不支持移除外观包' }
    if (result.success) {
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
      const cached = appearanceId.value
        ? appearances.value.find(item => item.id === appearanceId.value)
        : null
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
      // 回声只换选择：缓存里有就直接用，全量重读留给 appearance-changed，
      // 否则每切一次主题色，每个窗口都要把所有包的素材经 IPC 重传一遍。
      if (cached === undefined) {
        persistedAppearance.value = null
        void loadAppearances()
        return
      }
      persistedAppearance.value = cached
      updateTheme()
      if (!cached?.backgroundUrl) {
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
    persistedAppearance: computed(() => persistedAppearance.value),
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
    importAppearance,
    installOnlineAppearance,
    removeAppearance,
    initAppearanceChangedListener,
    initTheme,
  }
}
