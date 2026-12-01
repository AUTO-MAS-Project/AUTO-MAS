import { describe, expect, it, vi } from 'vite-plus/test'
import { TaskMode } from '@/api'
import type { TaskTarget } from '@/composables/useTaskOptions'
import { HistoryRerunError, rerunRequest, resolveRerunTarget } from './historyRerun'

const scriptTarget = (value: string, name: string): TaskTarget => ({
  value,
  name,
  label: `script · ${name}`,
  kind: 'script',
})

const record = { script_name: '托管 A', username: '账号 1' }

const user = (uid: string, name: string, enabled = true, remainedDay = -1) => ({
  uid,
  name,
  enabled,
  remainedDay,
})

describe('history rerun target', () => {
  it('finds the script and account by the names kept in history', async () => {
    const loadUsers = vi.fn(async () => [user('u1', '账号 1'), user('u2', '账号 2')])
    const target = await resolveRerunTarget(
      record,
      [scriptTarget('s1', '托管 A'), scriptTarget('s2', '托管 B')],
      loadUsers
    )
    expect(target).toEqual({
      scriptId: 's1',
      scriptName: '托管 A',
      userId: 'u1',
      userName: '账号 1',
    })
    expect(loadUsers).toHaveBeenCalledTimes(1)
    expect(loadUsers).toHaveBeenCalledWith('s1')
  })

  it('reports a script that no longer exists', async () => {
    const error = await resolveRerunTarget(
      record,
      [scriptTarget('s2', '托管 B')],
      async () => []
    ).catch((reason: unknown) => reason)
    expect(error).toBeInstanceOf(HistoryRerunError)
    expect((error as HistoryRerunError).problem).toEqual({
      kind: 'scriptMissing',
      scriptName: '托管 A',
    })
  })

  it('reports an account that left the script', async () => {
    const error = await resolveRerunTarget(record, [scriptTarget('s1', '托管 A')], async () => [
      user('u2', '账号 2'),
    ]).catch((reason: unknown) => reason)
    expect((error as HistoryRerunError).problem).toEqual({
      kind: 'userMissing',
      scriptName: '托管 A',
      userName: '账号 1',
    })
  })

  it('refuses to guess between two scripts with the same name', async () => {
    const error = await resolveRerunTarget(
      record,
      [scriptTarget('s1', '托管 A'), scriptTarget('s3', '托管 A')],
      async () => [user('u1', '账号 1')]
    ).catch((reason: unknown) => reason)
    expect((error as HistoryRerunError).problem.kind).toBe('ambiguous')
  })

  it('explains why a disabled account cannot rerun', async () => {
    const error = await resolveRerunTarget(record, [scriptTarget('s1', '托管 A')], async () => [
      user('u1', '账号 1', false),
    ]).catch((reason: unknown) => reason)
    expect((error as HistoryRerunError).problem.kind).toBe('userDisabled')
  })
})

describe('history rerun request', () => {
  it('starts only the recorded script and account without a queue', () => {
    expect(rerunRequest({ scriptId: 's1', userId: 'u1' })).toEqual({
      mode: TaskMode.AUTO_PROXY,
      tasks: {
        '0': {
          uid: '-',
          children: { '0': { uid: 's1', children: { '0': { uid: 'u1' } } } },
        },
      },
    })
  })
})
