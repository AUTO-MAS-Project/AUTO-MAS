<script setup lang="ts">
import { computed, onScopeDispose, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { LockOutlined } from '@ant-design/icons-vue'
import type { CheckboxChangeEvent } from 'ant-design-vue/es/checkbox/interface'
import { AppModal } from '@/components/ui'
import { openConfirm } from '@/shared/composables/useConfirm'
import type { PromptReply } from '@/api/models/PromptReply'
import type { SessionAccountSource } from '@/shared/services/websocket/types'

const props = defineProps<{
  accountSource?: SessionAccountSource
  helloOnly?: boolean
  limitBlankPassword?: boolean
  credsspReady?: boolean
  submitting?: boolean
}>()
const open = defineModel<boolean>('open', { required: true })
const emit = defineEmits<{
  submit: [login: Pick<PromptReply, 'authMode' | 'password' | 'approveCredssp'>]
  cancel: []
}>()
const { t } = useI18n()
const text = (key: string) => t(`bootstrap.desktopSession.${key}`)
const password = ref('')
const mode = ref<'password' | 'credssp' | 'passwordless'>('password')
const confirming = ref(false)
const account = computed(() =>
  props.accountSource === 'other' ? 'unknown' : (props.accountSource ?? 'unknown')
)
const disabled = computed(() => props.submitting || confirming.value)
let confirmation: AbortController | undefined

watch(open, visible => {
  if (!visible) {
    confirmation?.abort()
    password.value = ''
    mode.value = 'password'
  }
})
onScopeDispose(() => confirmation?.abort())

async function confirm(title: string, description: string) {
  confirmation = new AbortController()
  confirming.value = true
  try {
    return await openConfirm({
      tone: 'warning',
      title: text(title),
      description: text(description),
      okText: text('confirmContinue'),
      cancelText: text('cancel'),
      autoFocusButton: 'cancel',
      zIndex: 1100,
      signal: confirmation.signal,
    })
  } finally {
    confirmation = undefined
    confirming.value = false
  }
}

async function select(next: 'credssp' | 'passwordless', checked: boolean) {
  if (!open.value || disabled.value) return
  if (checked && next === 'passwordless') {
    if (!(await confirm('passwordless', 'passwordlessWarning')) || !open.value) return
  }
  mode.value = checked ? next : 'password'
  password.value = ''
}

async function submit() {
  if (!open.value || disabled.value || (mode.value === 'password' && !password.value)) return
  const approveCredssp = mode.value === 'credssp' && !props.credsspReady
  if (approveCredssp) {
    if (!(await confirm('credssp', 'credsspElevate')) || !open.value) return
  }
  emit('submit', {
    authMode: mode.value,
    password: mode.value === 'password' ? password.value : undefined,
    approveCredssp,
  })
}
</script>

<template>
  <AppModal
    v-model:open="open"
    size="sm"
    :icon="LockOutlined"
    :title="text('passwordTitle')"
    :ok-text="text('connect')"
    :cancel-text="text('cancel')"
    :ok-disabled="confirming || (mode === 'password' && !password)"
    :submitting="submitting"
    @ok="submit"
    @cancel="emit('cancel')"
  >
    <a-flex vertical gap="small">
      <a-typography-text strong>{{
        text(`${mode === 'password' ? 'accountHints' : 'accountLabels'}.${account}`)
      }}</a-typography-text>
      <a-typography-text v-if="account === 'microsoft' && helloOnly" type="secondary">
        {{ text('helloOnlyHint') }}
      </a-typography-text>
      <slot />
      <a-input-password
        v-if="mode === 'password'"
        v-model:value="password"
        :placeholder="text(`passwordPlaceholders.${account}`)"
        :maxlength="512"
        autocomplete="current-password"
        :disabled="disabled"
        @press-enter="submit"
      />
      <a-space wrap>
        <a-checkbox
          :checked="mode === 'passwordless'"
          :disabled="disabled"
          @change="(event: CheckboxChangeEvent) => select('passwordless', event.target.checked)"
          >{{ text('passwordless') }}</a-checkbox
        >
        <a-checkbox
          :checked="mode === 'credssp'"
          :disabled="disabled"
          @change="(event: CheckboxChangeEvent) => select('credssp', event.target.checked)"
          >{{ text('credssp') }}</a-checkbox
        >
      </a-space>
      <a-alert
        v-if="mode === 'passwordless'"
        type="warning"
        show-icon
        :message="text('passwordlessWarning')"
        :description="limitBlankPassword ? text('blankPasswordHint') : undefined"
      />
      <a-alert
        v-if="mode === 'credssp'"
        type="info"
        show-icon
        :message="text('credsspHint')"
        :description="credsspReady ? undefined : text('credsspElevate')"
      />
    </a-flex>
  </AppModal>
</template>
