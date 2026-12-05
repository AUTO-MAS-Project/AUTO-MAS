import { beforeEach, describe, expect, it, vi } from 'vite-plus/test'

vi.mock('@/utils/config', () => ({ getConfig: vi.fn(), saveConfig: vi.fn() }))
vi.mock('@/utils/preferenceAnalytics', () => ({ observePreference: vi.fn() }))
vi.mock('@/utils/featureAnalytics', () => ({ observeFeature: vi.fn() }))

// useTheme 在模块顶层读取 window / document，这里给出最小替身，只为拿到纯函数。
const installDomStubs = () => {
  const root = {
    classList: { add: () => undefined, remove: () => undefined, toggle: () => undefined },
    style: {
      setProperty: () => undefined,
      getPropertyValue: () => '',
      removeProperty: () => undefined,
    },
  }
  ;(globalThis as unknown as Record<string, unknown>).document = {
    documentElement: root,
    createElement: () => ({ style: {} }),
    getElementsByTagName: () => [],
  }
  ;(globalThis as unknown as Record<string, unknown>).window = {
    matchMedia: () => ({
      matches: false,
      addEventListener: () => undefined,
      removeEventListener: () => undefined,
    }),
    electronAPI: {
      getLogger: () => ({ info: () => undefined, warn: () => undefined, error: () => undefined }),
    },
  }
}

// 独立实现的 WCAG 对比度，避免与被测实现共用同一段算法。
const channel = (value: number) => {
  const c = value / 255
  return c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4
}

const luminance = (hex: string) => {
  const [r, g, b] = [1, 3, 5].map(offset => Number.parseInt(hex.slice(offset, offset + 2), 16))
  return 0.2126 * channel(r) + 0.7152 * channel(g) + 0.0722 * channel(b)
}

const whiteContrast = (hex: string) => {
  const [lighter, darker] = [luminance('#ffffff'), luminance(hex)].sort((a, b) => b - a)
  return (lighter + 0.05) / (darker + 0.05)
}

// 与 useTheme 中 themeColors 的预设一致。
const presetPrimaries = [
  '#1677ff',
  '#722ed1',
  '#13c2c2',
  '#52c41a',
  '#eb2f96',
  '#ff4d4f',
  '#fa8c16',
  '#fadb14',
  '#fa541c',
  '#2f54eb',
  '#a0d911',
  '#faad14',
]

describe('resolveSolidPrimary', () => {
  beforeEach(() => {
    vi.resetModules()
    installDomStubs()
  })

  it('实心主按钮的默认、悬停、按下三态白字都达到 4.5:1', async () => {
    const { resolveSolidPrimary } = await import('./useTheme')
    for (const primary of presetPrimaries) {
      const { base, hover, active } = resolveSolidPrimary(primary)
      for (const [name, color] of Object.entries({ base, hover, active })) {
        expect(whiteContrast(color), `${primary} ${name} ${color}`).toBeGreaterThanOrEqual(4.5)
      }
    }
  })

  it('默认蓝从 4.1:1 压暗到可读，且不再继续压暗', async () => {
    const { resolveSolidPrimary } = await import('./useTheme')
    const { base } = resolveSolidPrimary('#1677ff')
    expect(whiteContrast('#1677ff')).toBeLessThan(4.5)
    expect(whiteContrast(base)).toBeGreaterThanOrEqual(4.5)
    expect(luminance(base)).toBeLessThan(luminance('#1677ff'))
  })

  it('本来就达标的主色保持原样，链接与描边不受影响', async () => {
    const { resolveSolidPrimary } = await import('./useTheme')
    expect(resolveSolidPrimary('#722ed1').base).toBe('#722ed1')
  })

  it('悬停与按下都有可见反馈，按下不比悬停更亮', async () => {
    const { resolveSolidPrimary } = await import('./useTheme')
    for (const primary of presetPrimaries) {
      const { base, hover, active } = resolveSolidPrimary(primary)
      expect(hover, `${primary} 悬停应与默认不同`).not.toBe(base)
      expect(luminance(active)).toBeLessThanOrEqual(luminance(hover))
    }
  })

  it('有余量时悬停提亮，没有余量时悬停改为压暗', async () => {
    const { resolveSolidPrimary } = await import('./useTheme')
    const roomy = resolveSolidPrimary('#722ed1')
    expect(luminance(roomy.hover)).toBeGreaterThan(luminance(roomy.base))
    const tight = resolveSolidPrimary('#1677ff')
    expect(luminance(tight.hover)).toBeLessThan(luminance(tight.base))
  })
})
