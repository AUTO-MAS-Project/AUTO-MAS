import { afterEach, beforeEach, describe, expect, it, vi } from 'vite-plus/test'
import { installControlMotion } from './controlMotion'

interface ObserverRecord {
  callback: MutationCallback
  target: unknown
  options: MutationObserverInit | null
  disconnected: boolean
  trigger: (records?: Partial<MutationRecord>[]) => void
}

class FakeElement {
  id = ''
  tagName = 'DIV'
  dataset: Record<string, string> = {}
  style: Record<string, string> = { display: '' }
  children: FakeElement[] = []
  private classes: Set<string>
  animateCalls = 0

  constructor(classes: string[] = [], id = '') {
    this.classes = new Set(classes)
    this.id = id
  }

  animate() {
    this.animateCalls += 1
    return { onfinish: null, oncancel: null, cancel: vi.fn() }
  }

  classList = {
    contains: (name: string) => this.classes.has(name),
  }

  querySelector<T = FakeElement>(selector: string): T | null {
    return (this.querySelectorAll(selector)[0] ?? null) as T | null
  }

  querySelectorAll<T = FakeElement>(selector: string): T[] {
    const className = selector.startsWith('.') ? selector.slice(1) : ''
    const results: FakeElement[] = []
    const walk = (nodes: FakeElement[]) => {
      for (const child of nodes) {
        if (className && child.classList.contains(className)) {
          results.push(child)
        }
        walk(child.children)
      }
    }
    walk(this.children)
    return results as T[]
  }
}

