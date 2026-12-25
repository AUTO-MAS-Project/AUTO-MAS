import { afterEach, describe, expect, it, vi } from 'vite-plus/test'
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

    expect(resolvePluginPopupContainer(trigger as unknown as HTMLElement)).toBe(contentPopupHost)
  })

  it('未声明专用宿主的插件或普通父节点统一回退 document.body，不回落到 triggerNode.parentElement', () => {
    const body = makeFakeElement()
    const barePluginRoot = makeFakeElement({
      parent: body,
      matches: selector => selector.includes('.mas-plugin-root'),
      popupHost: null,
    })
    const triggerInBarePlugin = makeFakeElement({ parent: barePluginRoot })
    const triggerInPlainFlex = makeFakeElement({ parent: makeFakeElement({ parent: body }) })

    vi.stubGlobal('document', { body })

    expect(resolvePluginPopupContainer(triggerInBarePlugin as unknown as HTMLElement)).toBe(body)
    expect(resolvePluginPopupContainer(triggerInPlainFlex as unknown as HTMLElement)).toBe(body)
    expect(resolvePluginPopupContainer(undefined)).toBe(body)
  })
})
