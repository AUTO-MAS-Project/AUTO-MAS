import { describe, expect, it } from 'vite-plus/test'

import { APPEARANCE_MENU_ICON_KEYS as RENDERER_MENU_ICON_KEYS } from '../../src/types/appearance'
import { APPEARANCE_MENU_ICON_KEYS as MAIN_MENU_ICON_KEYS } from './appearanceService'

describe('外观包菜单图标键', () => {
  it('主进程校验清单与渲染进程侧边栏用的清单一致', () => {
    expect([...MAIN_MENU_ICON_KEYS].sort()).toEqual([...RENDERER_MENU_ICON_KEYS].sort())
  })
})
