// @vitest-environment vue-client
import { h, ref } from 'vue'
import { expect, it, vi } from 'vite-plus/test'
import { fire, testView } from '../../../tests/vueRenderer'
import ScriptRunLimitField from './ScriptRunLimitField.vue'

vi.mock('vue-i18n', () => ({ useI18n: () => ({ t: (key: string) => key }) }))

function mountLimit(initial: number | null | undefined) {
  const value = ref(initial)
  const save = vi.fn((next: number | null | undefined) => [next, value.value])
  const view = testView({
    render: () =>
      h(ScriptRunLimitField, {
        kind: 'daily',
        label: '每日次数',
        hint: '',
        modelValue: value.value,
        'onUpdate:modelValue': next => (value.value = next),
        onSave: save,
      }),
  })
  view.stub({ 'a-form-item': 'form', 'a-input-number': 'input' })
  view.mount()
  return { input: view.find('input')!, value, save }
}

it.each([null, undefined, 0, 12345])('失焦不改写未编辑的存量值 %s', async initial => {
  const { input, value, save } = mountLimit(initial)
  await fire(input, 'onBlur')
  expect(value.value).toBe(initial)
  expect(save).not.toHaveBeenCalled()
})

it.each([
  ['onStep', 5],
  ['onPressEnter', 0],
  ['onBlur', 9999],
] as const)('%s 与输入同步触发时，页面和保存事件均收到新值且只保存一次', async (event, next) => {
  const { input, save } = mountLimit(4)
  const update = fire(input, 'onUpdate:value', next)
  await fire(input, event)
  await update
  await fire(input, 'onBlur')
  expect(save).toHaveBeenCalledTimes(1)
  expect(save).toHaveReturnedWith([next, next])
})

it('清空输入后离开不会将原有上限改成不限次数', async () => {
  const { input, value, save } = mountLimit(4)
  await fire(input, 'onUpdate:value', null)
  await fire(input, 'onBlur')
  expect(value.value).toBe(4)
  expect(save).not.toHaveBeenCalled()
})
