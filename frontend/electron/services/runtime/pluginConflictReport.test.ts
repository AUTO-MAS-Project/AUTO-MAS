import { describe, expect, it } from 'vite-plus/test'
import { candidateConflictReport, type ConflictPlugin } from './pluginConflictReport'
import type { RuntimeResultEvent } from './protocol'

const operationId = '01K9T7E000A1B2C3D4E5F6G7H8'
const plugins: ConflictPlugin[] = [
  {
    pluginName: 'adapter_a',
    packageName: 'auto-mas-adapter-a',
    displayName: 'Adapter A',
    installedVersion: '1.0',
    effectiveSpecifier: 'auto-mas-adapter-a>=1.0',
    requiresDist: ['auto-mas-core==5.10.0b1'],
    dependents: ['adapter_b'],
    affectedData: { scripts: 2, plans: 1, games: 0 },
  },
  {
    pluginName: 'adapter_b',
    packageName: 'auto-mas-adapter-b',
    displayName: 'Adapter B',
    installedVersion: '2.0',
    effectiveSpecifier: 'auto-mas-adapter-b>=2.0',
    requiresDist: ['auto-mas-adapter-a>=1.0'],
    dependents: [],
    affectedData: { scripts: 0, plans: 0, games: 0 },
  },
]

const failure = {
  type: 'result',
  protocol: 1,
  operationId,
  sequence: 2,
  timestamp: '2026-12-08T02:00:01Z',
  success: false,
  code: 'DEPENDENCY_UNSOLVABLE',
  stage: 'candidate.solve',
  status: 'failed',
  message: '当前依赖组合无可行解',
  retryable: false,
  remediation: [],
  details: { operationId, outcome: 'unsolvable' },
} satisfies RuntimeResultEvent

const attempt = {
  tool: 'uv',
  status: 'unsolvable',
  queryIncomplete: false,
  stderr:
    'Because there is no version of auto_mas.adapter_a>=1.0 that depends on auto-mas-core==5.10.0b1, the requirements are unsatisfiable.',
}
const evidence = {
  schemaVersion: 1,
  operationId,
  outcome: 'unsolvable',
  sourceAttempts: [attempt],
}

