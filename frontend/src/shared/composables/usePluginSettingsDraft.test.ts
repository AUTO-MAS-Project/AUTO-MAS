import { describe, expect, it } from 'vite-plus/test'
import { ApiResponseError } from '@/shared/utils/apiResult'
import { usePluginSettingsDraft } from './usePluginSettingsDraft'

describe('插件设置编辑稿', () => {
  it('放弃恢复上次读取的值；重读时保留未保存的改动，换插件时整体替换', () => {
    const draft = usePluginSettingsDraft()
    draft.reset({ general: { a: 1, b: 'x' } }, { keepDraft: false })
    draft.update('general', 'a', 2)
    expect(draft.dirtyCount.value).toBe(1)

    draft.reset({ general: { a: 1, b: 'y' } }, { keepDraft: true })
    expect(draft.values).toEqual({ general: { a: 2, b: 'y' } })
    expect(draft.dirtyCount.value).toBe(1)

    draft.discard()
    expect(draft.values).toEqual({ general: { a: 1, b: 'y' } })
    expect(draft.dirtyCount.value).toBe(0)

    draft.update('general', 'a', 3)
    draft.reset({ other: { z: true } }, { keepDraft: false })
    expect(draft.values).toEqual({ other: { z: true } })
    expect(draft.dirtyCount.value).toBe(0)
  })

  it('批量保存失败保留草稿，修正一个字段仅清除该字段的提示', () => {
    const draft = usePluginSettingsDraft()
    draft.reset({ group: { a: 1, b: 2, c: 3 } }, { keepDraft: false })
    draft.update('group', 'a', 10)
    draft.update('group', 'b', 20)
    draft.update('group', 'c', 30)
    draft.saveFailed(
      new ApiResponseError('invalid', { 'group.a': 'too large', 'group.b': 'too small' })
    )
    expect(draft.errors.value).toEqual({ 'group.a': 'too large', 'group.b': 'too small' })
    draft.reset({ group: { a: 1, b: 2, c: 30 } }, { keepDraft: true })
    expect(draft.errors.value).toEqual({ 'group.a': 'too large', 'group.b': 'too small' })
    expect(draft.values.group).toEqual({ a: 10, b: 20, c: 30 })
    draft.update('group', 'a', 11)
    expect(draft.errors.value).toEqual({ 'group.b': 'too small' })
    draft.discard()
    expect(draft.errors.value).toEqual({})
  })

  it('局部提交失败或成功都保留其他草稿的校验错误', () => {
    const draft = usePluginSettingsDraft()
    draft.reset({ info: { name: 'A', enabled: false } }, { keepDraft: false })
    draft.update('info', 'name', '')
    draft.saveFailed(new ApiResponseError('invalid', { 'info.name': 'required' }))
    draft.update('info', 'enabled', true)
    const fields = [{ group: 'info', field: 'enabled' }]
    draft.saveFailed(new ApiResponseError('invalid', { 'info.enabled': 'denied' }), fields)
    expect(draft.errors.value).toEqual({ 'info.name': 'required', 'info.enabled': 'denied' })
    draft.commit(draft.snapshot(fields), fields)
    draft.reset({ info: { name: 'A', enabled: true } }, { keepDraft: true })
    expect(draft.errors.value).toEqual({ 'info.name': 'required' })
    expect(draft.values.info.name).toBe('')
  })

  it('保存后未继续编辑时直接接受规范化结果，不再提示或重发', () => {
    const draft = usePluginSettingsDraft()
    draft.reset({ info: { name: 'A' } }, { keepDraft: false })
    draft.update('info', 'name', ' B ')
    const pending = draft.snapshot()
    draft.commit(pending)
    draft.reset(
      { info: { name: 'B' } },
      {
        keepDraft: true,
        onConflict: () => {
          throw new Error('unexpected conflict')
        },
      }
    )
    expect(draft.values.info?.name).toBe('B')
    expect(draft.review.size).toBe(0)
    expect(draft.dirtyCount.value).toBe(0)
  })

  it('后台回读不能丢弃读取过程中同字段的新输入，核对前禁止自动覆盖', () => {
    const draft = usePluginSettingsDraft()
    draft.reset({ task: { count: 1 } }, { keepDraft: false })
    draft.update('task', 'count', 2)
    const atRead = draft.patch(draft.values)
    draft.update('task', 'count', 3)
    draft.reset(
      { task: { count: 4 } },
      {
        keepDraft: true,
        atRead,
        onConflict: () => {
          throw new Error('unexpected discard')
        },
      }
    )
    expect(draft.values.task?.count).toBe(3)
    expect(draft.review.has('task.count')).toBe(true)
    draft.discardField('task', 'count')
    expect(draft.values.task?.count).toBe(4)
    expect(draft.review.size).toBe(0)
  })

  it('保存成功后基线即为提交的值，重读没成功也不算未保存；保存期间的新改动仍算未保存', () => {
    const draft = usePluginSettingsDraft()
    draft.reset({ general: { a: 1, b: 'x' } }, { keepDraft: false })
    draft.update('general', 'a', 2)
    const submitted = draft.snapshot()
    draft.update('general', 'b', 'late')

    draft.commit(submitted)

    expect(draft.changes.value).toEqual([{ group: 'general', field: 'b' }])
    draft.discard()
    expect(draft.values).toEqual({ general: { a: 2, b: 'x' } })
    expect(draft.dirtyCount.value).toBe(0)
  })
})
