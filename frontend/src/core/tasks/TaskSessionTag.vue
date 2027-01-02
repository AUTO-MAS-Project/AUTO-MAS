<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import type { TaskSessionView } from '@/core/websocket/types'

const props = defineProps<{ session: TaskSessionView }>()
const { t } = useI18n()
function name(kind: TaskSessionView['target']) {
  if (kind === 'local_user')
    return props.session.username || t('core.scheduler.session.localUnknown')
  return kind === 'main' ? t('core.scheduler.session.main') : t('core.scheduler.session.child')
}
const label = computed(() => {
  const target = name(props.session.target)
  return props.session.temporary ? t('core.scheduler.session.temporary', { target }) : target
})
const explanation = computed(() => {
  const fallback = props.session.fallback
  if (!fallback) return ''
  const reasons = {
    mode_changed: 'core.scheduler.session.modeChanged',
    platform_unsupported: 'core.scheduler.session.platformUnsupported',
    unsupported_config: 'core.scheduler.session.confirmedMain',
    unknown: 'core.scheduler.session.unknownReason',
  } as const
  return t('core.scheduler.session.fallback', {
    target: name(fallback.requested),
    reason: t(reasons[fallback.reason]),
  })
})
</script>

<template>
  <a-tooltip v-if="explanation" :title="explanation" :trigger="['hover', 'focus']">
    <a-tag
      class="session-tag"
      color="warning"
      tabindex="0"
      :aria-label="label + ' · ' + explanation"
    >
      {{ label }} <span aria-hidden="true">⚠</span>
    </a-tag>
  </a-tooltip>
  <a-tag v-else class="session-tag">{{ label }}</a-tag>
</template>

<style scoped>
.session-tag {
  max-width: 100%;
  white-space: normal;
  overflow-wrap: anywhere;
}
</style>