describe('controlMotion', () => {
  const originalDocument = globalThis.document
  const originalWindow = globalThis.window
  const originalHTMLElement = globalThis.HTMLElement
  const originalMutationObserver = globalThis.MutationObserver
  const originalGetComputedStyle = globalThis.getComputedStyle
  const originalRaf = globalThis.requestAnimationFrame

  let observers: ObserverRecord[]
  let reducedMatches: boolean
  let mediaListeners: Array<() => void>
  let docListeners: Map<string, Set<EventListener>>
  let fakeRoot: FakeElement
  let fakeBody: FakeElement

  beforeEach(() => {
    observers = []
    reducedMatches = false
    mediaListeners = []
    docListeners = new Map()
    fakeRoot = new FakeElement([], 'html')
    fakeRoot.dataset.appMotion = 'on'
    fakeBody = new FakeElement([], 'body')

    class FakeMutationObserver {
      private record: ObserverRecord

      constructor(callback: MutationCallback) {
        this.record = {
          callback,
          target: null,
          options: null,
          disconnected: false,
          trigger: (records = []) => {
            if (this.record.disconnected) return
            callback(records as MutationRecord[], this as unknown as MutationObserver)
          },
        }
        observers.push(this.record)
      }

      observe(target: Node, options?: MutationObserverInit) {
        this.record.target = target
        this.record.options = options ?? null
        this.record.disconnected = false
      }

      disconnect() {
        this.record.disconnected = true
      }

      takeRecords() {
        return []
      }
    }

    vi.stubGlobal('HTMLElement', FakeElement)
    vi.stubGlobal('MutationObserver', FakeMutationObserver)
    vi.stubGlobal('getComputedStyle', (el: FakeElement) => ({
      display: el.style.display || 'block',
      borderRadius: '8px',
      color: '#000',
    }))
    vi.stubGlobal('requestAnimationFrame', (cb: FrameRequestCallback) => {
      cb(0)
      return 1
    })
    vi.stubGlobal('document', {
      documentElement: fakeRoot,
      body: fakeBody,
      addEventListener: (event: string, listener: EventListener) => {
        const set = docListeners.get(event) ?? new Set()
        set.add(listener)
        docListeners.set(event, set)
      },
      removeEventListener: (event: string, listener: EventListener) => {
        docListeners.get(event)?.delete(listener)
      },
    })
    vi.stubGlobal('window', {
      setTimeout: globalThis.setTimeout,
      clearTimeout: globalThis.clearTimeout,
      matchMedia: (query: string) => ({
        matches: query.includes('prefers-reduced-motion') ? reducedMatches : false,
        addEventListener: (_: string, listener: () => void) => {
          mediaListeners.push(listener)
        },
        removeEventListener: (_: string, listener: () => void) => {
          mediaListeners = mediaListeners.filter(item => item !== listener)
        },
      }),
    })
  })

  afterEach(() => {
    vi.stubGlobal('document', originalDocument)
    vi.stubGlobal('window', originalWindow)
    vi.stubGlobal('HTMLElement', originalHTMLElement)
    vi.stubGlobal('MutationObserver', originalMutationObserver)
    vi.stubGlobal('getComputedStyle', originalGetComputedStyle)
    vi.stubGlobal('requestAnimationFrame', originalRaf)
  })

  it('body 仅观察直接子元素挂载而非子树属性，关闭动效时断开所有观察与点击监听，恢复时重新启用', () => {
    const appRoot = new FakeElement([], 'app')
    fakeBody.children.push(appRoot)

    const dispose = installControlMotion()

    // 1. 仅存在 rootPreferenceObserver 和 bodyObserver（不观察 #app，body 不带 subtree/attributes）
    const bodyObserver = observers.find(item => item.target === fakeBody)
    expect(bodyObserver).toBeTruthy()
    expect(bodyObserver!.options).toEqual({ childList: true })
    expect(observers.some(item => item.target === appRoot)).toBe(false)
    expect(docListeners.get('click')?.size).toBe(1)

    // 2. 挂载新弹窗 portal：为 wrap 建立定向 style 观察并播放入场动画
    const portal = new FakeElement()
    const wrap = new FakeElement(['ant-modal-wrap'])
    const content = new FakeElement(['ant-modal-content'])
    wrap.children.push(content)
    portal.children.push(wrap)
    fakeBody.children.push(portal)
    bodyObserver!.trigger([{ type: 'childList', addedNodes: [portal] as unknown as NodeList, removedNodes: [] as unknown as NodeList }])

    expect(content.animateCalls).toBe(1)
    const wrapObserver = observers.find(item => item.target === wrap)
    expect(wrapObserver?.options).toEqual({
      attributes: true,
      attributeFilter: ['style'],
      childList: true,
    })

    // 隐藏再显示 wrap：重置标记并再次触发动画
    wrap.style.display = 'none'
    wrapObserver!.trigger([{ type: 'attributes', target: wrap as unknown as Node }])
    wrap.style.display = ''
    wrapObserver!.trigger([{ type: 'attributes', target: wrap as unknown as Node }])
    expect(content.animateCalls).toBe(2)

    // 3. 关闭动效：断开 body、portal、wrap 全部观察器并移除点击监听
    const rootObserver = observers.find(item => item.target === fakeRoot)!
    fakeRoot.dataset.appMotion = 'off'
    rootObserver.trigger([{ type: 'attributes', target: fakeRoot as unknown as Node }])

    expect(bodyObserver!.disconnected).toBe(true)
    expect(wrapObserver!.disconnected).toBe(true)
    expect(docListeners.get('click')?.size).toBe(0)

    // 4. 恢复动效：重新建立观察器与点击监听
    fakeRoot.dataset.appMotion = 'on'
    rootObserver.trigger([{ type: 'attributes', target: fakeRoot as unknown as Node }])
    const activeBodyObservers = observers.filter(
      item => item.target === fakeBody && !item.disconnected
    )
    expect(activeBodyObservers).toHaveLength(1)
    expect(docListeners.get('click')?.size).toBe(1)

    // 5. 系统 prefers-reduced-motion 切换为 reduce：再次断开
    reducedMatches = true
    mediaListeners.forEach(listener => listener())
    expect(observers.filter(item => item.target === fakeBody && !item.disconnected)).toHaveLength(0)
    expect(docListeners.get('click')?.size).toBe(0)

    dispose()
    expect(rootObserver.disconnected).toBe(true)
  })
})
