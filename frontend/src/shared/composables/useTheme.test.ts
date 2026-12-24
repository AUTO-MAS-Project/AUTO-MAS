// 在安装最小文档替身前以 Node 环境加载 Vue 和组件库。
import 'ant-design-vue'
import { expect, it, vi } from 'vite-plus/test'

vi.mock('@/shared/utils/config', () => ({ saveConfig: vi.fn(), getConfig: vi.fn() }))

it('明暗切换保留外观，系统变化不改配置，单模式和试穿不串用其他模式资源', async () => {
  const media = Object.assign(new EventTarget(), { matches: false })
  const style = new Map<string, string>()
  const light = { tokens: { colorPrimary: '#123456' }, backgroundUrl: 'light.webp' }
  const dark = { tokens: { colorPrimary: '#654321' } }
  const pack = {
    id: 'sample',
    name: 'Test',
    formatVersion: 2,
    mode: 'light',
    ...light,
    variants: { light, dark },
  }
  const fixed = { id: 'legacy', name: 'Old', formatVersion: 1, mode: 'light', ...light } as const
  const packs = [pack, fixed]
  const getAppearance = vi.fn(async (id: string) => packs.find(item => item.id === id) ?? null)
  let configChanged!: (config: { appearanceId: string | null }) => void
  vi.stubGlobal('window', {
    matchMedia: () => media,
    electronAPI: {
      getLogger: () => ({ warn: vi.fn(), error: vi.fn() }),
      listAppearances: async () => packs.map(({ id, name }) => ({ id, name })),
      getAppearance,
      onThemeConfigChanged: (listener: typeof configChanged) => {
        configChanged = listener
      },
    },
  })
  vi.stubGlobal('document', {
    documentElement: {
      style: {
        setProperty: style.set.bind(style),
        removeProperty: style.delete.bind(style),
        getPropertyValue: style.get.bind(style),
      },
      classList: { add: vi.fn(), remove: vi.fn(), toggle: vi.fn() },
    },
  })
  try {
    const { saveConfig } = await import('@/shared/utils/config')
    const { useTheme } = await import('./useTheme')
    const theme = useTheme()
    await theme.initTheme({ themeMode: 'system' })
    expect(theme.appearances.value).toHaveLength(2)
    expect(getAppearance).not.toHaveBeenCalled()
    await theme.initTheme({ themeMode: 'system', appearanceId: 'sample' })
    expect(getAppearance.mock.calls).toEqual([['sample']])
    expect(theme.activeAppearance.value?.backgroundUrl).toBe('light.webp')
    media.matches = true
    media.dispatchEvent(new Event('change'))
    expect(theme.isDark.value).toBe(true)
    expect(theme.activeAppearance.value?.tokens.colorPrimary).toBe('#654321')
    expect(style.get('--app-appearance-background-image')).toBe('none')
    expect(saveConfig).not.toHaveBeenCalled()
    theme.startAppearanceTryOn(fixed)
    expect(theme.isDark.value).toBe(false)
    theme.stopAppearanceTryOn()
    expect(theme.isDark.value).toBe(true)
    await theme.setThemeMode('light')
    expect(theme.activeAppearance.value?.id).toBe('sample')
    expect(theme.activeAppearance.value?.backgroundUrl).toBe('light.webp')
    expect(saveConfig).toHaveBeenLastCalledWith({ themeMode: 'light' })
    vi.mocked(saveConfig).mockRejectedValueOnce(new Error('disk full'))
    await expect(theme.setThemeMode('dark')).rejects.toThrow('disk full')
    expect(theme.activeAppearance.value?.mode).toBe('light')
    await theme.setThemeMode('system')
    expect(getAppearance).toHaveBeenCalledTimes(1)
    vi.mocked(saveConfig).mockRejectedValueOnce(new Error('disk full'))
    await expect(theme.setAppearance('legacy')).rejects.toThrow('disk full')
    expect(theme.activeAppearance.value?.tokens.colorPrimary).toBe('#654321')
    await theme.setAppearance('legacy')
    expect(getAppearance.mock.calls).toEqual([['sample'], ['legacy']])
    expect(theme.isDark.value).toBe(false)
    await theme.setAppearance(null)
    expect(theme.isDark.value).toBe(true)
    expect(theme.activeAppearance.value).toBeNull()
    configChanged({ appearanceId: 'sample' })
    expect(theme.activeAppearance.value?.mode).toBe('dark')
    expect(getAppearance).toHaveBeenCalledTimes(2)
    const updated = {
      ...pack,
      variants: { light, dark: { ...dark, backgroundUrl: 'updated.webp' } },
    }
    getAppearance.mockResolvedValueOnce(updated)
    await theme.loadAppearances()
    expect(theme.activeAppearance.value?.backgroundUrl).toBe('updated.webp')
    // 正在读取旧选择时，其他窗口切回默认，迟到的结果不能覆盖新选择。
    getAppearance.mockImplementationOnce(async () => {
      configChanged({ appearanceId: null })
      return pack
    })
    await theme.loadAppearances()
    expect(theme.activeAppearance.value).toBeNull()
  } finally {
    vi.unstubAllGlobals()
  }
})
