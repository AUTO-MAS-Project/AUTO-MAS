// @vitest-environment vue-client
import { expect, it, vi } from 'vite-plus/test'
import { defineComponent, h, reactive, ref } from 'vue'
import { testView } from '../../tests/vueRenderer'
import { provideLogPreview, useGeneralLogPreview } from './useGeneralLogPreview'

const read = vi.hoisted(() => vi.fn())
vi.mock('@/api', () => ({
  OpenAPI: { BASE: 'http://localhost' },
  LogPreviewIn: { mode: { HEAD: 'head', TAIL: 'tail' } },
  Service: { previewGeneralLogApiScriptsGeneralLogPreviewPost: read },
}))
vi.mock('@/i18n', () => ({ translate: (key: string) => key }))
vi.mock('ant-design-vue', () => ({
  message: { success: vi.fn(), warning: vi.fn(), error: vi.fn() },
}))

function editor(barrier: () => Promise<void> = async () => {}) {
  const source = reactive({
    scriptId: 'script',
    path: 'old.log',
    root: 'logs',
    format: '' as string | null,
  })
  const rows = ref<string[]>([])
  let preview!: ReturnType<typeof provideLogPreview>
  let selector!: ReturnType<typeof useGeneralLogPreview>
  const input = ref('')
  let debug!: { input: typeof input; loadLog: () => Promise<void> }
  const child = defineComponent(() => {
    selector = useGeneralLogPreview('head', value => {
      rows.value = value
    })
    const tail = useGeneralLogPreview('tail', lines => {
      input.value = lines.join('\n')
    })
    debug = { input, loadLog: () => tail.load(500) }
    return () => null
  })
  const view = testView(
    defineComponent(() => {
      preview = provideLogPreview(() => ({ ...source }), barrier)
      return () => h(child)
    })
  )
  view.mount()
  return {
    source,
    rows,
    track: preview.trackPathSave,
    applyNormalizedPath: preview.applyNormalizedPath,
    selector,
    debug,
    app: view.app,
  }
}

const response = {
  code: 200,
  data: { fileName: 'actual.log', lines: ['one', '', 'two'], truncated: false },
}

it('时间戳与规则调试按同一份草稿取首尾，路径变化清空预览并忽略迟到结果', async () => {
  read.mockReset().mockResolvedValue(response)
  const { source, rows, selector, debug, app } = editor()
  try {
    await selector.load(100)
    expect(read).toHaveBeenCalledWith(
      {
        scriptId: 'script',
        logPathFormat: '',
        mode: 'head',
        lines: 100,
      },
      undefined
    )
    expect(rows.value).toEqual(['one', 'two'])
    source.format = '%Y-%m-%d'
    expect(rows.value).toEqual([])
    await debug.loadLog()
    expect(read).toHaveBeenLastCalledWith(
      {
        scriptId: 'script',
        logPathFormat: source.format,
        mode: 'tail',
        lines: 500,
      },
      undefined
    )
    expect(debug.input.value).toBe('one\n\ntwo')
    let finish!: (result: typeof response) => void
    read.mockImplementationOnce(
      () =>
        new Promise(resolve => {
          finish = resolve
        })
    )
    const pending = debug.loadLog()
    await vi.waitFor(() => expect(finish).toBeDefined())
    source.path = 'different.log'
    finish(response)
    await pending
    expect(debug.input.value).toBe('')
  } finally {
    app.unmount()
  }
})

it('等待最近一次路径保存并阻止失败后读取旧文件，根目录联动保存成功后恢复', async () => {
  read.mockReset().mockResolvedValue(response)
  const { track, selector, debug, app } = editor()
  try {
    let finish!: (ok: boolean) => void
    const saving = track(
      new Promise(resolve => {
        finish = resolve
      })
    )
    const pending = selector.load(100)
    await Promise.resolve()
    expect(read).not.toHaveBeenCalled()
    finish(false)
    await Promise.all([saving, pending])
    expect(read).not.toHaveBeenCalled()
    await track(Promise.resolve(true), 'both')
    await track(Promise.resolve(false), 'root')
    await debug.loadLog()
    expect(read).not.toHaveBeenCalled()
    await track(Promise.resolve(true), 'both')
    await debug.loadLog()
    expect(debug.input.value).toBe('one\n\ntwo')
  } finally {
    app.unmount()
  }
})

it('打包页面按脚本获取本机短期预览凭据', async () => {
  read.mockReset().mockResolvedValue(response)
  const authorizeLocalTool = vi.fn().mockResolvedValue('proof')
  vi.stubGlobal('window', { electronAPI: { authorizeLocalTool } })
  vi.stubGlobal('location', { protocol: 'file:' })
  const { selector, app } = editor()
  try {
    await selector.load(100)
    expect(authorizeLocalTool).toHaveBeenCalledWith(
      'http://localhost',
      'general',
      'script',
      'log-preview'
    )
    expect(read).toHaveBeenCalledWith(expect.objectContaining({ scriptId: 'script' }), 'proof')
  } finally {
    app.unmount()
    vi.unstubAllGlobals()
  }
})

it('保存屏障内规范化日志路径仍完成本次加载，空缺格式交给后端读取', async () => {
  read.mockReset().mockResolvedValue(response)
  const { source, rows, selector, app, applyNormalizedPath } = editor(async () => {
    applyNormalizedPath(() => {
      source.path = 'C:\\logs\\run.log'
    })
  })
  try {
    source.path = 'C:/logs/run.log'
    source.format = null
    await selector.load(100)
    expect(rows.value).toEqual(['one', 'two'])
    expect(read.mock.calls[0][0].logPathFormat).toBeUndefined()
    source.path = 'C:/logs/new.log'
    expect(rows.value).toEqual([])
  } finally {
    app.unmount()
  }
})
