import { expect, it } from 'vite-plus/test'
import type { PluginConflictReport } from '../../../electron/services/runtime/pluginConflictReport'
import { failureKind, isPreviewFailure } from './pluginFailure'

const report: PluginConflictReport = {
  stage: 'candidate.solve',
  outcome: 'query_incomplete',
  retryable: true,
  message: '',
  conflicts: [],
}

it('区分访问限制、请求过多、网络、文件和工具错误，查询未完成不提示卸载', () => {
  for (const reason of ['access', 'limited', 'network', 'artifact', 'tool'] as const) {
    expect(
      failureKind({
        ...report,
        diagnostics: { sources: [{ source: 'pypi', reason }], references: [] },
      })
    ).toBe(reason)
  }
  expect(failureKind({ ...report, stage: 'catalog' })).toBe('catalog')
  expect(failureKind({ ...report, stage: 'yanks' })).toBe('yanks')
  expect(failureKind({ ...report, stage: 'yanks', code: 'VERSION_REVOKED' })).toBe('revoked')
})

it('升级状态不明确时提示保留现场，不归入普通环境准备失败', () => {
  const preparation = {
    ...report,
    stage: 'environment.ensure',
    outcome: 'failed',
    startupOutcome: 'prepare_failed',
    retryable: false,
  } as const
  expect(failureKind(preparation)).toBe('prepare')
  const interrupted = { ...preparation, code: 'UPDATE_STATE_AMBIGUOUS' }
  expect(failureKind(interrupted)).toBe('updateState')
  expect(failureKind({ ...interrupted, retryOnly: true })).toBe('repair')
})

it('具体错误优先于阶段名，恢复期间不承诺尚未应用', () => {
  const backup = {
    ...report,
    outcome: 'failed',
    stage: 'backup-quiescent',
    startupOutcome: 'prepare_failed',
  } as const
  expect(failureKind(backup)).toBe('backup')
  expect(failureKind({ ...backup, stage: 'backing_up', code: 'BACKUP_TIMEOUT' })).toBe(
    'backupTimeout'
  )
  expect(failureKind({ ...backup, code: 'BACKEND_EXIT_UNCONFIRMED' })).toBe('backendExit')
  expect(failureKind({ ...report, code: 'UNINSTALL_CONFIG_IN_USE' })).toBe('used')
  expect(failureKind({ ...report, recovery: 'repair_required' })).toBe('repair')
  expect(isPreviewFailure(report)).toBe(true)
  expect(isPreviewFailure({ ...report, retryOnly: true })).toBe(false)
  expect(isPreviewFailure({ ...report, recovery: 'restored_previous' })).toBe(false)
})
