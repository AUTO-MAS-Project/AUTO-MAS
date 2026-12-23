import { expect, it } from 'vite-plus/test'
import type {
  ConflictPlugin,
  PluginBatchSelection,
} from '../../../electron/services/runtime/pluginConflictReport'
import { batchFailureReport, failureKind } from '../../components/app/pluginFailure'
import { pluginBatchRows } from './pluginBatchModel'

const plugin: ConflictPlugin = {
  pluginName: 'demo',
  displayName: 'Demo',
  packageName: 'Auto_MAS.Demo',
  installedVersion: '1.0',
  affectedData: null,
  effectiveSpecifier: null,
  requiresDist: [],
  dependents: [],
}
const draft: PluginBatchSelection = {
  installs: [
    { uid: 'catalog-demo', pluginName: 'demo', packageName: 'auto-mas-demo', version: '3.0' },
  ],
  uninstalls: ['old'],
}

it('确认页只展示锁定版本，区分未知影响、缺失元数据的卸载和普通依赖', () => {
  const rows = pluginBatchRows([], draft, {
    operationId: 'preview',
    choices: [plugin],
    changes: {
      uninstalls: ['old'],
      resolved: [
        { packageName: 'auto-mas-demo', version: '2.0' },
        { packageName: 'lib', version: '5.0' },
      ],
      removed: [{ packageName: 'previous-lib', version: '4.0' }],
    },
  })
  expect(rows.items).toMatchObject([
    { name: 'Demo', action: 'update', previous: '1.0', next: '2.0', affectedData: null },
    { name: 'old', action: 'uninstall' },
  ])
  expect(rows.dependencies).toEqual([{ packageName: 'lib', version: '5.0' }])
  expect(rows.removed).toEqual([{ packageName: 'previous-lib', version: '4.0' }])
})
it('旧冲突报告不重复列出已改为安装的插件，保留候选之外的原卸载项', () => {
  const rows = pluginBatchRows([], { ...draft, uninstalls: ['old', 'other'] }, undefined, {
    outcome: 'unsolvable',
    stage: 'candidate.solve',
    retryable: false,
    message: 'conflict',
    choices: [
      plugin,
      { ...plugin, pluginName: 'other', packageName: 'other', displayName: 'Other' },
    ],
    conflicts: [{ packageName: 'auto_mas_demo', requirements: ['lib<2'], dependents: [] }],
  })
  expect(rows.items).toMatchObject([
    { pluginName: 'demo', next: '3.0', issue: { requirements: ['lib<2'] } },
    { pluginName: 'old' },
  ])
  expect(rows.optional.map(p => p.pluginName)).toEqual(['other'])
  expect(rows.uninstalls).toEqual(['old', 'other'])
})

it('冲突中只优先展示所选与涉及的插件，引用提示不扩大卸载范围', () => {
  const selection = { installs: [], uninstalls: ['demo'] }
  const choices = [
    { ...plugin, pluginName: 'other', packageName: 'other' },
    { ...plugin, dependents: ['child'] },
    { ...plugin, pluginName: 'child', packageName: 'child' },
  ]
  const report = batchFailureReport(
    {
      outcome: 'unsolvable',
      stage: 'candidate.solve',
      retryable: false,
      message: 'conflict',
      choices,
      conflicts: choices.slice(1).map(p => ({
        pluginName: p.pluginName,
        packageName: p.packageName,
        requirements: [],
        dependents: [],
      })),
    },
    selection
  )!
  const rows = pluginBatchRows([], selection, undefined, report)
  expect(failureKind(report)).toBe('linked')
  expect(report.diagnostics?.references).toEqual([{ plugin: 'demo', dependent: 'child' }])
  expect(rows.optional).toHaveLength(3)
  expect(rows.related.map(p => p.pluginName)).toEqual(['demo', 'child'])
  expect(rows.uninstalls).toEqual(['demo'])
  expect(
    batchFailureReport(
      { ...report, diagnostics: undefined, conflicts: report.conflicts.slice(0, 1) },
      selection
    )?.diagnostics
  ).toBeUndefined()
})
