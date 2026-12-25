import { adapterUpdateOutcome } from '@/platform/telemetry/adapterAnalytics'
import {
  analyticsScriptType,
  beginAnalyticsOperation,
  getAnalyticsScriptType,
} from '@/platform/telemetry/analytics'
import { apiOutcome } from '@/platform/telemetry/featureAnalytics'
import type { PluginPanelRequestResult, PluginUiEditor, PluginUiTarget } from '../contract'

const requestMethods = new Set(['GET', 'POST', 'PUT', 'DELETE', 'PATCH'])
const hostPluginNamespaces = new Set(['installation', 'options', 'registry'])
const isRecord = (value: unknown): value is Record<string, unknown> =>
  !!value && typeof value === 'object' && Object.getPrototypeOf(value) === Object.prototype

export function validRequestPath(path: unknown): path is string {
  if (typeof path !== 'string' || !path.startsWith('/') || path.startsWith('//')) return false
  const [pathname] = path.split('?')
  let decoded: string
  try {
    decoded = decodeURIComponent(pathname)
  } catch {
    return false
  }
  const parts = decoded.split('/')
  if (parts.some(part => part === '.' || part === '..')) return false
  if (parts[1]?.toLowerCase() === 'ui') return false
  return true
}

/** 存量兼容：hsr_adapter 的历史安装授权分支（待对应迁移移除）。 */
async function authorizeLegacyHsrInstall(
  base: string,
  pluginName: string,
  activationId: string,
  pageId: string,
  target: PluginUiTarget,
  method: string,
  path: string,
  body: unknown,
  writable: () => boolean
) {
  if (pluginName !== 'hsr_adapter' || path !== '/install-engine') return undefined
  if (
    pageId !== 'installation' ||
    target.kind !== 'script' ||
    !target.scriptId ||
    !isRecord(body) ||
    !['M7A', 'SRA'].includes(String(body.engine)) ||
    method !== 'POST' ||
    !writable() ||
    document.hidden
  ) {
    throw new Error('unavailable')
  }
  const proof = await window.electronAPI?.authorizeLocalTool?.(
    base,
    pluginName,
    activationId,
    `installation:${target.scriptId}:${body.engine}:${body.automatic === true ? 'automatic' : 'manual'}`
  )
  if (!proof || !writable() || document.hidden) throw new Error('local_tool_unavailable')
  return proof
}

/** 存量兼容：适配器引导操作的匿名遥测归类。 */
function matchLegacySetupOperation(method: string, path: string, pageId: string, body: unknown) {
  if (method === 'POST' && path === '/config/create-recommended') {
    return { operation_kind: 'template', engine_kind: 'unknown' } as const
  }
  if (method === 'GET' && path.split('?')[0] === '/discover') {
    return { operation_kind: 'discover_path', engine_kind: 'unknown' } as const
  }
  if (
    pageId === 'installation' &&
    method === 'POST' &&
    path === '/update' &&
    isRecord(body) &&
    (body.engine === 'M7A' || body.engine === 'SRA') &&
    (body.action === 'check' || body.action === 'apply')
  ) {
    return {
      operation_kind: body.action === 'check' ? 'update_check' : 'update',
      engine_kind: body.engine,
      action: body.action,
    } as const
  }
  if (pageId === 'account' && method === 'POST' && path === '/cloud-login') {
    return { operation_kind: 'login', engine_kind: 'unknown' } as const
  }
  return null
}

export interface PanelRequesterOptions {
  base: string
  pluginName: string
  activationId: string
  pageId: string
  target: PluginUiTarget
  tool: boolean
  signal: AbortSignal
  isActive: () => boolean
  isWritable: () => boolean
  editor: () => PluginUiEditor
}

