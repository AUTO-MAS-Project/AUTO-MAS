import { inject, onScopeDispose, provide, ref, watch, type InjectionKey } from 'vue'
import { message } from 'ant-design-vue'
import { LogPreviewIn, OpenAPI, Service } from '@/api'
import { translate as t } from '@/platform/i18n'

type Source = () => {
  scriptId: string
  path?: string | null
  root?: string | null
  format?: string | null
}

const previewKey: InjectionKey<ReturnType<typeof createLogPreview>> = Symbol('generalLogPreview')

function createLogPreview(source: Source, barrier: () => Promise<void>) {
  let rootSaved = Promise.resolve(true)
  let pathSaved = Promise.resolve(true)

  // 只包住保存后的同步赋值，等待回读期间用户的真实编辑仍应作废旧请求。
  let normalizing = false
  function applyNormalizedPath(write: () => void) {
    normalizing = true
    try {
      write()
    } finally {
      normalizing = false
    }
  }

  function onChange(reset: () => void) {
    watch(
      source,
      (next, prev) => {
        if (
          next.scriptId !== prev.scriptId ||
          next.format !== prev.format ||
          (!normalizing && (next.path !== prev.path || next.root !== prev.root))
        )
          reset()
      },
      { flush: 'sync' }
    )
  }

  // 根目录联动会同时写日志路径；仅等队列清空无法区分已保存与保存失败。
  function track(save: Promise<boolean>, fields: 'root' | 'log' | 'both' = 'log') {
    if (fields !== 'log') rootSaved = save
    if (fields !== 'root') pathSaved = save
    return save
  }

  async function read(mode: LogPreviewIn.mode, lines: number, current: () => boolean) {
    const { scriptId, format } = source()
    const saves = [rootSaved, pathSaved]
    await barrier()
    const saved = await Promise.all(saves)
    if (!current()) return
    if (saved.includes(false)) {
      message.error(t('core.edit.previewSaveFailed'))
      return
    }
    const proof =
      globalThis.location?.protocol === 'file:'
        ? await window.electronAPI?.authorizeLocalTool?.(
            OpenAPI.BASE,
            'general',
            scriptId,
            'log-preview'
          )
        : undefined
    if (!current()) return
    const response = await Service.previewGeneralLogApiScriptsGeneralLogPreviewPost(
      {
        scriptId,
        mode,
        lines,
        logPathFormat: format ?? undefined,
      },
      proof ?? undefined
    )
    if (!current()) return
    if (response.code !== 200 || !response.data) {
      const reasons = new Map([
        ['noMatch', 'core.edit.previewNoMatch'],
        ['format', 'core.edit.previewFormat'],
        ['limit', 'core.edit.previewLimit'],
        ['missing', 'core.edit.previewMissing'],
      ])
      message.error(t(reasons.get(response.message ?? '') ?? 'core.edit.previewFailed'))
      return
    }
    return response.data
  }
  return { onChange, track, read, applyNormalizedPath }
}

export function provideLogPreview(source: Source, barrier: () => Promise<void>) {
  const preview = createLogPreview(source, barrier)
  provide(previewKey, preview)
  return { trackPathSave: preview.track, applyNormalizedPath: preview.applyNormalizedPath }
}

export function useGeneralLogPreview(mode: 'head' | 'tail', apply: (rows: string[]) => void) {
  const preview = inject(previewKey)!
  const loading = ref(false)
  let generation = 0
  function reset() {
    generation++
    loading.value = false
    apply([])
  }
  preview.onChange(reset)
  onScopeDispose(() => {
    generation++
  })

  async function load(lines: number) {
    const id = ++generation
    const current = () => generation === id
    loading.value = true
    try {
      const data = await preview.read(
        mode === 'head' ? LogPreviewIn.mode.HEAD : LogPreviewIn.mode.TAIL,
        lines,
        current
      )
      if (!current() || !data) return
      const rows = mode === 'head' ? data.lines.filter(line => line.trim()) : data.lines
      apply(mode === 'head' ? rows.slice(0, 50) : rows)
      if (!rows.length) {
        message.warning(t('core.edit.logFileEmptyCould'))
        return
      }
      const truncated = data.truncated || (mode === 'head' && rows.length > 50)
      const key = truncated ? 'core.edit.previewTruncated' : 'core.edit.previewLoaded'
      message.success(t(key, { name: data.fileName }))
    } catch {
      if (current()) message.error(t('core.edit.previewFailed'))
    } finally {
      if (current()) loading.value = false
    }
  }
  return { loading, load }
}
