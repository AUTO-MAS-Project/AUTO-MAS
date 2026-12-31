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

interface FakeContainer {
  overflowY: string
  scrollTop: number
  scrollHeight: number
  clientHeight: number
  parentElement: FakeContainer | null
  scrollTo: ReturnType<typeof vi.fn>
  getBoundingClientRect: () => { top: number }
  addEventListener: (event: string, fn: () => void) => void
  removeEventListener: (event: string, fn: () => void) => void
  dispatch: (event: string) => void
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

function makeFakeContainer(
  overflowY: string,
  scrollHeight: number,
  clientHeight: number,
  parentElement: FakeContainer | null = null
): FakeContainer {
  const listeners = new Map<string, Set<() => void>>()
  const container: FakeContainer = {
    overflowY,
    scrollTop: 0,
    scrollHeight,
    clientHeight,
    parentElement,
    scrollTo: vi.fn(({ top }: { top: number }) => {
      container.scrollTop = top
    }),
    getBoundingClientRect: () => ({ top: 0 }),
    addEventListener: (event: string, fn: () => void) => {
      const set = listeners.get(event) ?? new Set()
      set.add(fn)
      listeners.set(event, set)
    },
    removeEventListener: (event: string, fn: () => void) => {
      listeners.get(event)?.delete(fn)
    },
    dispatch: (event: string) => {
      listeners.get(event)?.forEach(fn => fn())
    },
  }
  return container
}

describe('ConfigLockPanel', () => {
  const originalWindow = globalThis.window
  const originalDocument = globalThis.document

  afterEach(() => {
    vi.stubGlobal('window', originalWindow)
    vi.stubGlobal('document', originalDocument)
  })

  it('跳过不可滚动的 .config-edit-shell__surface，定位到真实外层 .content-area 并同步跳转与滚动高亮', async () => {
    const headings = [
      makeFakeHeading('基本信息', 10),
      makeFakeHeading('路径与凭据', 620),
      makeFakeHeading('运行配置', 1480),
    ]

    const outerContentArea = makeFakeContainer('auto', 1900, 600, null)
    // 模拟通用编辑页：内层 surface 为 overflow-y: visible 且无滚动空间
    const nonScrollableSurface = makeFakeContainer('visible', 1900, 1900, outerContentArea)
    const windowListeners = new Map<string, Set<() => void>>()

    vi.stubGlobal('window', {
      setTimeout: globalThis.setTimeout,
      clearTimeout: globalThis.clearTimeout,
      getComputedStyle: (el: FakeContainer) => ({ overflowY: el.overflowY }),
      addEventListener: (event: string, fn: () => void) => {
        const set = windowListeners.get(event) ?? new Set()
        set.add(fn)
        windowListeners.set(event, set)
      },
      removeEventListener: (event: string, fn: () => void) => {
        windowListeners.get(event)?.delete(fn)
      },
      matchMedia: () => ({ matches: false }),
    })
    vi.stubGlobal('document', {
      body: {},
      documentElement: { dataset: { appMotion: 'on' } },
      querySelector: (selector: string) => (selector === '.content-area' ? outerContentArea : null),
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

    const rootNode = view
      .all()
      .find(el => el.tag === 'div' && el.props.class && String(el.props.class).includes('test-panel')) as
      | (TestNode & {
          querySelectorAll?: (sel: string) => FakeHeading[]
          parentElement?: FakeContainer
        })
      | undefined
    expect(rootNode).toBeTruthy()
    rootNode!.querySelectorAll = () => headings
    rootNode!.parentElement = nonScrollableSurface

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
    expect(desktopItems()[0].props['aria-controls']).toBe(headings[0].id)

    // 打开窄屏目录点击末章「运行配置」：必须滚动真实外层 .content-area，而不是不可滚的 surface
    const mobileToggle = view
      .all()
      .find(
        el =>
          el.tag === 'button' &&
          typeof el.props.class === 'string' &&
          el.props.class.includes('config-outline-mobile-toggle')
      )
    await fire(mobileToggle!, 'onClick')

    const mobilePills = view
      .all()
      .filter(
        el =>
          el.tag === 'button' &&
          typeof el.props.class === 'string' &&
          el.props.class.includes('config-outline-pill')
      )
    await fire(mobilePills[2], 'onClick')
    await nextTick()

    expect(nonScrollableSurface.scrollTo).not.toHaveBeenCalled()
    expect(outerContentArea.scrollTo).toHaveBeenCalledWith({
      top: 1300,
      behavior: 'smooth',
    })
    expect(outerContentArea.scrollTop).toBe(1300)
    expect(headings[2].tabIndex).toBe(-1)
    expect(headings[2].focus).toHaveBeenCalledWith({ preventScroll: true })
    expect(desktopItems()[2].props['aria-current']).toBe('location')

    // 模拟在窗口按 PageUp/滚轮回到中段：外层滚动与目录同步高亮第 2 章
    headings[0].top = -500
    headings[1].top = 12
    headings[2].top = 720
    outerContentArea.scrollTop = 580
    windowListeners.get('keydown')?.forEach(fn => fn())
    outerContentArea.dispatch('scroll')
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
    expect(view.text(mobileCurrent)).toBe('路径与凭据')
  })

  it('当专项表单内层容器本身可纵向滚动时，优先绑定内层滚动容器', async () => {
    const headings = [
      makeFakeHeading('基础配置', 10),
      makeFakeHeading('高级策略', 500),
      makeFakeHeading('推送通知', 1100),
    ]

    const outerContentArea = makeFakeContainer('auto', 800, 800, null)
    const innerScrollableSurface = makeFakeContainer('auto', 1600, 700, outerContentArea)

    vi.stubGlobal('window', {
      setTimeout: globalThis.setTimeout,
      clearTimeout: globalThis.clearTimeout,
      getComputedStyle: (el: FakeContainer) => ({ overflowY: el.overflowY }),
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
      matchMedia: () => ({ matches: false }),
    })
    vi.stubGlobal('document', {
      body: {},
      documentElement: { dataset: { appMotion: 'on' } },
      querySelector: (selector: string) => (selector === '.content-area' ? outerContentArea : null),
    })

    const Host = defineComponent({
      setup() {
        return () =>
          h(
            ConfigLockPanel,
            { scriptId: 's2', contentClass: 'plugin-panel' },
            { default: () => h('div', 'body') }
          )
      },
    })

    const view = testView(Host)
    view.stub({ 'a-alert': 'div' })
    view.mount()

    const rootNode = view
      .all()
      .find(
        el => el.tag === 'div' && el.props.class && String(el.props.class).includes('plugin-panel')
      ) as
      | (TestNode & {
          querySelectorAll?: (sel: string) => FakeHeading[]
          parentElement?: FakeContainer
        })
      | undefined
    rootNode!.querySelectorAll = () => headings
    rootNode!.parentElement = innerScrollableSurface

    await nextTick()
    await nextTick()

    const desktopItems = view
      .all()
      .filter(
        el =>
          el.tag === 'button' &&
          typeof el.props.class === 'string' &&
          el.props.class.includes('config-outline-item')
      )
    await fire(desktopItems[2], 'onClick')
    await nextTick()

    expect(innerScrollableSurface.scrollTo).toHaveBeenCalledWith({
      top: 900,
      behavior: 'smooth',
    })
    expect(outerContentArea.scrollTo).not.toHaveBeenCalled()
  })
})
