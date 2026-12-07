import { describe, expect, it, vi } from 'vite-plus/test'


const warn = vi.hoisted(() => vi.fn())
vi.mock('./logger', () => ({ getLogger: () => ({ warn, info: vi.fn(), error: vi.fn() }) }))

const { validateAppearanceManifest } =
  await import('./appearanceService')

const manifestWith = (menuIcons: Record<string, string>) => ({
  formatVersion: 1,
  id: 'sample',
  name: '示例',
  mode: 'light',
  tokens: { colorPrimary: '#1677ff' },
  menuIcons,
})

const manifestWithTokens = (tokens: Record<string, unknown>) => ({
  formatVersion: 1,
  id: 'sample',
  name: '示例',
  mode: 'light',
  tokens: { colorPrimary: '#1677ff', ...tokens },
})

describe('外观包第二主题色', () => {
  it('旧包不写这个字段照常通过，保持未指定', () => {
    const manifest = validateAppearanceManifest(manifestWithTokens({}))
    expect(manifest.tokens.colorSecondary).toBeUndefined()
  })

  it('不是 #rrggbb 的值拒收，报错里点出字段名', () => {
    expect(() =>
      validateAppearanceManifest(manifestWithTokens({ colorSecondary: 'green' }))
    ).toThrow('tokens.colorSecondary')
  })
})

describe('外观包菜单图标键', () => {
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
