<script setup lang="ts">
import { useI18n } from 'vue-i18n'
import { StopOutlined } from '@ant-design/icons-vue'
import { PageHeader } from '@/components/ui'
import QueueViewSwitch from '@/views/queue/components/QueueViewSwitch.vue'
import { useTimelineContext } from '../context'

const { t } = useI18n()
const { live, stopAll } = useTimelineContext()
</script>

<template>
  <PageHeader :title="t('core.queue.title')">
    <template #actions>
      <QueueViewSwitch to="old" />
      <a-button danger size="large" :disabled="!live.length" @click="stopAll">
        <template #icon><StopOutlined /></template>
        {{ t('core.timeline.stopAll') }}
      </a-button>
    </template>
  </PageHeader>
</template>
