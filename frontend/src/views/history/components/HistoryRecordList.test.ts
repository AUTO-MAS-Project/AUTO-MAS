// @vitest-environment vue-client
import { describe, expect, it, vi } from 'vite-plus/test'
import { defineComponent, h, nextTick, ref } from 'vue'
import type { HistoryIndexItem } from '@/api'
import { testView } from '../../../../tests/vueRenderer'
import HistoryRecordList from './HistoryRecordList.vue'

vi.mock('vue-i18n', () => ({ useI18n: () => ({ t: (key: string) => key }) }))
vi.mock('@/utils/dateDisplay', () => ({
  formatHistoryDateTime: (value: string) => value,
}))

const record = (id: string, status: string): HistoryIndexItem =>
  ({
    id,
    time: '2026-11-27T10:00:00+08:00',
    username: '账号 1',
    script_name: '托管 A',
    status,
    message: '',
  }) as unknown as HistoryIndexItem

// a-button 在测试里换成可观察的原生按钮：透出 loading/disabled 并转发点击
const AButton = defineComponent({
  props: { loading: Boolean, disabled: Boolean, title: { type: String, default: '' } },
  emits: ['click'],
  setup:
    (props, { slots, emit }) =>
    () =>
      h(
        'button',
        {
          loading: props.loading,
          disabled: props.disabled,
          title: props.title,
          onClick: () => emit('click', { stopPropagation: () => {} }),
        },
        slots.default?.()
      ),
})

function mount(records: HistoryIndexItem[], rerunningId: string | null = null) {
  const rerunning = ref<string | null>(rerunningId)
  const rerun: HistoryIndexItem[] = []
  const select: number[] = []
  const view = testView(
    defineComponent(
      () => () =>
        h(HistoryRecordList, {
          records,
          selectedIndex: -1,
          rerunningId: rerunning.value,
          onSelect: (index: number) => select.push(index),
          onRerun: (item: HistoryIndexItem) => rerun.push(item),
        })
    )
  )
  view.app.component('AButton', AButton)
  view.app.component(
    'ATag',
    defineComponent(
      (_, { slots }) =>
        () =>
          h('span', slots.default?.())
    )
  )
  view.app.component(
    'APopover',
    defineComponent(
      (_, { slots }) =>
        () =>
          h('div', slots.default?.())
    )
  )
  view.app.component(
    'NoData',
    defineComponent(
      (_, { slots }) =>
        () =>
          h('div', slots.default?.())
    )
  )
  view.mount()
  const buttons = () => view.all().filter(el => el.tag === 'button')
  return { view, rerunning, rerun, select, buttons }
}

describe('history record rerun button', () => {
  it('offers rerun only for failed records and does not select the row', () => {
    const { buttons, rerun, select } = mount([
      record('ok', 'success'),
      record('bad', 'error'),
      record('cancelled', 'cancelled'),
    ])

    expect(buttons()).toHaveLength(1)
    ;(buttons()[0].props.onClick as () => void)()

    expect(rerun.map(item => item.id)).toEqual(['bad'])
    expect(select).toEqual([])
  })

  it('shows progress on the running record and disables the other failed rows', async () => {
    const { buttons, rerunning } = mount([record('a', 'error'), record('b', 'error')])

    expect(buttons().map(button => button.props.loading)).toEqual([false, false])

    rerunning.value = 'a'
    await nextTick()

    expect(buttons().map(button => button.props.loading)).toEqual([true, false])
    expect(buttons().map(button => button.props.disabled)).toEqual([false, true])
  })
})
