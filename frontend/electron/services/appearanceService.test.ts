import * as fs from 'node:fs'
import * as os from 'node:os'
import * as path from 'node:path'
import AdmZip from 'adm-zip'
import { describe, expect, it, vi } from 'vite-plus/test'

vi.mock('./logger', () => ({ getLogger: () => ({ warn: vi.fn(), info: vi.fn(), error: vi.fn() }) }))

const { importAppearancePackage, inspectAppearancePackage, getAppearance, isAppearanceGone } =
  await import('./appearanceService')

const manifestWith = (menuIcons: Record<string, string>) => ({
  formatVersion: 1,
  id: 'sample',
  name: '示例',
  mode: 'light',
  tokens: { colorPrimary: '#1677ff' },
  menuIcons,
})

describe('外观包旧版菜单图标兼容', () => {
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
