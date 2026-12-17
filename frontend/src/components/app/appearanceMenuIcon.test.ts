import { describe, expect, it } from 'vite-plus/test'
import { defineComponent, h } from 'vue'

import { createAppearanceMenuIcon } from './appearanceMenuIcon'

const BuiltIn = defineComponent({ name: 'BuiltIn', render: () => h('span') })

describe('侧边栏菜单图标兜底', () => {
  it('旧包没声明 plugins 时回落到包里的 default', () => {
    const vnode = createAppearanceMenuIcon('plugins', BuiltIn, { default: 'default-url' })
    expect(vnode.props?.src).toBe('default-url')
  })

})
