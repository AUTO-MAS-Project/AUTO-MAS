// @vitest-environment vue-client
import { afterEach, describe, expect, it, vi } from 'vite-plus/test'
import { defineComponent, h, nextTick, ref } from 'vue'
import { fire, testView, type TestNode } from '../../../../tests/vueRenderer'
import ConfigLockPanel from './ConfigLockPanel.vue'

vi.mock('vue-i18n', () => ({
  useI18n: () => ({
    t: (key: string) => (key === 'bootstrap.uiEnhance.outlineTitle' ? '章节目录' : key),
  }),
}))

vi.mock('vue-router', () => ({
  useRoute: () => ({
    params: {},
    meta: {},
    path: '/scripts/s1/edit/general',
  }),
}))

vi.mock('@/core/scripts/useScriptConfigLock', () => ({
  useScriptConfigLock: () => ({
    configLocked: ref(false),
  }),
}))

vi.mock('@/plugin-panel/widgets/GameBindingFields.vue', () => ({
  default: defineComponent(() => () => null),
}))

vi.mock('@/shared/ui/SelectionIndicator.vue', () => ({
  default: defineComponent(() => () => null),
}))

vi.mock('ant-design-vue', () => ({
  ConfigProvider: defineComponent((_, { slots }) => () => h('div', slots.default?.())),
}))

interface FakeHeading {
  id: string
  tabIndex: number
  textContent: string
  top: number
  focus: ReturnType<typeof vi.fn>
  closest: () => FakeHeading
  getBoundingClientRect: () => { top: number }
}

function makeFakeHeading(title: string, initialTop: number): FakeHeading {
  const heading: FakeHeading = {
    id: '',
    tabIndex: 0,
    textContent: title,
    top: initialTop,
    focus: vi.fn(),
    closest: () => heading,
    getBoundingClientRect: () => ({ top: heading.top }),
  }
  return heading
}

describe('ConfigLockPanel', () => {
  const originalWindow = globalThis.window
  const originalDocument = globalThis.document

  afterEach(() => {
    vi.stubGlobal('window', originalWindow)
    vi.stubGlobal('document', originalDocument)
  })

  it('使用本地化 outlineTitle、同步滚动高亮与 aria-current，并在移动端折叠后将焦点移至目标章节', async () => {
    const headings = [
      makeFakeHeading('基础配置', 10),
      makeFakeHeading('高级调度', 420),
      makeFakeHeading('通知推送', 860),
    ]

    const listeners = new Map<string, Set<() => void>>()
    const scrollToSpy = vi.fn()
    const fakeScroller = {
      scrollTop: 0,
      scrollHeight: 1600,
      clientHeight: 600,
      matches: (sel: string) => sel.includes('.content-area'),
      getBoundingClientRect: () => ({ top: 0 }),
      scrollTo: scrollToSpy,
      addEventListener: (event: string, fn: () => void) => {
        const set = listeners.get(event) ?? new Set()
        set.add(fn)
        listeners.set(event, set)
      },
      removeEventListener: (event: string, fn: () => void) => {
        listeners.get(event)?.delete(fn)
      },
      parentElement: null,
    }

    vi.stubGlobal('window', {
      setTimeout: globalThis.setTimeout,
      clearTimeout: globalThis.clearTimeout,
      getComputedStyle: () => ({ overflowY: 'auto' }),
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
      matchMedia: () => ({ matches: false }),
    })
    vi.stubGlobal('document', {
      body: {},
      documentElement: { dataset: { appMotion: 'on' } },
      querySelector: (selector: string) => (selector === '.content-area' ? fakeScroller : null),
    })

    const Host = defineComponent({
      setup() {
        return () =>
          h(
            ConfigLockPanel,
            { scriptId: 's1', contentClass: 'test-panel' },
            { default: () => h('div', 'body') }
          )
      },
    })

    const view = testView(Host)
    view.stub({ 'a-alert': 'div' })
    view.mount()

    // 给自定义渲染器的根节点挂上 querySelectorAll 与 parentElement，供 onMounted 的 nextTick 扫描使用
    const rootNode = view
      .all()
      .find(el => el.tag === 'div' && el.props.class && String(el.props.class).includes('test-panel')) as
      | (TestNode & {
          querySelectorAll?: (sel: string) => FakeHeading[]
          parentElement?: typeof fakeScroller
        })
      | undefined
    expect(rootNode).toBeTruthy()
    rootNode!.querySelectorAll = () => headings
    rootNode!.parentElement = fakeScroller

    await nextTick()
    await nextTick()

    const aside = view.all().find(el => el.tag === 'aside')
    expect(aside?.props['aria-label']).toBe('章节目录')

    const desktopItems = () =>
      view
        .all()
        .filter(
          el =>
            el.tag === 'button' &&
            typeof el.props.class === 'string' &&
            el.props.class.includes('config-outline-item')
        )

    expect(desktopItems()).toHaveLength(3)
    expect(desktopItems()[0].props['aria-current']).toBe('location')
    expect(desktopItems()[1].props['aria-current']).toBeUndefined()
    expect(desktopItems()[0].props['aria-controls']).toBe(headings[0].id)

    // 模拟滚轮滚动到第二章节，验证桌面高亮与移动端当前章节同步更新
    headings[0].top = -360
    headings[1].top = 12
    headings[2].top = 520
    fakeScroller.scrollTop = 410
    listeners.get('wheel')?.forEach(fn => fn())
    listeners.get('scroll')?.forEach(fn => fn())
    await nextTick()

    expect(desktopItems()[1].props['aria-current']).toBe('location')
    const mobileCurrent = view
      .all()
      .find(
        el =>
          el.tag === 'span' &&
          typeof el.props.class === 'string' &&
          el.props.class.includes('config-outline-mobile-current')
      )
    expect(view.text(mobileCurrent)).toBe('高级调度')

    // 打开窄屏折叠目录并点击第 3 章节：目录收起，焦点明确移到目标章节标题且 tabIndex=-1
    const mobileToggle = view
      .all()
      .find(
        el =>
          el.tag === 'button' &&
          typeof el.props.class === 'string' &&
          el.props.class.includes('config-outline-mobile-toggle')
      )
    expect(mobileToggle).toBeTruthy()
    await fire(mobileToggle!, 'onClick')

    const mobilePills = view
      .all()
      .filter(
        el =>
          el.tag === 'button' &&
          typeof el.props.class === 'string' &&
          el.props.class.includes('config-outline-pill')
      )
    expect(mobilePills).toHaveLength(3)
    expect(mobilePills[1].props['aria-current']).toBe('location')

    await fire(mobilePills[2], 'onClick')
    await nextTick()

    const mobileMenuAfter = view
      .all()
      .find(
        el =>
          el.tag === 'nav' &&
          typeof el.props.class === 'string' &&
          el.props.class.includes('config-outline-mobile-pills')
      )
    expect(mobileMenuAfter).toBeUndefined()
    expect(headings[2].tabIndex).toBe(-1)
    expect(headings[2].focus).toHaveBeenCalledWith({ preventScroll: true })
    expect(scrollToSpy).toHaveBeenCalledTimes(1)
    expect(desktopItems()[2].props['aria-current']).toBe('location')
  })
})
