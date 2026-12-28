<script setup lang="ts">
import { SwapOutlined } from '@ant-design/icons-vue'
import { useI18n } from 'vue-i18n'
import { useRoute } from 'vue-router'
import { navigateTo } from '@/router'
import { useQueueView } from '../useQueueView'

/** 调度队列新旧界面互换，两边是同一批队列。 */
const { to } = defineProps<{ to: 'new' | 'old' }>()
const { t } = useI18n()
const route = useRoute()
const { saving, choose } = useQueueView()

async function change() {
  await choose(to === 'new')
  // 从新版里点过来看旧界面的，地址上带着 classic，去掉才换得回去
  if (route.query.classic !== undefined) await navigateTo('/queue', { replace: true })
}
</script>

<template>
  <a-button size="large" :loading="saving" @click="change">
    <template #icon><SwapOutlined /></template>
    {{ to === 'new' ? t('core.queue.view.new') : t('core.queue.view.old') }}
  </a-button>
</template>
