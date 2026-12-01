// @vitest-environment vue-client
import { defineComponent, h, ref } from 'vue'
import { expect, it, vi } from 'vite-plus/test'
import { fire, testView } from '../../../../tests/vueRenderer'
import { UI_MASKED_VALUE } from '@/utils/fieldPatch'
import NotifyFieldRenderer from './NotifyFieldRenderer.vue'

vi.mock('vue-i18n', () => ({ useI18n: () => ({ t: (key: string) => key }) }))

it.each(['AuthorizationCode', 'CMCCNewMsgApiKey'])(
  '通知凭据 %s 仅在明确替换或清空时保存',
  async name => {
    const value = ref(UI_MASKED_VALUE)
    const save = vi.fn()
    const view = testView(() =>
      h(NotifyFieldRenderer, {
        field: { group: 'Notify', name, labelKey: name, control: 'password' },
        value: value.value,
        onSave: save,
      })
    )
    view.app.component(
      'AInputPassword',
      defineComponent(
        (_, { attrs, slots }) =>
          () =>
            h('div', [h('input', attrs), slots.addonAfter?.()])
      )
    )
    view.stub({ AButton: 'button' })
    view.mount()
    try {
      const input = view.find('input')!
      expect(input.props.value).toBe('')
      expect(input.props.placeholder).toBe('core.plugins.maskedPlaceholder')
      await fire(input, 'onBlur')
      await fire(input, 'onUpdate:value', 'draft')
      await fire(input, 'onUpdate:value', '')
      await fire(input, 'onBlur')
      expect(save).not.toHaveBeenCalled()
      if (name === 'AuthorizationCode') {
        await fire(input, 'onUpdate:value', 'replacement')
        await fire(input, 'onBlur')
        expect(save.mock.calls).toEqual([['replacement']])
      } else {
        await fire(view.find('button', 'core.edit.clear')!, 'onClick')
        await fire(input, 'onBlur')
        expect(save.mock.calls).toEqual([['']])
      }
    } finally {
      view.app.unmount()
    }
  }
)
