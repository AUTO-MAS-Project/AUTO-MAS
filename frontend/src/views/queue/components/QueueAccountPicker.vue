<template>
  <AppModal
    :open="true"
    size="sm"
    :title="t('core.queue.accounts.title')"
    :subtitle="scriptName"
    :ok-text="t('core.queue.accounts.save')"
    :ok-disabled="!canSave"
    :submitting="saving"
    @ok="save"
    @cancel="emit('cancel')"
  >
    <a-radio-group
      v-model:value="mode"
      :disabled="saving"
      :aria-label="t('core.queue.accounts.title')"
    >
      <a-radio value="all">{{ t('core.queue.accounts.all') }}</a-radio>
      <a-radio value="specified">{{ t('core.queue.accounts.specified') }}</a-radio>
    </a-radio-group>
    <div class="accounts-list">
      <a-alert
        v-if="failed"
        type="warning"
        show-icon
        :message="t('core.queue.accounts.loadFailed')"
      >
        <template #action>
          <a-button size="small" type="text" :loading="loading" @click="emit('retry')">
            {{ t('core.common.retry') }}
          </a-button>
        </template>
      </a-alert>
      <a-spin v-else-if="loading && !users.length" size="small" />
      <p v-else-if="!users.length">{{ t('core.queue.accounts.empty') }}</p>
      <a-checkbox-group
        v-else
        v-model:value="selected"
        :disabled="saving || mode === 'all'"
        class="accounts-options"
        :aria-label="t('core.queue.accounts.specified')"
      >
        <a-checkbox v-for="user in users" :key="user.uid" :value="user.uid">
          {{ user.name }}
          <span v-if="!user.enabled" class="account-disabled">
            {{ t('core.queue.accounts.disabled') }}
          </span>
        </a-checkbox>
      </a-checkbox-group>
      <a-alert
        v-if="!failed && !loading && missingCount"
        type="warning"
        show-icon
        :message="t('core.queue.accounts.missing', { count: missingCount })"
      />
      <a-alert v-if="error" type="error" show-icon :message="error" />
    </div>
  </AppModal>
</template>

<script setup lang="ts">
import { computed, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { AppModal } from '@/components/ui'
import type { TaskScopeUser } from '@/shared/composables/taskSelection'

const props = defineProps<{
  scriptName?: string
  initialUserIds: string[] | null
  changingScript: boolean
  users: TaskScopeUser[]
  loading: boolean
  failed: boolean
  saving: boolean
  error: string
  disabled: boolean
}>()
const emit = defineEmits<{
  save: [userIds: string[] | null]
  cancel: []
  retry: []
}>()
const { t } = useI18n()
const mode = ref<'all' | 'specified'>(
  props.changingScript || props.initialUserIds ? 'specified' : 'all'
)
const draftIds = ref([...(props.initialUserIds ?? [])])
const matchedIds = computed(() =>
  props.users.filter(user => draftIds.value.includes(user.uid)).map(user => user.uid)
)
const selected = computed({
  get: () => (mode.value === 'all' ? props.users.map(user => user.uid) : matchedIds.value),
  set: (value: string[]) => {
    draftIds.value = value
  },
})
const missingCount = computed(() => draftIds.value.length - matchedIds.value.length)
const canSave = computed(
  () => !props.disabled && (mode.value === 'all' || (!props.failed && selected.value.length > 0))
)
const save = () => {
  if (canSave.value) emit('save', mode.value === 'all' ? null : selected.value)
}
</script>

<style scoped>
.accounts-list,
.accounts-options {
  display: grid;
  gap: 10px;
}

.accounts-list {
  margin-top: 12px;
}

.accounts-options {
  padding: 10px;
  border: 1px solid var(--ant-color-border);
  border-radius: var(--ant-border-radius);
}

.account-disabled {
  margin-inline-start: 6px;
  color: var(--ant-color-text-secondary);
}
</style>
