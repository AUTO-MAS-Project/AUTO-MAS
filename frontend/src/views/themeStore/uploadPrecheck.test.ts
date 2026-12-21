import { describe, expect, it } from 'vite-plus/test'
import { evaluateUploadPrecheck } from './uploadPrecheck'


describe('uploadPrecheck', () => {
  it('带自定义菜单图标但缺少 menuIcons.default 时必须硬性阻止上传', () => {
    const result = evaluateUploadPrecheck({
      categoryKey: 'theme',
      fileSize: 4 * 1024 * 1024,
      precheck: {
        hasCustomMenuIcons: true,
        hasDefaultMenuIcon: false,
        menuIconCount: 10,
        hasBackground: true,
        hasCursors: false,
        hasMascot: false,
        previewDimensions: { width: 1600, height: 1000 },
      },
      coverMode: 'package',
      coverReady: true,
      inheritCoverState: 'none',
    })
    expect(result.hasBlockingError).toBe(true)
    const iconCheck = result.items.find(item => item.id === 'default-menu-icon')
    expect(iconCheck?.severity).toBe('error')
    expect(iconCheck?.blocking).toBe(true)
  })

  it('桌宠包超过 50 MB 上限时硬性阻止上传', () => {
    const result = evaluateUploadPrecheck({
      categoryKey: 'mascot',
      fileSize: 55 * 1024 * 1024,
      coverMode: 'package',
      coverReady: true,
      inheritCoverState: 'none',
    })
    expect(result.hasBlockingError).toBe(true)
    expect(result.items.find(item => item.id === 'archive-size')?.blocking).toBe(true)
  })
})
