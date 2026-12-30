// @vitest-environment vue-client
import { afterEach, describe, expect, it, vi } from 'vite-plus/test'
import { nextTick } from 'vue'
import { fire, testView } from '../../../../tests/vueRenderer'
import HomeBackToTop from './HomeBackToTop.vue'

vi.mock('vue', async importOriginal => {
  const actual = await importOriginal<typeof import('vue')>()
  return {
    ...actual,
    Transition: actual.defineComponent((_, { slots }) => () => slots.default?.()),
  }
})

vi.mock('vue-i18n', () => ({
  useI18n: () => ({ t: (key: string) => key }),
}))

describe('HomeBackToTop', () => {
  const originalDocument = globalThis.document
  const originalWindow = globalThis.window

  afterEach(() => {
    vi.stubGlobal('document', originalDocument)
    vi.stubGlobal('window', originalWindow)
  })

  it('动效开启时平滑滚动，关闭界面动效或系统减弱动态效果时瞬时回顶', async () => {
    const scrollToSpy = vi.fn()
    const fakeContainer = {
      scrollTop: 480,
      scrollTo: scrollToSpy,
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
    }

    let reducedMatches = false
    const fakeRoot = { dataset: { appMotion: 'on' } }

    vi.stubGlobal('document', {
      documentElement: fakeRoot,
      querySelector: (selector: string) => (selector === '.content-area' ? fakeContainer : null),
    })
    vi.stubGlobal('window', {
      matchMedia: () => ({ matches: reducedMatches }),
    })

    const view = testView(HomeBackToTop)
    view.mount()
    await nextTick()

    const button = view.find('button')
    expect(button).toBeTruthy()

    await fire(button!, 'onClick')
    expect(scrollToSpy).toHaveBeenLastCalledWith({ top: 0, behavior: 'smooth' })

    // 关闭界面动效 / 低性能模式均写入 data-app-motion="off"
    fakeRoot.dataset.appMotion = 'off'
    await fire(button!, 'onClick')
    expect(scrollToSpy).toHaveBeenLastCalledWith({ top: 0, behavior: 'auto' })

    // 系统减弱动态效果
    fakeRoot.dataset.appMotion = 'on'
    reducedMatches = true
    await fire(button!, 'onClick')
    expect(scrollToSpy).toHaveBeenLastCalledWith({ top: 0, behavior: 'auto' })
  })
})
