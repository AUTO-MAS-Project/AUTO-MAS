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

// 记录里的名字可能已经过时；身份以归档 ID 为准
const record = {
  script_name: '旧托管名',
  username: '旧账号名',
  script_id: 's1',
  user_id: 'u1',
}

const user = (uid: string, name: string, enabled = true, remainedDay = -1) => ({
  uid,
  name,
  enabled,
  remainedDay,
})

describe('history rerun target', () => {
  it('finds the archived script and account by ID even after they were renamed', async () => {
    const loadUsers = vi.fn(async () => [user('u1', '新账号名')])
    const target = await resolveRerunTarget(record, [scriptTarget('s1', '新托管名')], loadUsers)
    expect(target).toEqual({
      scriptId: 's1',
      scriptName: '新托管名',
      userId: 'u1',
      userName: '新账号名',
    })
    expect(loadUsers).toHaveBeenCalledWith('s1')
  })

  it('does not fall back to a namesake account when the archived ID is gone', async () => {
    const error = await resolveRerunTarget(
      { ...record, username: '账号 1' },
      [scriptTarget('s1', '托管 A')],
      async () => [user('u2', '账号 1')]
    ).catch((reason: unknown) => reason)
    expect(error).toBeInstanceOf(HistoryRerunError)
    expect((error as HistoryRerunError).problem).toEqual({
      kind: 'userMissing',
      scriptName: '托管 A',
      userName: '账号 1',
    })
  })

  it('does not fall back to a namesake script when the archived ID is gone', async () => {
    const error = await resolveRerunTarget(
      { ...record, script_name: '托管 A' },
      [scriptTarget('s2', '托管 A')],
      async () => [user('u1', '账号 1')]
    ).catch((reason: unknown) => reason)
    expect((error as HistoryRerunError).problem).toEqual({
      kind: 'scriptMissing',
      scriptName: '托管 A',
    })
  })

  it('refuses legacy records that have no archived identity', async () => {
    const error = await resolveRerunTarget(
      { script_name: '托管 A', username: '账号 1' },
      [scriptTarget('s1', '托管 A')],
      async () => [user('u1', '账号 1')]
    ).catch((reason: unknown) => reason)
    expect((error as HistoryRerunError).problem.kind).toBe('missingIdentity')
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
