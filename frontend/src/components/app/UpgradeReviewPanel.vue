<template>
  <section class="upgrade">
    <div>
      <strong>{{ review.originAppVersion }} → {{ review.appVersion }}</strong>
      <div class="detail">SDK {{ review.sdkVersion }} · Python {{ review.pythonVersion }}</div>
    </div>
    <ul v-if="review.changes.length">
      <li v-for="item in review.changes" :key="item.packageName">
        <div class="package">
          <strong>{{ item.displayName || item.packageName }}</strong>
          <span
            >{{ item.installedVersion ?? t('bootstrap.upgrade.add') }} →
            {{ item.version ?? t('bootstrap.upgrade.remove') }}</span
          >
        </div>
        <div class="detail">
          {{ t('bootstrap.pluginConflict.affectedCounts', item.affectedData) }}
        </div>
      </li>
    </ul>
    <span v-else>{{ t('bootstrap.upgrade.unchanged') }}</span>
    <div v-if="!review.policy && review.changes.some(item => item.version === null)">
      <a-button size="small" :disabled="busy" @click="emit('recalculate')">{{
        t('bootstrap.upgrade.recalculate')
      }}</a-button>
    </div>
    <div>
      <div>
        {{
          t('bootstrap.upgrade.jobs', {
            running: tasks.runningCount,
            creating: tasks.creatingCount,
            finishing: tasks.finishingCount,
          })
        }}
      </div>
      <div v-if="tasks.activeTriggerCount || tasks.activeCommunitySignCount" class="detail">
        {{
          t('bootstrap.upgrade.other', {
            triggers: tasks.activeTriggerCount,
            signs: tasks.activeCommunitySignCount,
          })
        }}
      </div>
    </div>
    <template v-if="review.policy">
      <slot />
    </template>
    <template v-else>
      <a-radio-group v-model:value="policy" :disabled="busy">
        <a-radio value="wait">{{ t('bootstrap.upgrade.wait') }}</a-radio>
        <a-radio value="stop">{{ t('bootstrap.upgrade.stop') }}</a-radio>
      </a-radio-group>
      <a-alert
        :type="policy === 'stop' ? 'warning' : 'info'"
        :message="t('bootstrap.upgrade.notice')"
        :description="policy === 'stop' ? t('bootstrap.upgrade.stopNotice') : undefined"
        show-icon
      />
      <div class="actions">
        <a-button :disabled="busy" @click="emit('undo')">{{ t('core.comp.notNow') }}</a-button>
        <a-button type="primary" :loading="busy" @click="emit('confirm', policy)">{{
          t('bootstrap.upgrade.confirm')
        }}</a-button>
      </div>
    </template>
  </section>
</template>

<script setup lang="ts">
import { computed, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import type { UpgradePolicy, UpgradeReview } from '../../../electron/services/appUpdateTypes'

const { t } = useI18n()
const props = defineProps<{ review: UpgradeReview; busy: boolean }>()
const emit = defineEmits<{
  confirm: [policy: UpgradePolicy]
  undo: []

  recalculate: []
}>()
const tasks = computed(() => props.review.tasks)
const policy = ref<UpgradePolicy>('wait')
</script>

<style scoped>
.upgrade {
  display: grid;
  gap: 16px;
  overflow-wrap: anywhere;
}
.detail {
  color: var(--ant-color-text-secondary);
  font-size: 13px;
}
ul {
  max-height: 32vh;
  overflow: auto;
  padding: 0;
  margin: 0;
  list-style: none;
}
li {
  padding: 10px 0;
  border-bottom: 1px solid var(--ant-color-border-secondary);
}
.package,
.actions {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  justify-content: space-between;
}
.actions {
  justify-content: flex-end;
}
</style>
