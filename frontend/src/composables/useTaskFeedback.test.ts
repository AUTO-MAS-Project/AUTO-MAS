import { describe, expect, it, vi } from 'vite-plus/test'

const { translate, te } = vi.hoisted(() => ({
  translate: vi.fn<(key: string) => string>(key => key),
  te: vi.fn<(key: string) => boolean>(() => false),
}))

vi.mock('@/i18n', () => ({ translate, te }))

describe('resolveTaskNoticeMessage', () => {
  it('词表有 key 时走译文', async () => {
    vi.stubGlobal('window', {
      electronAPI: { getLogger: () => ({ info: vi.fn(), warn: vi.fn(), error: vi.fn() }) },
    })
    translate.mockClear()
    te.mockClear()
    te.mockReturnValueOnce(true)
    translate.mockReturnValueOnce('已翻译的通知')
    const { resolveTaskNoticeMessage } = await import('./useTaskFeedback')
    expect(
      resolveTaskNoticeMessage({
        messageKey: 'core.eventDepotPreview.runtimeUnresolved',
        message: '部分活动选关暂不可用',
      })
    ).toBe('已翻译的通知')
    expect(te).toHaveBeenCalledWith('core.eventDepotPreview.runtimeUnresolved')
    expect(translate).toHaveBeenCalledWith('core.eventDepotPreview.runtimeUnresolved')
    vi.unstubAllGlobals()
  })

  it('缺 key 且有 message 时显示 message，不得出现裸 key', async () => {
    vi.stubGlobal('window', {
      electronAPI: { getLogger: () => ({ info: vi.fn(), warn: vi.fn(), error: vi.fn() }) },
    })
    translate.mockClear()
    te.mockClear()
    te.mockReturnValueOnce(false)
    const key = 'plugins.maa_adapter.edit.maaCultivateMissing'
    const { resolveTaskNoticeMessage } = await import('./useTaskFeedback')
    expect(
      resolveTaskNoticeMessage({
        messageKey: key,
        message: '培养失败：材料不足',
      })
    ).toBe('培养失败：材料不足')
    expect(te).toHaveBeenCalledWith(key)
    expect(translate).not.toHaveBeenCalled()
    vi.unstubAllGlobals()
  })
})
