// @vitest-environment vue-client
import { afterEach, beforeEach, expect, it, vi } from 'vite-plus/test'
import { defineComponent, h, nextTick, onMounted, reactive, ref, watch } from 'vue'
import { fire, testView } from '../../../../tests/vueRenderer'
import LogView from './LogView.vue'

/** 一行高 1 的编辑器，只记滚到了哪；和真的一样，贴着底的时候换正文会自己跟下去 */
const editor = vi.hoisted(() => ({ text: '', top: -1 }))
vi.mock('@/components/LocalMonacoEditor', () => ({
  default: defineComponent({
    props: ['value', 'options'],
    emits: ['mount', 'beforeMount'],
    setup(props, { emit }) {
      const count = (text: string) => text.split('\n').length
      const lines = () => count(props.value as string)
      onMounted(() =>
        emit('mount', {
          getModel: () => ({ getLineCount: lines }),
          getScrollHeight: lines,
          getTopForLineNumber: (line: number) => line - 1,
          revealLine: () => {},
          getScrollTop: () => editor.top,
          setScrollTop: (top: number) => (editor.top = top),
          onDidLayoutChange: () => ({ dispose: () => {} }),
        })
      )
      watch(
        () => props.value as string,
        (now, old) => editor.top === count(old) && (editor.top = count(now))
      )
      return () => {
        editor.text = props.value as string
        return h('editor', { options: props.options })
      }
    },
  }),
}))
vi.mock('@/components/DownloadLogLine.vue', () => ({ default: () => h('download') }))
vi.mock('@/composables/useDownloadLogStyle', () => ({
  useDownloadLogStyle: () => ({ downloadClasses: ref([]), downloadVariables: ref({}) }),
}))
vi.mock('@/composables/useLogHighlight', () => ({
  useLogHighlight: () => ({
    registerLogLanguage: () => {},
    editorTheme: ref(''),
    editorConfig: ref({ fontSize: 12, lineHeight: 1.5 }),
  }),
}))
vi.mock('@/composables/useTheme', () => ({ useTheme: () => ({ isDark: ref(false) }) }))
vi.mock('vue-i18n', () => ({ useI18n: () => ({ t: (key: string) => key }) }))

const lines = (count: number, tag = '行') =>
  Array.from({ length: count }, (_, index) => `${tag} ${index + 1}`).join('\n')

function mount(more: Record<string, unknown> = {}) {
  const props = reactive({
    title: '日志',
    log: '',
    firstLine: 1,
    runKey: 'a',
    running: true,
    jumpTo: undefined as { line: number } | undefined,
    emptyText: '还没跑过',
    active: true,
    ...more,
  })
  const view = testView(defineComponent(() => () => h(LogView, props)))
  view.stub({ AButton: 'button', NoData: 'empty' })
  view.mount()
  const set = async (next: Partial<typeof props>) => {
    Object.assign(props, next)
    await nextTick()
    await vi.advanceTimersByTimeAsync(300)
  }
  const find = (tag: string) => view.all().find(el => el.tag === tag)
  return { props, set, find, unmount: () => view.app.unmount() }
}

beforeEach(() => {
  vi.useFakeTimers()
  Object.assign(editor, { text: '', top: -1 })
})
afterEach(() => vi.useRealTimers())

it('在跑的跟到最后，跑完了还停在最后；点了哪一刻才翻过去', async () => {
  const view = mount({ log: lines(5) })
  expect(editor.top).toBe(5)
  await view.set({ log: lines(8) })
  expect(editor.top).toBe(8)
  await view.set({ running: false, log: lines(9) })
  expect(editor.top).toBe(9)
  await view.set({ jumpTo: { line: 3 } })
  expect(editor.top).toBe(2)
  view.unmount()
})

it('换一次运行马上换正文：跑完的从头看，在跑的到最后', async () => {
  const view = mount({ log: lines(50) })
  await view.set({ runKey: 'b', running: false, log: '' })
  expect(view.find('editor')).toBeUndefined()
  // 读回来就放上去，不等下一拍，不然会闪一下「没留下日志」
  Object.assign(view.props, { log: lines(30, '另一次') })
  await nextTick()
  expect([editor.text.slice(0, 5), editor.top]).toEqual(['另一次 1', 0])
  await view.set({ runKey: 'a', running: true, log: lines(60) })
  expect(editor.top).toBe(60)
  view.unmount()
})

it('切到自由浏览就停在原处，后面推的不拽走，贴着底也一样', async () => {
  const view = mount({ log: lines(5) })
  await fire(view.find('button')!, 'onClick')
  await view.set({ log: lines(20) })
  expect(editor.top).toBe(5)
  editor.top = 2
  await view.set({ log: lines(40) })
  expect([editor.text.split('\n').length, editor.top]).toEqual([40, 2])
  await fire(view.find('button')!, 'onClick')
  expect(editor.top).toBe(40)
  view.unmount()
})

it('太长的只放后面一截、写明前面截掉了，行号和翻到第几行照旧对得上', async () => {
  const long = Array.from({ length: 3000 }, (_, index) => `${index + 1} `.padEnd(99, '-')).join(
    '\n'
  )
  const view = mount({ log: long, firstLine: 101, running: false, jumpTo: { line: 2999 } })
  const [notice, next] = editor.text.split('\n')
  expect(notice).toBe('core.scheduler.log.truncated')
  const first = Number(next.split(' ')[0])
  expect(first).toBeGreaterThan(1000)
  const { lineNumbers } = view.find('editor')!.props.options as {
    lineNumbers(line: number): string
  }
  // 说明占第 1 行，第 2 行起是正文
  expect(lineNumbers(2)).toBe(String(first + 100))
  expect(editor.top).toBe(2999 - first + 1)
  view.unmount()
})

it('自由浏览着，前面又截掉几行，看着的还是那一行', async () => {
  const row = (index: number) => `${index} `.padEnd(99, '-')
  const all = Array.from({ length: 1500 }, (_, index) => row(index + 1))
  const view = mount({ log: all.join('\n') })
  await fire(view.find('button')!, 'onClick')
  editor.top = 100
  const seen = () => editor.text.split('\n')[editor.top].split(' ')[0]
  const before = seen()
  await view.set({
    log: [...all, ...Array.from({ length: 20 }, (_, i) => row(1501 + i))].join('\n'),
  })
  expect(seen()).toBe(before)
  view.unmount()
})
