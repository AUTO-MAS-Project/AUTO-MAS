// @vitest-environment vue-client
import { afterEach, expect, it, vi } from 'vite-plus/test'
import { defineComponent, h, nextTick, reactive } from 'vue'
import { createI18n } from 'vue-i18n'
import { PathKind } from '@/api/models/PathKind'
import ScriptHooksFields from '@/components/blocks/internal/ScriptHooksFields.vue'
import type { DeclarativeHint } from '@/shared/composables/useDeclarativeOptions'
import { fire, testView } from '../../../tests/vueRenderer'
import DeclarativeField from './DeclarativeField.vue'

vi.mock('ant-design-vue', async importOriginal => ({
  ...(await importOriginal<typeof import('ant-design-vue')>()),
  message: { error: vi.fn() },
}))

afterEach(() => vi.unstubAllGlobals())

it.each(['game', 'script'] as const)('%s 路径控件跨桥保留文件筛选，取消时不提交', async kind => {
  const game = kind === 'game'
  const field = game ? 'path' : 'script_before_task'
  const extensions = ['exe', 'bat', 'cmd', 'com']
  const hint = reactive<DeclarativeHint>({
    field,
    component: 'path',
    path_kind: PathKind.FILE,
    path_extensions: extensions,
  })
  const originalPath = 'D:/existing.exe'
  const selectedPath = 'D:/fixtures/selected.exe'
  const selectedFolder = 'D:/fixtures/game'
  const result = vi.fn().mockResolvedValueOnce([]).mockResolvedValueOnce([selectedPath])
  const selectFile = vi.fn((filters?: unknown[]) => {
    // 模拟 Electron 传输边界：Vue Proxy 无法被克隆，普通数组保留筛选。
    const plain = structuredClone(filters)
    return result(plain)
  })
  const selectFolder = vi.fn().mockResolvedValue(selectedFolder)
  vi.stubGlobal('window', { electronAPI: { selectFile, selectFolder } })
  const update = vi.fn()
  const commit = vi.fn()
  const handlers = { 'onUpdate:value': update, onCommit: commit }
  const view = testView(
    defineComponent(
      () => () =>
        game
          ? h(DeclarativeField, {
              ...handlers,
              group: 'creation',
              namespace: '',
              scope: 'game',
              hint,
              value: originalPath,
              options: [],
            })
          : h(ScriptHooksFields, {
              ...handlers,
              values: { [field]: originalPath },
              errors: {},
              hints: [hint],
            })
    )
  )
  view.stub({
    AForm: 'form',
    AFormItem: 'div',
    ASpaceCompact: 'div',
    AInput: 'input',
    AButton: 'button',
  })
  view.app.use(createI18n({ legacy: false, locale: 'en', missingWarn: false, fallbackWarn: false }))
  view.mount()
  const clickPicker = (label: string) =>
    fire(
      view.all().find(node => node.tag === 'button' && node.props['aria-label'] === label)!,
      'onClick'
    )
  const address = game ? [] : ['info', field]
  try {
    await clickPicker('core.comp.pickFile')
    expect(result).toHaveBeenCalledExactlyOnceWith([{ name: field, extensions }])
    expect(update).not.toHaveBeenCalled()
    expect(commit).not.toHaveBeenCalled()
    expect(view.find('input')?.props.value).toBe(originalPath)

    await clickPicker('core.comp.pickFile')
    await vi.waitFor(() => expect(update).toHaveBeenCalledExactlyOnceWith(...address, selectedPath))
    expect(commit).toHaveBeenCalledExactlyOnceWith(...address)

    hint.path_extensions = []
    result.mockResolvedValueOnce([])
    await clickPicker('core.comp.pickFile')
    expect(result).toHaveBeenLastCalledWith(undefined)
    expect(update).toHaveBeenCalledOnce()
    expect(commit).toHaveBeenCalledOnce()

    hint.path_kind = PathKind.FOLDER
    hint.path_extensions = extensions
    await nextTick()
    await clickPicker('core.edit.pickDirectory')
    expect(selectFolder).toHaveBeenCalledOnce()
    expect(selectFile).toHaveBeenCalledTimes(3)
    expect(update.mock.calls).toEqual([
      [...address, selectedPath],
      [...address, selectedFolder],
    ])
    expect(commit.mock.calls).toEqual([address, address])
  } finally {
    view.app.unmount()
  }
})
