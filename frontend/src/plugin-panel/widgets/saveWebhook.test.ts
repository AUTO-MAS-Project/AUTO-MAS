import { beforeEach, describe, expect, it, vi } from 'vite-plus/test'
import { saveWebhook } from './saveWebhook'

const api = vi.hoisted(() => ({
  addGlobal: vi.fn(),
  addUser: vi.fn(),
  updateGlobal: vi.fn(),
  updateUser: vi.fn(),
}))

vi.mock('@/api/services/Service', () => ({
  Service: {
    addWebhookApiSettingWebhookAddPost: api.addGlobal,
    addWebhookApiScriptsWebhookAddPost: api.addUser,
    updateWebhookApiSettingWebhookUpdatePost: api.updateGlobal,
    updateWebhookApiScriptsWebhookUpdatePost: api.updateUser,
  },
}))

const data = { Info: { Name: 'notify', Enabled: true } }
const rejected = { code: 500, status: 'error' }
const accepted = { code: 200, status: 'success' }

beforeEach(() => {
  vi.resetAllMocks()
})

describe.each([
  {
    scope: { mode: 'global' as const },
    target: { scriptId: null, userId: null },
    add: api.addGlobal,
    update: api.updateGlobal,
  },
  {
    scope: { mode: 'user' as const, scriptId: 's', userId: 'u' },
    target: { scriptId: 's', userId: 'u' },
    add: api.addUser,
    update: api.updateUser,
  },
])('Webhook 保存 $scope.mode', ({ scope, target, add, update }) => {
  it('已有记录写入被拒绝时向表单报告失败', async () => {
    update.mockResolvedValueOnce(rejected).mockResolvedValueOnce({ code: 200, status: 'error' })
    const draft = { uid: 'existing' }
    await expect(saveWebhook(scope, draft, data)).rejects.toThrow()
    await expect(saveWebhook(scope, draft, data)).rejects.toThrow()
    expect(draft.uid).toBe('existing')
    expect(add).not.toHaveBeenCalled()
  })

  it('新增后写入失败，重试沿用原 ID 并提交修改后的内容', async () => {
    add.mockResolvedValue({ ...accepted, webhookId: 'new' })
    update.mockResolvedValueOnce(rejected).mockResolvedValueOnce(accepted)
    const draft = { uid: '' }
    await expect(saveWebhook(scope, draft, data, true)).rejects.toThrow()
    expect(draft.uid).toBe('new')
    const retry = { Info: { Name: 'retry' } }
    await saveWebhook(scope, draft, retry, true)
    expect(add).toHaveBeenCalledTimes(1)
    expect(update).toHaveBeenCalledTimes(2)
    expect(update).toHaveBeenLastCalledWith({ ...target, webhookId: 'new', data: retry })
  })

  it('创建失败时不发出更新请求', async () => {
    add.mockResolvedValue(rejected)
    const draft = { uid: '' }
    await expect(saveWebhook(scope, draft, data, true)).rejects.toThrow()
    expect(draft.uid).toBe('')
    expect(update).not.toHaveBeenCalled()
  })
})
