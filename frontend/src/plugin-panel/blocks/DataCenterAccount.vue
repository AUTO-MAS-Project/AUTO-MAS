<script setup lang="ts">
import { UserOutlined } from '@ant-design/icons-vue'
import { useI18n } from 'vue-i18n'

import { watch } from 'vue'
import { useShareAccount } from '@/core/config/useShareAccount'

defineProps<{ manage?: boolean }>()
const emit = defineEmits<{ change: [username: string] }>()
const { t } = useI18n()
const {
  state,
  starting,
  authorized,
  pending,
  accountName,
  login,
  cancel,
  openVerificationPage,
  switchAccount,
  logout,
} = useShareAccount()
watch(
  () => (authorized.value ? state.value.username : ''),
  username => emit('change', username),
  { immediate: true }
)
</script>

<template>
  <div class="store-account">
    <template v-if="authorized">
      <span class="store-account-name">
        <UserOutlined />
        {{ t('core.dataCenter.account.signedInAs', { name: accountName }) }}
      </span>
      <a-button v-if="manage" type="link" size="small" :loading="starting" @click="switchAccount">
        {{ t('core.dataCenter.account.switch') }}
      </a-button>
      <a-button v-if="manage" :disabled="starting" @click="logout">
        {{ t('core.dataCenter.logout') }}
      </a-button>
    </template>
    <template v-else-if="pending">
      <span class="store-account-hint">{{ t('core.dataCenter.account.pending') }}</span>
      <span class="store-account-code">{{ state.userCode }}</span>
      <a-button size="small" @click="openVerificationPage">
        {{ t('core.dataCenter.account.reopen') }}
      </a-button>
      <a-button size="small" type="text" @click="cancel">
        {{ t('core.dataCenter.account.cancel') }}
      </a-button>
    </template>
    <template v-else>
      <span v-if="state.message" class="store-account-hint">{{ state.message }}</span>
      <a-button :loading="starting" @click="login">
        {{ t('core.dataCenter.account.login') }}
      </a-button>
    </template>
  </div>
</template>

<style scoped>
.store-account {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  align-items: center;
  justify-content: flex-end;
  min-width: 0;
}

.store-account-name {
  display: inline-flex;
  gap: 6px;
  align-items: center;
  color: var(--ant-color-text-secondary);
}

.store-account-hint {
  color: var(--ant-color-text-secondary);
  font-size: 13px;
}

.store-account-code {
  padding: 0 8px;
  border: 1px solid var(--ant-color-border);
  border-radius: 6px;
  color: var(--ant-color-text);
  font-family: var(--font-monospace);
  font-size: 15px;
  letter-spacing: 2px;
}
</style>
