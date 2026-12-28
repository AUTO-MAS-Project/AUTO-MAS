<script setup lang="ts">
import { computed } from 'vue'
import { useQuery } from '@tanstack/vue-query'
import { useI18n } from 'vue-i18n'
import { ExecutionSessionService } from '@/api/services/ExecutionSessionService'
import { executionSessionOptionLabel } from '@/core/runtime/executionSessionOptions'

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
function refreshOnOpen(open: boolean) {
  // 配置页保存路径或控制器后不触发全局查询失效，展开下拉框时重新核对当前托管能力。
  if (open && !query.isFetching.value) void query.refetch()
}
const label = computed(() =>
  t(
    props.scope === 'queue_item'
      ? 'bootstrap.desktopSession.actualExecutionSession'
      : 'bootstrap.desktopSession.defaultExecutionSession'
  )
)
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
      label: executionSessionOptionLabel(label, option, t),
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
    @dropdown-visible-change="refreshOnOpen"
    @change="(next: string) => $emit('change', next)"
  />
</template>
