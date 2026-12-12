import type { WebhookInput } from '@/api/models/WebhookInput'
import { Service } from '@/api/services/Service'

interface WebhookScope {
  mode?: 'global' | 'user'
  scriptId?: string | null
  userId?: string | null
}

// 新增需要两次请求。创建成功就记住 ID，写入失败时重试同一条记录。
export async function saveWebhook(
  scope: WebhookScope,
  draft: { uid: string },
  data: WebhookInput,
  allowCreate = false
) {
  const global = scope.mode === 'global'
  const target = global
    ? { scriptId: null, userId: null }
    : { scriptId: scope.scriptId, userId: scope.userId }
  if (!global && (!target.scriptId || !target.userId)) {
    throw new Error('Missing webhook target')
  }
  if (allowCreate && !draft.uid) {
    const created = global
      ? await Service.addWebhookApiSettingWebhookAddPost()
      : await Service.addWebhookApiScriptsWebhookAddPost(target)
    if (created.code !== 200 || created.status === 'error' || !created.webhookId) {
      throw new Error('Webhook creation failed')
    }
    draft.uid = created.webhookId
  }

  if (!draft.uid) throw new Error('Missing webhook ID')
  const request = { ...target, webhookId: draft.uid, data }
  const result = global
    ? await Service.updateWebhookApiSettingWebhookUpdatePost(request)
    : await Service.updateWebhookApiScriptsWebhookUpdatePost(request)
  if (result.code !== 200 || result.status === 'error') {
    throw new Error('Webhook update failed')
  }
}
