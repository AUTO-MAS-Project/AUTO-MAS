// @vitest-environment vue-client
import { expect, it } from 'vite-plus/test'
import { defineComponent, h, nextTick, ref } from 'vue'
import { fire, testView } from '../../../../tests/vueRenderer'
import DraftInput from './DraftInput.vue'

function mount(initial: string) {
  const value = ref(initial)
  const sent: string[] = []
  const view = testView(
    defineComponent(
      () => () =>
        h(DraftInput, { value: value.value, label: '下次', onCommit: text => sent.push(text) })
    )
  )
  view.stub({ AInput: 'input' })
  view.mount()
  const input = view.find('input')!
  return { value, sent, input }
}

it('光标在里面时值自己变了，没改就离开不提交，换上新的值', async () => {
  const { value, sent, input } = mount('21:06')
  await fire(input, 'onFocus')
  value.value = '21:07'
  await nextTick()
  expect(input.props.value).toBe('21:06')
  await fire(input, 'onBlur')
  await nextTick()
  expect(sent).toEqual([])
  expect(input.props.value).toBe('21:07')
})

it('打到一半值变了，字还在，离开时提交打的', async () => {
  const { value, sent, input } = mount('12:10')
  await fire(input, 'onFocus')
  await fire(input, 'onUpdate:value', '21')
  value.value = '12:15'
  await nextTick()
  expect(input.props.value).toBe('21')
  await fire(input, 'onUpdate:value', '2130')
  await fire(input, 'onBlur')
  expect(sent).toEqual(['2130'])
})
