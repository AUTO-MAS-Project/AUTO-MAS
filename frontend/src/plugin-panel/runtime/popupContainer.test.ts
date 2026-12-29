import { afterEach, describe, expect, it, vi } from 'vite-plus/test'
import {
  createRenderer,
  defineComponent,
  h,
  KeepAlive,
  nextTick,
  onBeforeUnmount,
  onMounted,
  ref,
} from 'vue'
import {
  PLUGIN_POPUP_HOST_ATTR,
  PLUGIN_POPUP_SCOPE_ATTR,
  resolvePluginPopupContainer,
} from './popupContainer'

type FakeElement = {
  parentElement: FakeElement | null
  closest: (selector: string) => FakeElement | null
  querySelector?: (selector: string) => FakeElement | null
}

function makeFakeElement(options?: {
  parent?: FakeElement | null
  matches?: (selector: string) => boolean
  popupHost?: FakeElement | null
}): FakeElement {
  const el: FakeElement = {
    parentElement: options?.parent ?? null,
    closest(selector: string) {
      if (options?.matches?.(selector)) return el
      return el.parentElement ? el.parentElement.closest(selector) : null
    },
    querySelector(selector: string) {
      if (selector.includes(PLUGIN_POPUP_HOST_ATTR)) return options?.popupHost ?? null
      return null
    },
  }
  return el
}

/** 模拟真实浏览器对 insertBefore 锚点父子关系的严格校验。 */
class StrictDomNode {
  tag: string
  parentNode: StrictDomNode | null = null
  childNodes: StrictDomNode[] = []

  constructor(tag: string) {
    this.tag = tag
  }

  get nextSibling(): StrictDomNode | null {
    if (!this.parentNode) return null
    const index = this.parentNode.childNodes.indexOf(this)
    return index >= 0 && index + 1 < this.parentNode.childNodes.length
      ? (this.parentNode.childNodes[index + 1] ?? null)
      : null
  }

  appendChild(child: StrictDomNode) {
    child.parentNode?.removeChild(child)
    child.parentNode = this
    this.childNodes.push(child)
    return child
  }

  insertBefore(child: StrictDomNode, anchor: StrictDomNode | null) {
    if (anchor && anchor.parentNode !== this) {
      throw new Error(
        "Failed to execute 'insertBefore' on 'Node': The node before which the new node is to be inserted is not a child of this node."
      )
    }
    child.parentNode?.removeChild(child)
    child.parentNode = this
    if (!anchor) {
      this.childNodes.push(child)
    } else {
      this.childNodes.splice(this.childNodes.indexOf(anchor), 0, child)
    }
    return child
  }

  removeChild(child: StrictDomNode) {
    const index = this.childNodes.indexOf(child)
    if (index >= 0) {
      this.childNodes.splice(index, 1)
      child.parentNode = null
    }
    return child
  }
}

function createStrictRenderer() {
  return createRenderer<StrictDomNode, StrictDomNode>({
    insert(child, parent, anchor) {
      parent.insertBefore(child, anchor ?? null)
    },
    remove(child) {
      child.parentNode?.removeChild(child)
    },
    createElement(tag) {
      return new StrictDomNode(tag)
    },
    createText(text) {
      return new StrictDomNode(`#text:${text}`)
    },
    createComment(text) {
      return new StrictDomNode(`#comment:${text}`)
    },
    setText(node, text) {
      node.tag = `#text:${text}`
    },
    setElementText(node) {
      node.childNodes = []
    },
    parentNode(node) {
      return node.parentNode
    },
    nextSibling(node) {
      return node.nextSibling
    },
    patchProp() {},
  })
}

afterEach(() => {
  vi.unstubAllGlobals()
})

