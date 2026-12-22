import { expect, it, vi } from 'vite-plus/test'
import { startTemporaryChannelTask } from './temporarySessionTasks'

vi.mock('./featureAnalytics', () => ({ beginMainFeature: () => ({ finish: vi.fn() }) }))

const channelId = 'test-channel'
const targetId = 'managed-task'
const row = { queueId: targetId, targetKind: 'script', label: 'Test', code: '', taskId: '' }
const items = [{ itemId: 'item', scriptId: 'script', label: 'Script' }]

it('从未打开预览的通道提交一次，不写设置、不开预览、不允许转派主桌面', async () => {
  const post = vi
    .fn()
    .mockResolvedValueOnce({ channelId, results: [{ ...row, items }] })
    .mockResolvedValueOnce({ channelId, results: [{ ...row, taskId: 'accepted' }] })
  expect(await startTemporaryChannelTask(post, channelId, targetId, () => true)).toMatchObject({
    taskId: 'accepted',
  })
  expect(post.mock.calls).toEqual([
    ['temporary', { channelId, targets: [targetId], preview: true }, undefined],
    ['temporary', { channelId, targets: [targetId], confirmedMain: [] }, undefined],
  ])
})

it.each([
  ['旧后端不认识通道', undefined, items, true, 'local_channel_unavailable'],
  ['通道不符', 'other', items, true, 'local_channel_unavailable'],
  ['准备退出', channelId, items, false, 'local_channel_unavailable'],
  [
    '混合队列不改派',
    channelId,
    [...items, { ...items[0], reason: 'unsupported_config' }],
    true,
    'unsupported_target',
  ],
] as const)('%s 时不提交', async (_, echoed, planned, active, code) => {
  const post = vi
    .fn()
    .mockResolvedValueOnce({ channelId: echoed, results: [{ ...row, items: planned }] })
  await expect(startTemporaryChannelTask(post, channelId, targetId, () => active)).rejects.toThrow(
    code
  )
  expect(post).toHaveBeenCalledTimes(1)
})