describe('联合求解冲突报告', () => {
  it('共享库版本发生冲突时列出两边的约束与依赖者', () => {
    const local = plugins.map((plugin, index) => ({
      ...plugin,
      requiresDist: [`shared-lib==${index + 1}.0`],
    }))
    const report = candidateConflictReport(
      failure,
      operationId,
      {
        ...evidence,
        sourceAttempts: [
          {
            ...attempt,
            stderr:
              'Because auto-mas-adapter-a depends on shared-lib==1.0 and auto-mas-adapter-b depends on shared-lib==2.0, your requirements are unsatisfiable.',
          },
        ],
      },
      local
    )
    expect(report?.conflicts.find(row => row.packageName === 'shared-lib')).toEqual({
      packageName: 'shared-lib',
      requirements: ['shared-lib==1.0', 'shared-lib==2.0'],
      dependents: ['Adapter A', 'Adapter B'],
      reason: undefined,
    })
  })
  it('把无解包匹配到本地插件、约束、依赖者和受影响数据', () => {
    expect(candidateConflictReport(failure, operationId, evidence, plugins)).toMatchObject({
      operationId,
      outcome: 'unsolvable',
      conflicts: [
        {
          displayName: 'Adapter A',
          reason: 'missing_version',
          requirements: ['auto-mas-adapter-a>=1.0', 'auto-mas-core==5.10.0b1'],
          dependents: ['Adapter B'],
          affectedData: { scripts: 2, plans: 1, games: 0 },
        },
      ],
    })
  })

  it('跨来源原因不一致时只显示关联插件，不断言缺少配套版本', () => {
    const mixed = {
      ...evidence,
      sourceAttempts: [
        attempt,
        { ...attempt, stderr: 'auto-mas-adapter-a has incompatible requirements' },
      ],
    }
    const report = candidateConflictReport(failure, operationId, mixed, plugins)
    expect(report?.conflicts).toHaveLength(1)
    expect(report?.conflicts[0]?.reason).toBeUndefined()
  })

  it('配套依赖没有本地插件条目时，仍显示缺包及其本地直接依赖者', () => {
    const missingCore = {
      ...evidence,
      sourceAttempts: [
        {
          ...attempt,
          stderr: 'Because auto-mas-core was not found in the package registry.',
        },
      ],
    }
    expect(candidateConflictReport(failure, operationId, missingCore, plugins)?.conflicts).toEqual([
      {
        packageName: 'auto-mas-core',
        requirements: ['auto-mas-core==5.10.0b1'],
        dependents: ['Adapter A'],
        reason: 'missing_version',
      },
    ])
  })

  it('显示单个插件与宿主版本约束的冲突，并识别 uv 的缺包措辞', () => {
    const mismatch = {
      ...evidence,
      sourceAttempts: [
        {
          ...attempt,
          stderr:
            'Because auto-mas-adapter-a depends on auto-mas-core==5.10.0b1 and the host requires auto-mas-core==5.9.0.',
        },
      ],
    }
    const report = candidateConflictReport(failure, operationId, mismatch, plugins, [
      'auto-mas-core==5.9.0',
    ])
    expect(report?.conflicts).toContainEqual(
      expect.objectContaining({
        packageName: 'auto-mas-core',
        requirements: ['auto-mas-core==5.10.0b1', 'auto-mas-core==5.9.0'],
        dependents: ['Adapter A', 'AUTO-MAS'],
      })
    )
    const missing = {
      ...evidence,
      sourceAttempts: [
        { ...attempt, stderr: 'Because no versions of auto-mas-core match ==5.10.0b1.' },
      ],
    }
    expect(
      candidateConflictReport(failure, operationId, missing, plugins)?.conflicts
    ).toContainEqual(
      expect.objectContaining({ packageName: 'auto-mas-core', reason: 'missing_version' })
    )
  })

  it.each(['aliyun', 'pypi'])('以最终确认的 %s 冲突为准，忽略此前的缺包提示和失败输出', source => {
    const report = candidateConflictReport(
      failure,
      operationId,
      {
        ...evidence,
        sourceAttempts: [
          {
            ...attempt,
            queryIncomplete: true,
            source: source === 'pypi' ? 'aliyun' : 'pypi',
            indexUrl:
              source === 'pypi'
                ? 'https://mirrors.aliyun.com/pypi/simple/'
                : 'https://pypi.org/simple/',
            stderr: 'Because auto-mas-adapter-b was not found in the package registry.',
          },
          {
            ...attempt,
            source,
            indexUrl:
              source === 'pypi'
                ? 'https://pypi.org/simple/'
                : 'https://mirrors.aliyun.com/pypi/simple/',
            stderr: 'Because auto-mas-adapter-a requires something incompatible.',
          },
          {
            ...attempt,
            source: 'ustc',
            queryIncomplete: true,
            status: 'tool_error',
            httpStatus: 403,
            stderr: 'private auto-mas-adapter-b',
          },
        ],
      },
      plugins
    )
    expect(report?.conflicts.map(row => row.displayName)).toEqual(['Adapter A'])
    expect(report?.diagnostics).toBeUndefined()
    expect(JSON.stringify(report)).not.toContain('private')
  })

  it('官方索引不可用时保留其他来源完整的插件冲突', () => {
    const report = candidateConflictReport(
      failure,
      operationId,
      {
        ...evidence,
        sourceAttempts: [
          {
            ...attempt,
            source: 'pypi',
            indexUrl: 'https://pypi.org/simple',
            queryIncomplete: true,
            status: 'tool_error',
            httpStatus: 403,
            stderr: 'auto-mas-adapter-b',
          },
          {
            ...attempt,
            source: 'aliyun',
            stderr: 'auto-mas-adapter-a conflicts with auto-mas-adapter-b',
          },
        ],
      },
      plugins
    )
    expect(report?.conflicts.map(row => row.displayName)).toEqual(['Adapter A', 'Adapter B'])
    expect(report?.diagnostics).toBeUndefined()
  })

  it('全部查询失败才显示来源分类，原始地址不送到界面', () => {
    const result = {
      ...failure,
      code: 'UV_METADATA_READ_FAILED',
      details: { operationId, outcome: 'query_incomplete' },
    }
    const report = candidateConflictReport(
      result,
      operationId,
      {
        ...evidence,
        outcome: 'query_incomplete',
        sourceAttempts: [
          {
            tool: 'uv',
            source: 'ustc',
            status: 'tool_error',
            queryIncomplete: true,
            httpStatus: 403,
            indexUrl: 'private address',
          },
          { tool: 'uv', source: 'private mirror', status: 'network_error', queryIncomplete: true },
        ],
      },
      plugins
    )
    expect(report?.outcome).toBe('query_incomplete')
    expect(report?.conflicts).toEqual([])
    expect(report?.diagnostics?.sources).toEqual([
      { source: 'ustc', reason: 'access', httpStatus: 403 },
      { source: 'other', reason: 'network' },
    ])
    expect(JSON.stringify(report)).not.toContain('private')
  })

  it('查询未完成只提示重试，忽略同一操作留下的旧无解证据', () => {
    const result = {
      ...failure,
      code: 'UV_METADATA_READ_FAILED',
      details: { operationId, outcome: 'query_incomplete' },
    } satisfies RuntimeResultEvent
    expect(candidateConflictReport(result, operationId, evidence, plugins)).toMatchObject({
      outcome: 'query_incomplete',
      retryable: true,
      conflicts: [],
    })
  })

  it.each(['candidate.prepare', 'candidate.verify'])('保留 %s 的实际失败阶段', stage => {
    const result = {
      ...failure,
      stage,
      code: 'CANDIDATE_VERIFY_FAILED',
      details: {},
    } satisfies RuntimeResultEvent
    expect(candidateConflictReport(result, operationId, evidence, plugins)).toMatchObject({
      operationId,
      stage,
      code: 'CANDIDATE_VERIFY_FAILED',
      outcome: 'failed',
      retryable: false,
      conflicts: [],
    })
    expect(
      candidateConflictReport({ ...result, status: 'cancelled' }, operationId, evidence, plugins)
    ).toBeUndefined()
  })

  it('证据编号不一致或没有完整来源时不展示包明细', () => {
    const differentOperation = { ...evidence, operationId: 'another-operation' }
    const incomplete = {
      ...evidence,
      sourceAttempts: [{ ...attempt, queryIncomplete: true }],
    }
    expect(
      candidateConflictReport(failure, operationId, differentOperation, plugins)?.conflicts
    ).toEqual([])
    expect(candidateConflictReport(failure, operationId, incomplete, plugins)?.conflicts).toEqual(
      []
    )
  })
})

it('单一下游要求已排除的缺失包时保留来源，证据没有提及的排除项不推断', () => {
  const report = candidateConflictReport(
    failure,
    operationId,
    evidence,
    [plugins[1]],
    [],
    ['auto-mas-adapter-a', 'unknown']
  )
  expect(report?.conflicts).toContainEqual(
    expect.objectContaining({ packageName: 'auto-mas-adapter-a', dependents: ['Adapter B'] })
  )
  expect(report?.conflicts.some(row => row.packageName === 'unknown')).toBe(false)
})