describe('resolvePluginPopupContainer 弹层宿主解析', () => {
  it('插件面板嵌套在主内容区内时，优先挂载到插件自身的专用 data-mas-popup-host', () => {
    const body = makeFakeElement()
    vi.stubGlobal('document', { body })

    const contentPopupHost = makeFakeElement()
    const contentArea = makeFakeElement({
      parent: body,
      matches: selector => selector.includes(PLUGIN_POPUP_SCOPE_ATTR),
      popupHost: contentPopupHost,
    })
    const pluginPopupHost = makeFakeElement()
    const pluginRoot = makeFakeElement({
      parent: contentArea,
      matches: selector => selector.includes('.mas-plugin-root'),
      popupHost: pluginPopupHost,
    })
    const trigger = makeFakeElement({ parent: pluginRoot })

    expect(resolvePluginPopupContainer(trigger as unknown as HTMLElement)).toBe(pluginPopupHost)
  })

  it('主内容区内的声明式表单命中 data-mas-popup-scope 的专用宿主，不直接挂在 .content-area 本体', () => {
    const body = makeFakeElement()
    const contentPopupHost = makeFakeElement()
    const contentArea = makeFakeElement({
      parent: body,
      matches: selector => selector.includes(PLUGIN_POPUP_SCOPE_ATTR),
      popupHost: contentPopupHost,
    })
    const controlWrapper = makeFakeElement({ parent: contentArea })
    const trigger = makeFakeElement({ parent: controlWrapper })

    vi.stubGlobal('document', { body })
    vi.stubGlobal('window', {
      getComputedStyle: (el: unknown) => ({
        overflowY: el === contentArea ? 'auto' : 'visible',
      }),
    })

    expect(resolvePluginPopupContainer(trigger as unknown as HTMLElement)).toBe(contentPopupHost)
  })

  it('未声明专用宿主的滚动容器或普通父节点统一回退 document.body，不回落到 triggerNode.parentElement', () => {
    const body = makeFakeElement()
    const bareScrollBox = makeFakeElement({ parent: body })
    const barePluginRoot = makeFakeElement({
      parent: body,
      matches: selector => selector.includes('.mas-plugin-root'),
      popupHost: null,
    })
    const triggerInBareScroll = makeFakeElement({ parent: bareScrollBox })
    const triggerInBarePlugin = makeFakeElement({ parent: barePluginRoot })
    const triggerInPlainFlex = makeFakeElement({ parent: makeFakeElement({ parent: body }) })

    vi.stubGlobal('document', { body })
    vi.stubGlobal('window', {
      getComputedStyle: (el: unknown) => ({
        overflowY: el === bareScrollBox ? 'auto' : 'visible',
      }),
    })

    expect(resolvePluginPopupContainer(triggerInBareScroll as unknown as HTMLElement)).toBe(body)
    expect(resolvePluginPopupContainer(triggerInBarePlugin as unknown as HTMLElement)).toBe(body)
    expect(resolvePluginPopupContainer(triggerInPlainFlex as unknown as HTMLElement)).toBe(body)
    expect(resolvePluginPopupContainer(undefined)).toBe(body)
  })

  it('路由视图被固定宿主隔离时，外部向 .content-area 追加并在卸载期移除 Portal 不会触发 insertBefore 崩溃', async () => {
    const { createApp } = createStrictRenderer()
    const contentArea = new StrictDomNode('main.content-area')
    const route = ref<'edit' | 'scripts' | 'home'>('edit')
    const errors: string[] = []
    let portalDiv: StrictDomNode | null = null

    const Editor = defineComponent({
      name: 'ConfigEditor',
      setup() {
        onMounted(() => {
          portalDiv = new StrictDomNode('div.ant-select-portal')
          contentArea.appendChild(portalDiv)
        })
        onBeforeUnmount(() => {
          portalDiv?.parentNode?.removeChild(portalDiv)
        })
        return () => h('div', { class: 'config-editor' }, 'editor')
      },
    })
    const Scripts = defineComponent({ name: 'Scripts', setup: () => () => h('div', 'scripts') })
    const Home = defineComponent({ name: 'Home', setup: () => () => h('div', 'home') })

    const App = defineComponent({
      setup() {
        return () => {
          const Comp = route.value === 'edit' ? Editor : route.value === 'scripts' ? Scripts : Home
          return h('div', { class: 'router-view-host' }, [
            h(KeepAlive, { include: ['SchedulerPage'] }, () => h(Comp, { key: route.value })),
          ])
        }
      },
    })

    const app = createApp(App)
    app.config.errorHandler = err => {
      errors.push(err instanceof Error ? err.message : String(err))
    }
    app.mount(contentArea)
    await nextTick()

    route.value = 'scripts'
    await nextTick()
    route.value = 'home'
    await nextTick()
    route.value = 'scripts'
    await nextTick()

    expect(errors).toEqual([])
    app.unmount()
  })
})
