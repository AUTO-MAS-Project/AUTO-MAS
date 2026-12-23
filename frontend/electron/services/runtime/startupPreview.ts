import { createHash } from 'node:crypto'
import { readFile } from 'node:fs/promises'
import { join } from 'node:path'
import { parse } from 'smol-toml'
import { validVersion } from './releaseRegistry'
import type { RuntimeSolverInput } from './client'
import type { LocalSource, SolverInputPreview } from './solverInputPreview'
import { installedSnapshot, readReleaseRegistry } from './releaseRegistry'
import { releasePreview } from './releaseCatalog'

// 只绑定该提交的宿主材料。插件集合、撤包结论和允许卸载的条目每轮重读。
export function hostInputDigest(input: RuntimeSolverInput) {
  const { target, hostDependencies, hostConstraints, sources } = input
  return createHash('sha256')
    .update(JSON.stringify([target, hostDependencies, hostConstraints, sources]))
    .digest('hex')
}

async function readHostInput(
  source: LocalSource,
  target: RuntimeSolverInput['target'],
  signal?: AbortSignal
) {
  if (source.releaseInput) return source.releaseInput
  const { appRoot, hostOperationId: id } = source
  if (id && /^[0-7][0-9A-HJKMNP-TV-Z]{25}$/.test(id)) {
    const raw = await readFile(join(appRoot, 'runtime-state/operations', id, 'solver-input.json'), {
      encoding: 'utf8',
      signal,
    }).catch((error: NodeJS.ErrnoException) => {
      if (error.code !== 'ENOENT') throw error
    })
    if (raw) {
      const input: RuntimeSolverInput = JSON.parse(raw)
      if (
        input.operationId === id &&
        input.target?.targetSourceCommit === target.targetSourceCommit &&
        source.hostDigest &&
        hostInputDigest(input) === source.hostDigest
      )
        return input
    }
  }
  // 旧安装没有交接摘要时，仅可使用同一发行提交且通过安装清单校验的宿主材料。
  const name = 'resources/preset/solver-input.json'
  const manifest = JSON.parse(
    await readFile(join(appRoot, 'resources/preset/release.json'), { encoding: 'utf8', signal })
  )
  if (
    manifest.sourceCommit !== target.targetSourceCommit ||
    manifest.appVersion !== target.appVersion
  )
    return
  const bytes = await readFile(join(appRoot, name), { signal })
  if (createHash('sha256').update(bytes).digest('hex') !== manifest.sha256?.[name]) return
  return JSON.parse(bytes.toString('utf8')) as RuntimeSolverInput
}

export async function readLocalPackages(source: LocalSource, signal?: AbortSignal) {
  if (source.snapshot) return source.snapshot
  const retained = source.retained ?? (await readReleaseRegistry(source.dataRoot)) ?? []
  const site =
    source.hostSite ??
    join(
      source.appRoot,
      'runtime/environment/venv',
      process.platform === 'win32' ? 'Lib/site-packages' : 'lib/python3.12/site-packages'
    )
  // 首装或保留登记重建时没有可复用的旧环境。
  source.snapshot =
    source.retained && source.releaseInput
      ? { installed: retained, packages: {} }
      : await installedSnapshot(site, source.dataRoot, retained, signal)
  return source.snapshot
}

// 热更约束以 Runtime 已核实的目标源码为准。发行预置已将这些下限写入 hostConstraints。
async function projectMinimums(
  source: LocalSource,
  request: Readonly<Record<string, unknown>>,
  signal?: AbortSignal
) {
  if (source.releaseInput || (!source.stagedSourceRoot && !source.hostDigest)) return
  const project =
    typeof request.pyprojectToml === 'string'
      ? request.pyprojectToml
      : await readFile(join(source.stagedSourceRoot ?? source.repoRoot, 'pyproject.toml'), {
          encoding: 'utf8',
          signal,
        })
  const { tool } = parse(project) as {
    tool?: { 'auto-mas'?: { 'config-signal-minimums'?: Record<string, string> } }
  }
  const minimums = tool?.['auto-mas']?.['config-signal-minimums']
  if (
    minimums &&
    (typeof minimums !== 'object' ||
      Array.isArray(minimums) ||
      !Object.values(minimums).every(validVersion))
  )
    throw new Error('目标源码中的插件版本下限无效')
  return minimums
}

export async function localPreview(
  source: LocalSource,
  request: Readonly<Record<string, unknown>>,
  signal?: AbortSignal
): Promise<SolverInputPreview> {
  const target = request.target as RuntimeSolverInput['target']
  const input = await readHostInput(source, target, signal)
  if (
    !input?.target ||
    input.target.appVersion !== target.appVersion ||
    input.target.targetSourceCommit !== target.targetSourceCommit ||
    input.target.platform !== target.platform ||
    (target.sdkVersion && input.target.sdkVersion !== target.sdkVersion) ||
    (target.pythonVersion && input.target.pythonVersion !== target.pythonVersion) ||
    !Array.isArray(input.hostDependencies) ||
    !Array.isArray(input.hostConstraints)
  )
    return {
      status: 'error',
      code: 'TARGET_HOST_METADATA_MISSING',
      message: '缺少与目标提交一致的宿主依赖，请重新检查更新',
      retryable: true,
    }
  const { installed, packages } = await readLocalPackages(source, signal)
  signal?.throwIfAborted()
  try {
    const minimums = await projectMinimums(source, request, signal)
    const preview = releasePreview(input, request, installed, source.dataRoot, minimums)
    if (preview.status === 'ok') {
      preview.installedPackages = { ...preview.installedPackages, ...packages }
      preview.baselineSdkVersion = source.baselineSdkVersion
    }
    return preview
  } catch (error) {
    signal?.throwIfAborted()
    return {
      status: 'error',
      code: 'CORRUPT_CONFIG',
      message: error instanceof Error ? error.message : '无法核对已有配置的影响范围',
      retryable: true,
    }
  }
}