export function createPanelRequester(options: PanelRequesterOptions) {
  const { base, pluginName, activationId, pageId, target, tool, signal, isActive, isWritable, editor } =
    options

  return async function doRequest(
    rawMethod: string,
    path: string,
    body?: unknown,
    localTool = false
  ): Promise<PluginPanelRequestResult> {
    const method = rawMethod.toUpperCase()
    if (
      !requestMethods.has(method) ||
      !validRequestPath(path) ||
      (method === 'GET' && body !== undefined) ||
      hostPluginNamespaces.has(pluginName)
    ) {
      throw new Error('invalid_params')
    }
    if (method !== 'GET' && method !== 'POST' && !isWritable()) throw new Error('read_only')

    const setupOperation = matchLegacySetupOperation(method, path, pageId, body)
    const setupEvent = setupOperation ? beginAnalyticsOperation('adapter_setup_finished') : null
    let setupOutcome: ReturnType<typeof adapterUpdateOutcome> = 'unknown'
    let found = false
    let outcome: ReturnType<typeof apiOutcome> | 'unknown' = 'unknown'

    try {
      let proof: string | null | undefined = await authorizeLegacyHsrInstall(
        base,
        pluginName,
        activationId,
        pageId,
        target,
        method,
        path,
        body,
        isWritable
      )
      if (!proof && localTool) {
        if (!tool || document.hidden) throw new Error('local_tool_unavailable')
        proof = await window.electronAPI?.authorizeLocalTool?.(
          base,
          pluginName,
          activationId,
          pageId
        )
        if (!proof || !isActive() || document.hidden) throw new Error('local_tool_unavailable')
      }

      const response = await fetch(`${base}/api/plugin/${encodeURIComponent(pluginName)}${path}`, {
        method,
        redirect: 'error',
        headers: {
          ...(proof && { 'X-MAS-Local-Tool': proof }),
          'X-Plugin-Ui-Provider': pluginName,
          'X-Plugin-Ui-Activation': activationId,
          'X-Plugin-Ui-Page': pageId,
          ...(target.scriptId && { 'X-Plugin-Ui-Script': target.scriptId }),
          ...(target.userId && { 'X-Plugin-Ui-User': target.userId }),
          ...(body !== undefined && { 'Content-Type': 'application/json' }),
        },
        signal,
        ...(proof && { cache: 'no-store' as RequestCache }),
        body: body === undefined ? undefined : JSON.stringify(body),
      })
      const text = await response.text()
      let data: unknown
      try {
        data = JSON.parse(text)
      } catch {
        data = text
      }
      if (isRecord(data) && typeof data.code === 'number') {
        outcome = apiOutcome({ code: data.code })
        if (
          setupOperation &&
          (setupOperation.operation_kind === 'update_check' ||
            setupOperation.operation_kind === 'update')
        ) {
          const result = isRecord(data.data) ? data.data : {}
          setupOutcome = adapterUpdateOutcome(
            {
              code: data.code,
              data: {
                checked: result.checked === true,
                updated: result.updated === true,
                update_available: result.update_available === true,
              },
            },
            setupOperation.action
          )
        } else if (setupOperation?.operation_kind === 'login') {
          const loggedIn = isRecord(data.data) ? data.data.logged_in : undefined
          setupOutcome =
            data.code !== 200
              ? apiOutcome({ code: data.code })
              : loggedIn === true
                ? 'success'
                : loggedIn === false
                  ? 'failure'
                  : 'unknown'
        }
      }
      found = isRecord(data) && Array.isArray(data.data) && data.data.length > 0
      return { ok: response.ok, status: response.status, data }
    } finally {
      if (setupEvent && setupOperation) {
        setupEvent.finish({
          script_type: analyticsScriptType(
            editor().scriptType ?? getAnalyticsScriptType(target.scriptId ?? '')
          ),
          operation_kind: setupOperation.operation_kind,
          engine_kind: setupOperation.engine_kind,
          outcome:
            setupOperation.operation_kind === 'template'
              ? outcome
              : setupOperation.operation_kind === 'discover_path'
                ? outcome === 'success'
                  ? found
                    ? 'success'
                    : 'not_found'
                  : 'unknown'
                : setupOutcome,
        })
      }
    }
  }
}
