<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { WarningOutlined } from '@ant-design/icons-vue'
import { useI18n } from 'vue-i18n'
import { AppModal } from '@/components/ui'
import type { LocalRdpAccount } from '../../../electron/services/localRdpProtocol'

const props = defineProps<{
  open: boolean
  accounts: LocalRdpAccount[]
  adding: boolean
  error: string
  accountLabel: (item: LocalRdpAccount) => string
}>()

const emit = defineEmits<{
  'update:open': [value: boolean]
  submit: [
    payload: {
      username: string
      password: string
      create: boolean
      grantAccess: boolean
      grantAdmin: boolean
    },
  ]
}>()

const { t } = useI18n()
const text = (key: string) => t(`bootstrap.localRdp.${key}`)

const kind = ref<'existing' | 'create'>('existing')
const sid = ref('')
const username = ref('')
const password = ref('')
const adminWarningOpen = ref(false)

const modalOpen = computed({
  get: () => props.open,
  set: (value: boolean) => emit('update:open', value),
})

const selectedAccount = computed(() => props.accounts.find(item => item.sid === sid.value))

const kindOptions = computed(() => [
  { value: 'existing', label: text('existingAccount') },
  { value: 'create', label: text('newAccount') },
])

const accountOptions = computed(() =>
  props.accounts.map(item => ({
    value: item.sid,
    label: props.accountLabel(item),
    disabled: !item.usable,
  }))
)

const submittedUsername = computed(() =>
  (kind.value === 'existing' ? selectedAccount.value?.username : username.value)?.trim()
)

const canSubmit = computed(
  () =>
    !props.adding &&
    Boolean(password.value && submittedUsername.value) &&
    (kind.value === 'create' || Boolean(selectedAccount.value?.usable))
)

watch(
  () => props.open,
  open => {
    if (open) {
      const usable = props.accounts.find(item => item.usable)
      kind.value = usable ? 'existing' : 'create'
      sid.value = usable?.sid ?? ''
      username.value = ''
      password.value = ''
      adminWarningOpen.value = false
    } else {
      password.value = ''
      adminWarningOpen.value = false
    }
  }
)

function changeKind(value: unknown) {
  if (value !== 'existing' && value !== 'create') return
  kind.value = value
  if (value === 'create') sid.value = ''
}

function selectAccount(value: unknown) {
  if (typeof value !== 'string') return
  sid.value = value
}

function needsAdminConfirmation(): boolean {
  if (kind.value === 'create') return true
  return selectedAccount.value?.isAdmin === false
}

function handleOk() {
  if (!canSubmit.value || !submittedUsername.value) return
  if (needsAdminConfirmation()) {
    adminWarningOpen.value = true
    return
  }
  doSubmit(false)
}

function doSubmit(grantAdmin: boolean) {
  const name = submittedUsername.value
  if (!name || !password.value || props.adding) return
  adminWarningOpen.value = false
  emit('submit', {
    username: name,
    password: password.value,
    create: kind.value === 'create',
    grantAccess: true,
    grantAdmin,
  })
}
</script>

<template>
  <AppModal
    v-model:open="modalOpen"
    size="sm"
    :title="kind === 'create' ? text('addTitleCreate') : text('addTitleExisting')"
    :ok-text="adding ? text('adding') : text('addAccount')"
    :submitting="adding"
    :ok-disabled="!canSubmit"
    @ok="handleOk"
  >
    <a-form layout="vertical" class="account-form">
      <a-form-item>
        <a-segmented :value="kind" :options="kindOptions" :disabled="adding" @change="changeKind" />
      </a-form-item>
      <a-form-item v-if="kind === 'existing'" :label="text('selectAccount')">
        <a-select
          :value="sid"
          :options="accountOptions"
          :disabled="adding || !accountOptions.length"
          :placeholder="text('selectAccount')"
          @change="selectAccount"
        />
        <p v-if="selectedAccount?.reason" class="form-detail">
          {{ selectedAccount.reason }}
        </p>
      </a-form-item>
      <a-form-item v-else :label="text('username')">
        <a-input v-model:value="username" :maxlength="256" :disabled="adding" autocomplete="off" />
      </a-form-item>
      <a-form-item :label="text('password')">
        <a-input-password
          v-model:value="password"
          :maxlength="512"
          :disabled="adding"
          autocomplete="new-password"
        />
      </a-form-item>
      <a-alert v-if="error" type="error" show-icon :message="error" />
    </a-form>
  </AppModal>

  <AppModal
    v-model:open="adminWarningOpen"
    layer="nested"
    size="sm"
    :icon="WarningOutlined"
    :title="text('adminWarningTitle')"
    footer="custom"
    :closable="false"
    :mask-closable="false"
    @cancel="adminWarningOpen = false"
  >
    <a-typography-text>{{ text('adminWarningMessage') }}</a-typography-text>
    <template #footer>
      <a-space wrap>
        <a-button :disabled="adding" @click="adminWarningOpen = false">
          {{ text('cancel') }}
        </a-button>
        <a-button :disabled="adding" @click="doSubmit(false)">
          {{ text('addWithoutAdmin') }}
        </a-button>
        <a-button type="primary" :loading="adding" @click="doSubmit(true)">
          {{ text('grantAdminAndAdd') }}
        </a-button>
      </a-space>
    </template>
  </AppModal>
</template>

<style scoped src="./localRdpSettings.css"></style>
