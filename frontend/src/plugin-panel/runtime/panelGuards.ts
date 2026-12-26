import type {
  PluginPanelContext,
  PluginPanelLeaveContext,
  PluginPanelLeaveGuard,
  PluginUiEditor,
} from '../contract'

export const PLUGIN_BEFORE_LEAVE_TIMEOUT_MS = 10_000

export interface PanelGuardRunnerOptions {
  pluginName: string
  pageId: string
  signal: AbortSignal
  isActive: () => boolean
  isWritable: () => boolean
  editor: () => PluginUiEditor
  confirm: (options: {
    signal: AbortSignal
    title: string
    description: string
    okText?: string
    cancelText?: string
    tone: 'danger' | 'info'
  }) => Promise<boolean>
  translate: (key: string) => string
}

export function createPanelGuardRunner(options: PanelGuardRunnerOptions) {
  const { pluginName, pageId, signal: teardownSignal, isActive, isWritable, editor, confirm, translate } =
    options
  const leaveGuards = new Map<PluginPanelLeaveGuard, boolean>()

  async function openConfirm(
    req: Parameters<PluginPanelContext['confirm']>[0],
    signal: AbortSignal,
    guardScoped = false
  ) {
    if (guardScoped && signal.aborted) return { confirmed: false }
    const current = editor()
    if (!isWritable() || current.busy) throw new Error(current.busy ? 'busy' : 'read_only')
    if (guardScoped) {
      await window.electronAPI?.windowFocus?.()
      if (!isWritable() || signal.aborted) return { confirmed: false }
    }
    const confirmed = await confirm({
      signal,
      title: req.title ?? pluginName,
      description: req.message,
      ...(req.confirmText !== undefined && { okText: req.confirmText }),
      ...(req.cancelText !== undefined && { cancelText: req.cancelText }),
      tone: req.danger ? 'danger' : 'info',
    })
    return { confirmed: isWritable() && !signal.aborted && confirmed }
  }

  async function runBeforeLeave(
    deadline = Date.now() + PLUGIN_BEFORE_LEAVE_TIMEOUT_MS,
    signal?: AbortSignal,
    scope: 'checkpoint' | 'leave' | 'all' = 'all'
  ) {
    if (!isActive() || signal?.aborted) return false
    for (const [guard, checkpoint] of [...leaveGuards]) {
      if (scope !== 'all' && checkpoint !== (scope === 'checkpoint')) continue
      if (signal?.aborted) return false
      if (!isActive() || !leaveGuards.has(guard)) continue
      const remainingMs = deadline - Date.now()
      if (remainingMs <= 0) {
        console.error('[usePluginUiRuntime] 插件离页守卫总耗时超时:', pluginName, pageId)
        editor().notify('error', translate('core.plugins.editorGuardTimeout'))
        return false
      }
      const guardAbort = new AbortController()
      const leaveContext: PluginPanelLeaveContext = {
        signal: guardAbort.signal,
        confirm: req => openConfirm(req, guardAbort.signal, true),
      }
      const allowed = await new Promise<boolean>(resolve => {
        let settled = false
        const finish = (ok: boolean) => {
          if (settled) return
          settled = true
          clearTimeout(timer)
          teardownSignal.removeEventListener('abort', onTeardown)
          signal?.removeEventListener('abort', onCancel)
          guardAbort.abort()
          resolve(isActive() && !signal?.aborted && ok !== false)
        }
        const onTeardown = () => finish(false)
        const onCancel = () => finish(false)
        const fallback = (error: unknown, timeout = false) => {
          if (settled) return
          console.error('[usePluginUiRuntime] 插件离页守卫失败:', pluginName, pageId, error)
          editor().notify(
            'error',
            translate(timeout ? 'core.plugins.editorGuardTimeout' : 'core.plugins.editorGuardFailed')
          )
          finish(false)
        }
        const timer = setTimeout(() => fallback(new Error('插件离页守卫超时'), true), remainingMs)
        teardownSignal.addEventListener('abort', onTeardown, { once: true })
        signal?.addEventListener('abort', onCancel, { once: true })
        void Promise.resolve()
          .then(() =>
            isActive() && !signal?.aborted && leaveGuards.has(guard)
              ? guard(leaveContext)
              : !signal?.aborted
          )
          .then(finish, fallback)
      })
      if (signal?.aborted) return false
      if (!allowed) return false
    }
    return true
  }

  function register(guard: PluginPanelLeaveGuard, opts?: { checkpoint?: boolean }) {
    if (!isActive() || typeof guard !== 'function') return () => {}
    leaveGuards.set(guard, opts?.checkpoint === true)
    return () => {
      leaveGuards.delete(guard)
    }
  }

  function clear() {
    leaveGuards.clear()
  }

  return { openConfirm, runBeforeLeave, register, clear }
}
