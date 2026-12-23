const reasons = ['access', 'limited', 'network', 'artifact', 'tool'] as const
type Reason = (typeof reasons)[number]
export type SolveDiagnostics = {
  sources: { source: string; reason: Reason; httpStatus?: number }[]
  references: { plugin: string; dependent: string }[]
}

function httpCode(code: unknown) {
  return typeof code === 'number' && Number.isInteger(code) && code >= 400 && code < 600
    ? code
    : undefined
}

// 证据里还包括原始输出与 URL。仅发送已知来源、错误类别及状态码。
function safeSource(key: unknown) {
  return typeof key === 'string' &&
    ['pypi', 'aliyun', 'tsinghua', 'ustc', 'tencent', 'huawei'].includes(key)
    ? key
    : 'other'
}

export function solveDiagnostics(
  evidence: unknown,
  operationId: string
): SolveDiagnostics | undefined {
  const record = evidence as Record<string, unknown> | null
  if (
    record?.schemaVersion !== 1 ||
    record.operationId !== operationId ||
    record.outcome !== 'query_incomplete' ||
    !Array.isArray(record.sourceAttempts)
  )
    return
  const sources: SolveDiagnostics['sources'] = []
  for (const attempt of record.sourceAttempts.slice(0, 16)) {
    if (attempt?.tool !== 'uv' || attempt.queryIncomplete !== true) continue
    const code = httpCode(attempt.httpStatus)
    let reason: Reason
    if (code === 401 || code === 403) reason = 'access'
    else if (code === 429) reason = 'limited'
    else if (code || attempt.status === 'network_error') reason = 'network'
    else if (attempt.status === 'tool_error') reason = 'tool'
    else reason = 'artifact'
    sources.push({ source: safeSource(attempt.source), reason, ...(code && { httpStatus: code }) })
  }
  return sources.length ? { sources, references: [] } : undefined
}

/** 重新打开启动修复页时从磁盘恢复，不透传未知字段。 */
export function readSolveDiagnostics(value: unknown): SolveDiagnostics | undefined {
  const data = value as Record<string, unknown> | null
  if (!Array.isArray(data?.sources) || !Array.isArray(data.references)) return
  const sources = data.sources.slice(0, 16).flatMap(item => {
    const reason = reasons.find(key => key === item?.reason)
    return reason
      ? [{ source: safeSource(item.source), reason, httpStatus: httpCode(item.httpStatus) }]
      : []
  })
  const valid = (name: unknown): name is string =>
    typeof name === 'string' && /^[a-z0-9][a-z0-9_.-]{0,199}$/i.test(name)
  const references = data.references.flatMap(item =>
    valid(item?.plugin) && valid(item?.dependent)
      ? [{ plugin: item.plugin, dependent: item.dependent }]
      : []
  )
  return sources.length ? { sources, references } : undefined
}
