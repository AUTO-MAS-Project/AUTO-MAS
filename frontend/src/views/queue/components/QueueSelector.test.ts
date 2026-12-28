// @vitest-environment vue-client
import { expect, it, vi } from 'vite-plus/test'
import { defineComponent, h, nextTick, ref, shallowRef } from 'vue'
import { fire, testView, type TestNode } from '../../../../tests/vueRenderer'
import QueueSelector from './QueueSelector.vue'

vi.mock('vue-i18n', () => ({ useI18n: () => ({ t: (key: string) => key }) }))
vi.mock('vuedraggable', () => ({
  default: defineComponent({
    props: ['modelValue', 'disabled'],
    emits: ['update:modelValue', 'start', 'end'],
    setup(props, { emit, slots }) {
      return () =>
        h(
          'drag',
          {
            order: props.modelValue.map((queue: { id: string }) => queue.id).join(','),
            disabled: props.disabled,
            onStart: () => emit('start'),
            onEnd: () => emit('end'),
          },
          props.modelValue.map((element: { id: string }) => slots.item?.({ element }))
        )
    },
  }),
}))

const queues = () => [
  { id: 'A', name: 'A' },
  { id: 'B', name: 'B' },
  { id: 'C', name: 'C' },
]

function mountSelector() {
  const selected = vi.fn()
  const reordered = vi.fn()
  const current = shallowRef(queues())
  const pending = ref(false)
  const view = testView(
    defineComponent({
      setup: () => () =>
        h(QueueSelector, {
          queues: current.value,
          activeId: 'A',
          pending: pending.value,
          onSelect: selected,
          onReorder: reordered,
        }),
    })
  )
  view.mount()
  const buttons = () => view.all().filter(node => node.props.role === 'button')
  const handles = () => view.all().filter(node => node.props.class === 'queue-drag-handle')
  return { view, selected, reordered, current, pending, buttons, handles }
}

// 同一按钮挂了多个 keydown 修饰符，编译后是处理器数组，逐个调用等价于浏览器的派发。
async function press(node: TestNode, key: string, altKey: boolean) {
  const event = { key, altKey, currentTarget: null, preventDefault: vi.fn() }
  const handlers = ([] as unknown[]).concat(node.props.onKeydown).flat(Infinity)
  for (const handler of handlers) if (typeof handler === 'function') handler(event)
  await nextTick()
}

it('手柄不占键盘焦点，Alt+左右移动队列，回车切换队列', async () => {
  const { view, selected, reordered, buttons, handles } = mountSelector()
  try {
    expect(buttons()[0].props['aria-keyshortcuts']).toBe('Alt+ArrowLeft Alt+ArrowRight')
    expect(handles()).toHaveLength(3)
    expect(handles()[0].props.role).toBeUndefined()
    expect(handles()[0].props.tabindex).toBeUndefined()
    expect(handles()[0].props.title).toBe('core.comp.dragReorder')

    await press(buttons()[1], 'ArrowRight', true)
    expect(reordered).toHaveBeenLastCalledWith([
      { id: 'A', name: 'A' },
      { id: 'C', name: 'C' },
      { id: 'B', name: 'B' },
    ])
    expect(selected).not.toHaveBeenCalled()

    await press(buttons()[0], 'ArrowLeft', true)
    expect(reordered).toHaveBeenCalledTimes(1)

    await press(buttons()[1], 'ArrowRight', false)
    expect(reordered).toHaveBeenCalledTimes(1)

    await press(buttons()[2], 'Enter', false)
    expect(selected).toHaveBeenLastCalledWith('C')
  } finally {
    view.app.unmount()
  }
})

it('保存中禁止拖动与移动，拖动开始后锁定列表', async () => {
  const { view, reordered, current, pending, buttons } = mountSelector()
  try {
    const drag = () => view.find('drag')!
    expect(drag().props.disabled).toBe(false)

    await fire(drag(), 'onStart')
    current.value = [...queues()].reverse()
    await press(buttons()[1], 'ArrowLeft', true)
    expect(reordered).not.toHaveBeenCalled()
    expect(drag().props.order).toBe('A,B,C')

    await fire(drag(), 'onEnd')
    expect(drag().props.order).toBe('C,B,A')

    pending.value = true
    await nextTick()
    await press(buttons()[0], 'ArrowRight', true)
    expect(drag().props.disabled).toBe(true)
    expect(buttons()[0].props['aria-keyshortcuts']).toBeUndefined()
    expect(reordered).not.toHaveBeenCalled()
  } finally {
    view.app.unmount()
  }
})
