// @vitest-environment vue-client
import { expect, it, vi } from 'vite-plus/test'
import { h, ref } from 'vue'
import { fire, testView } from '../../../../tests/vueRenderer'
import { UI_MASKED_VALUE } from '@/utils/fieldPatch'
import AccountCredentialRow from './AccountCredentialRow.vue'

vi.mock('vue-i18n', () => ({ useI18n: () => ({ t: (key: string) => key }) }))

it.each(['replace', 'clear'] as const)('账号已有凭据时可由用户主动 %s', async action => {
  const value = ref(UI_MASKED_VALUE)
  const view = testView(() =>
    h(AccountCredentialRow, {
      field: 'SklandToken',
      label: '森空岛',
      placeholder: '输入 Token',
      action: null,
      value: value.value,
      'onUpdate:value': next => {
        value.value = next
      },
      onClear: () => {
        value.value = ''
      },
    })
  )
  view.stub({ AInputPassword: 'input', AButton: 'button' })
  view.mount()
  try {
    const input = view.find('input')!
    expect(input.props.value).toBe('')
    expect(input.props.placeholder).toBe('core.plugins.maskedPlaceholder')
    expect(value.value).toBe(UI_MASKED_VALUE)
    if (action === 'replace') {
      await fire(input, 'onUpdate:value', 'replacement-token')
      expect(value.value).toBe('replacement-token')
      expect(input.props.value).toBe('replacement-token')
    } else {
      await fire(view.find('button', 'core.gamesign.cred.clear')!, 'onClick')
      expect(value.value).toBe('')
      expect(view.find('button', 'core.gamesign.cred.clear')).toBeUndefined()
    }
  } finally {
    view.app.unmount()
  }
})
