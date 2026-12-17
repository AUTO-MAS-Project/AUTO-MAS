<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { message } from 'ant-design-vue'
import { AppModal } from '@/components/ui'
import DesktopSessionPasswordDialog from '@/views/desktopSession/components/DesktopSessionPasswordDialog.vue'
import { sessionPrompt as prompt } from '@/services/systemNotices'
import { PromptReply } from '@/api/models/PromptReply'
import { ExecutionSessionService } from '@/api/services/ExecutionSessionService'

const { t } = useI18n()
const actions = PromptReply.action
const reasonKey = computed(() => {
  switch (prompt.value?.reason) {
    case 'password_required':
      return 'firstLoginHint'
    case 'blank_password_restricted':
    case 'credssp_policy_required':
    case 'credssp_policy_cancelled':
    case 'credssp_policy_blocked':
    case 'credssp_login_failed':
      return `errors.${prompt.value.reason}`
    default:
      return 'loginRejected'
  }
})
const now = ref(Date.now())
const submitting = ref(false)
const seconds = computed(() =>
  Math.max(0, Math.ceil(((prompt.value?.expiresAt ?? 0) - now.value) / 1000))
)
watch(
  () => prompt.value?.id,
  (id, _, cleanup) => {
    if (!id) return
    now.value = Date.now()
    // 后台任务或预览窗触发首次登录/接管时拉起主窗口，避免弹窗被遮挡或留在托盘中。
    void window.electronAPI?.windowFocus?.()
    const timer = setInterval(() => {
      now.value = Date.now()
    }, 500)
    cleanup(() => clearInterval(timer))
  },
  { immediate: true }
)

async function reply(action: PromptReply.action, login?: Omit<PromptReply, 'id' | 'action'>) {
  const id = prompt.value?.id
  if (!id || submitting.value) return
  submitting.value = true
  try {
    const result = await ExecutionSessionService.respondApiExecutionSessionRespondPost({
      id,
      action,
      ...login,
    })
    if (id === prompt.value?.id && (result.code === 200 || result.code === 409))
      prompt.value = undefined
  } catch {
    message.error(t('bootstrap.desktopSession.loadTasksFailed'))
  } finally {
    submitting.value = false
  }
}
</script>
<template>
  <DesktopSessionPasswordDialog
    v-if="prompt?.state === 'waiting_auth'"
    :key="prompt.id"
    :open="seconds > 0"
    :account-source="prompt.accountSource"
    :hello-only="prompt.helloOnly"
    :limit-blank-password="prompt.limitBlankPassword"
    :credssp-ready="prompt.credsspReady"
    :submitting="submitting"
    @submit="login => reply(actions.LOGIN, login)"
    @cancel="reply(actions.CANCEL)"
  >
    <p>{{ t(`bootstrap.desktopSession.${reasonKey}`) }}</p>
    <strong>{{ t('bootstrap.desktopSession.secondsLeft', { seconds }) }}</strong>
  </DesktopSessionPasswordDialog>
  <AppModal
    v-else-if="prompt?.state === 'waiting_takeover'"
    :open="seconds > 0"
    size="sm"
    :title="t('bootstrap.desktopSession.takeoverTitle')"
    :ok-text="t('bootstrap.desktopSession.takeoverContinue')"
    :submitting="submitting"
    @ok="reply(actions.TAKEOVER)"
    @cancel="reply(actions.CANCEL)"
  >
    <p>{{ t('bootstrap.desktopSession.takeoverConfirm') }}</p>
    <strong>{{ t('bootstrap.desktopSession.secondsLeft', { seconds }) }}</strong>
  </AppModal>
</template>
