// @vitest-environment vue-client
import { h, nextTick, ref } from 'vue'
import { expect, it, vi } from 'vite-plus/test'
import { fire, testView } from '../../../../tests/vueRenderer'
import { UI_MASKED_VALUE } from '@/utils/fieldPatch'
import ScriptUserRow from './ScriptUserRow.vue'
import type { ScriptListItem, ScriptListUser } from '../scriptListModel'

vi.mock('vue-i18n', () => ({ useI18n: () => ({ t: (key: string) => key }) }))
vi.mock('@/i18n', () => ({ translate: (key: string) => key }))
vi.mock('@/components/ui', () => ({ ConfirmActionButton: 'button' }))
vi.mock('ant-design-vue', () => ({ message: { success: vi.fn(), error: vi.fn() } }))

it('账号、密码和绝区零尾号在不可读取时都不会展开或写入剪贴板', async () => {
  const writeText = vi.fn()
  vi.stubGlobal('navigator', { clipboard: { writeText } })
  const expanded = ref(false)
  const visible = ref(UI_MASKED_VALUE)
  const toggle = vi.fn()
  const view = testView(() =>
    h(ScriptUserRow, {
      script: { type: 'ZzzOd' } as ScriptListItem,
      user: {
        id: 'u',
        showAccount: true,
        Info: { Id: visible.value, Password: visible.value, Name: '示例' },
        Game: { GameRegion: 'cn_b', BilibiliAccountName: visible.value },
      } as ScriptListUser,
      accountExpanded: expanded.value,
      passwordExpanded: expanded.value,
      onToggleDisclosure: toggle,
      deleteUser: vi.fn(),
    })
  )
  view.stub({ ATag: 'tag', ASwitch: 'input', AButton: 'button' })
  view.mount()
  try {
    for (const state of [false, true]) {
      expanded.value = state
      await nextTick()
      expect(view.text()).not.toContain(UI_MASKED_VALUE.slice(-4))
      const tags = view
        .all()
        .filter(el => el.tag === 'tag' && typeof el.props.onClick === 'function')
      expect(tags).toHaveLength(3)
      for (const tag of tags) await fire(tag, 'onClick')
    }
    expect(toggle).not.toHaveBeenCalled()
    expect(writeText).not.toHaveBeenCalled()
    visible.value = 'usable-password'
    await nextTick()
    await fire(view.find('tag', '密码: usable-password')!, 'onClick')
    expect(writeText).toHaveBeenCalledWith('usable-password')
  } finally {
    view.app.unmount()
    vi.unstubAllGlobals()
  }
})
