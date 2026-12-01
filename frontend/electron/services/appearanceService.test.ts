import { describe, expect, it, vi } from 'vite-plus/test'

import { APPEARANCE_MENU_ICON_KEYS as RENDERER_MENU_ICON_KEYS } from '../../src/types/appearance'

const warn = vi.hoisted(() => vi.fn())
vi.mock('./logger', () => ({ getLogger: () => ({ warn, info: vi.fn(), error: vi.fn() }) }))

const { APPEARANCE_MENU_ICON_KEYS: MAIN_MENU_ICON_KEYS, validateAppearanceManifest } =
  await import('./appearanceService')

const manifestWith = (menuIcons: Record<string, string>) => ({
  formatVersion: 1,
  id: 'sample',
  name: '示例',
  mode: 'light',
  tokens: { colorPrimary: '#1677ff' },
  menuIcons,
})

describe('外观包菜单图标键', () => {
  it('主进程校验清单与渲染进程侧边栏用的清单一致', () => {
    expect([...MAIN_MENU_ICON_KEYS].sort()).toEqual([...RENDERER_MENU_ICON_KEYS].sort())
  })

  it('接受插件中心的图标声明', () => {
    const manifest = validateAppearanceManifest(
      manifestWith({ plugins: 'assets/plugins.png', default: 'assets/default.png' })
    )
    expect(manifest.menuIcons).toEqual({
      plugins: 'assets/plugins.png',
      default: 'assets/default.png',
    })
  })

  it('旧包没有 plugins 键照常通过，不补任何键', () => {
    const manifest = validateAppearanceManifest(
      manifestWith({ tools: 'assets/tools.png', default: 'assets/default.png' })
    )
    expect(manifest.menuIcons).toEqual({
      tools: 'assets/tools.png',
      default: 'assets/default.png',
    })
  })

  it('不认识的菜单键只跳过并告警，不拒收整包', () => {
    warn.mockClear()
    const manifest = validateAppearanceManifest(
      manifestWith({ futureMenu: 'assets/future.png', home: 'assets/home.png' })
    )
    expect(manifest.menuIcons).toEqual({ home: 'assets/home.png' })
    expect(warn).toHaveBeenCalledTimes(1)
    expect(warn.mock.calls[0][0]).toContain('futureMenu')
  })
})
