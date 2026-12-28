<script setup lang="ts">
import { useI18n } from 'vue-i18n'
import type { UpgradePlan } from '../../../electron/services/appUpdateTypes'
defineProps<{ plan: UpgradePlan; version: string; busy: boolean }>()
const emit = defineEmits<{ cancel: []; confirm: [policy: 'stop' | 'wait'] }>()
const { t } = useI18n()
</script>
<template>
  <p>
    {{
      t(
        plan.hasBackgroundWork
          ? 'bootstrap.comp.upgradeBackgroundWork'
          : 'bootstrap.comp.upgradeTasks',
        {
          version: version,
          count: plan.taskCount ?? '?',
        }
      )
    }}
  </p>
  <div class="failed-actions">
    <a-button :disabled="busy" @click="emit('cancel')">{{ t('bootstrap.comp.cancel') }}</a-button>
    <a-button danger :disabled="busy" @click="emit('confirm', 'stop')">
      {{ t('bootstrap.comp.upgradeStop') }}
    </a-button>
    <a-button type="primary" :loading="busy" @click="emit('confirm', 'wait')">
      {{ t('bootstrap.comp.upgradeWait') }}
    </a-button>
  </div>
</template>
<style scoped>
p {
  text-align: start;
  margin: 0 0 12px;
  color: var(--ant-color-text-secondary);
  font-size: 13px;
}
.failed-actions {
  display: flex;
  justify-content: flex-end;
  gap: 10px;
  flex-wrap: wrap;
}
</style>
