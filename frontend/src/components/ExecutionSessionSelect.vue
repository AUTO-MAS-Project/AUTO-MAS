<script setup lang="ts">
import { computed } from 'vue'
import { useQuery } from '@tanstack/vue-query'
import { useI18n } from 'vue-i18n'
import { ExecutionSessionService } from '@/api/services/ExecutionSessionService'
import { executionSessionOptionLabel } from '@/utils/executionSessionOptions'

const props = defineProps<{
  scope: 'script' | 'queue_item'
  value: string
  scriptId?: string | null
  disabled?: boolean
}>()
defineEmits<{ change: [value: string] }>()
const { t } = useI18n()
const query = useQuery({
  queryKey: computed(() => ['execution-session', props.scope, props.scriptId]),
  queryFn: () =>
    ExecutionSessionService.executionSessionOptionsApiExecutionSessionOptionsGet(
      props.scope,
      props.scriptId && props.scriptId !== '-' ? props.scriptId : undefined
    ),
})
const label = computed(() => t('bootstrap.desktopSession.executionSession'))
const options = computed(() =>
  (query.data.value?.data ?? []).map(option => {
    const label =
      option.value === 'main'
        ? t('bootstrap.desktopSession.mainFallbackMainGroup')
        : option.value === 'child_session'
          ? t('bootstrap.desktopSession.title')
          : option.value === 'inherit'
            ? t('bootstrap.desktopSession.inherit')
            : option.label
    return {
      value: option.value,
      label: executionSessionOptionLabel(label, option.disabled_reason, t),
      disabled: option.disabled,
    }
  })
)
</script>

<template>
  <a-select
    :aria-label="label"
    :value="value"
    :options="options"
    :loading="query.isPending.value"
    :disabled="disabled || query.isPending.value"
    :status="query.isError.value ? 'error' : undefined"
    :size="scope === 'queue_item' ? 'small' : 'large'"
    style="width: 100%"
    @change="(next: string) => $emit('change', next)"
  />
</template>
