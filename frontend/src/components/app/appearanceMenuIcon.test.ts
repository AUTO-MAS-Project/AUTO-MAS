import { describe, expect, it } from 'vite-plus/test'
import { defineComponent, h } from 'vue'

import { createAppearanceMenuIcon } from './appearanceMenuIcon'

const BuiltIn = defineComponent({ name: 'BuiltIn', render: () => h('span') })

describe('侧边栏菜单图标兜底', () => {
  it('外观包声明了该菜单项时用它自己的图标', () => {
    const vnode = createAppearanceMenuIcon('plugins', BuiltIn, {
      plugins: 'plugins-url',
      default: 'default-url',
    })
    expect(vnode.type).toBe('img')
    expect(vnode.props?.src).toBe('plugins-url')
  })

  it('旧包没声明 plugins 时回落到包里的 default', () => {
    const vnode = createAppearanceMenuIcon('plugins', BuiltIn, { default: 'default-url' })
    expect(vnode.props?.src).toBe('default-url')
  })

  it('包里连 default 都没有时回落到内置图标', () => {
    expect(createAppearanceMenuIcon('plugins', BuiltIn, { tools: 'tools-url' }).type).toBe(BuiltIn)
    expect(createAppearanceMenuIcon('plugins', BuiltIn, undefined).type).toBe(BuiltIn)
  })
})
