import * as fs from 'node:fs'
import * as os from 'node:os'
import * as path from 'node:path'
import AdmZip from 'adm-zip'
import { describe, expect, it, vi } from 'vite-plus/test'

const warn = vi.hoisted(() => vi.fn())
vi.mock('./logger', () => ({ getLogger: () => ({ warn, info: vi.fn(), error: vi.fn() }) }))

const {
  validateAppearanceManifest,
  importAppearancePackage,
  inspectAppearancePackage,
  getAppearance,
  isAppearanceGone,
  listAppearances,
  removeAppearance,
} = await import('./appearanceService')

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
    expect(manifest).toHaveProperty('menuIcons', {
      tools: 'assets/tools.png',
      default: 'assets/default.png',
    })
  })

  it('不认识的菜单键只跳过并告警，不拒收整包', () => {
    warn.mockClear()
    const manifest = validateAppearanceManifest(
      manifestWith({ futureMenu: 'assets/future.png', home: 'assets/home.png' })
    )
    expect(manifest).toHaveProperty('menuIcons', { home: 'assets/home.png' })
    expect(warn).toHaveBeenCalledTimes(1)
    expect(warn.mock.calls[0][0]).toContain('futureMenu')
  })

  it('只跳过无法识别的菜单配置，已知菜单仍要求有效的图片路径', () => {
    const manifest = validateAppearanceManifest(
      manifestWith({ futureMenu: '', home: 'assets/home.png' })
    )
    expect(manifest).toHaveProperty('menuIcons', { home: 'assets/home.png' })
    expect(() => validateAppearanceManifest(manifestWith({ home: '' }))).toThrow('资源路径')
  })

  it.each([1, 2])('V%i 兼容旧菜单图标，仍拒绝图片损坏和未声明文件', async version => {
    const root = fs.mkdtempSync(path.join(os.tmpdir(), 'mas-appearance-'))
    try {
      const file = path.join(root, 'sample.zip')
      const icon = Buffer.from(
        'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR4nGNgYGD4DwABBAEAX+XDSwAAAABJRU5ErkJggg==',
        'base64'
      )
      const gameSign = 'assets/menu-gameSign.png'
      const home = 'assets/home.png'
      const legacy = manifestWith({ gameSign, home, futureMenu: home })
      const manifest =
        version === 1
          ? legacy
          : {
              formatVersion: 2,
              id: legacy.id,
              name: legacy.name,
              variants: {
                light: { tokens: legacy.tokens, menuIcons: { home } },
                dark: { tokens: legacy.tokens, menuIcons: { gameSign, futureMenu: home } },
              },
            }
      const zip = new AdmZip()
      zip.addFile('theme.json', Buffer.from(JSON.stringify(manifest)))
      zip.addFile(gameSign, icon)
      zip.addFile(home, icon)
      zip.writeZip(file)
      const preview = await inspectAppearancePackage(file)
      expect(preview.tryOnAppearance.menuIconUrls).toEqual({
        home: expect.stringMatching(/^data:image\/png;/),
      })
      expect((await importAppearancePackage(root, file)).success).toBe(true)
      expect(getAppearance(root, 'sample')?.menuIcons).toEqual({ home })

      // 模拟升级前已经安装的目录，仍保留旧版清单和图片。
      const installed = path.join(root, 'appearances', 'sample')
      zip.extractAllTo(installed, true)
      expect(isAppearanceGone(root, 'sample')).toBe(false)
      expect(getAppearance(root, 'sample')?.menuIconUrls).toEqual(
        preview.tryOnAppearance.menuIconUrls
      )

      zip.updateFile(gameSign, Buffer.from('invalid'))
      zip.writeZip(file)
      await expect(inspectAppearancePackage(file)).rejects.toThrow('图片内容与扩展名不匹配')
      zip.deleteFile(gameSign)
      zip.addFile('assets/extra.png', icon)
      zip.writeZip(file)
      await expect(inspectAppearancePackage(file)).rejects.toThrow('包含未声明文件')
      fs.writeFileSync(path.join(installed, 'assets/extra.png'), icon)
      expect(isAppearanceGone(root, 'sample')).toBe(true)
    } finally {
      fs.rmSync(root, { recursive: true, force: true })
    }
  })
})

describe('外观包 V2', () => {
  it('内置包和同名本地包独立，试穿与重载均保留两套资源，缺失夜间素材不能覆盖旧包', async () => {
    const root = fs.mkdtempSync(path.join(os.tmpdir(), 'mas-appearance-'))
    try {
      const summary = { id: 'builtin:ptilopsis', name: '官方外观（白面鸮）' }
      expect(listAppearances(root)).toContainEqual(summary)
      const preset = getAppearance(root, summary.id)
      expect(preset?.variants?.light?.backgroundUrl).toMatch(/^data:image\/webp;/)
      expect(preset?.variants?.dark?.backgroundUrl).toMatch(/^data:image\/webp;/)
      expect(removeAppearance(root, 'builtin:ptilopsis').success).toBe(false)
      expect(fs.existsSync(path.join(root, 'appearances'))).toBe(false)

      const file = path.join(root, 'sample.zip')
      const zip = new AdmZip()
      zip.addLocalFolder(path.resolve(__dirname, '../../public/appearances/ptilopsis'))
      zip.writeZip(file)
      const preview = await inspectAppearancePackage(file)
      expect(preview.tryOnAppearance.variants?.dark?.menuIconUrls?.home).toMatch(
        /^data:image\/png;/
      )
      expect((await importAppearancePackage(root, file)).success).toBe(true)
      expect(listAppearances(root)).toEqual([summary, { ...summary, id: 'ptilopsis' }])
      zip.deleteFile('assets/dark/landscape.webp')
      zip.writeZip(file)
      expect(await importAppearancePackage(root, file, true)).toMatchObject({
        success: false,
        code: 'INVALID_PACKAGE',
      })
      const local = getAppearance(root, 'ptilopsis')
      const { variants } = JSON.parse(zip.readAsText('theme.json'))
      expect(local?.variants?.light?.tokens.colorPrimary).toBe(variants.light.tokens.colorPrimary)
      expect(local?.variants?.dark?.tokens.colorPrimary).toBe(variants.dark.tokens.colorPrimary)
      expect(removeAppearance(root, 'ptilopsis').success).toBe(true)
      expect(listAppearances(root).map(item => item.id)).toContain('builtin:ptilopsis')
    } finally {
      fs.rmSync(root, { recursive: true, force: true })
    }
  })

  it('允许单模式，拒绝空模式、未知模式和另一模式中的越界路径', () => {
    const dark = { tokens: { colorPrimary: '#ffffff' } }
    const parse = (variants: unknown) =>
      validateAppearanceManifest({ formatVersion: 2, id: 'test', name: 'Test', variants })
    expect(parse({ dark })).toMatchObject({ variants: { dark } })
    expect(() => parse({})).toThrow('variants')
    expect(() => parse({ dark, auto: dark })).toThrow('variants')
    expect(() =>
      parse({ light: dark, dark: { ...dark, background: { path: 'assets/../bad.png' } } })
    ).toThrow('路径')
  })
})
