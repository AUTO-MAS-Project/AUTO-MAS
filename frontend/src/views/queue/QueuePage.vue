<script setup lang="ts">
import { defineAsyncComponent, onActivated, onDeactivated, ref } from 'vue'
import QueueManager from './index.vue'
import { useQueueView } from './useQueueView'

/** 调度队列有新旧两套界面，看的是同一批队列；用哪套见 useQueueView。 */
defineOptions({ name: 'QueuePage' })
/** classic：从新版里点过来看一眼旧界面，不改用的是哪套 */
defineProps<{ classic?: boolean }>()

const TimelinePage = defineAsyncComponent(() => import('@/views/timeline/index.vue'))
const { timeline } = useQueueView()

// 新版离开以后留着，回来还在原处；旧版照旧，离开就卸掉，进来重新读
const shown = ref(true)
onActivated(() => (shown.value = true))
onDeactivated(() => (shown.value = false))
</script>

<template>
  <TimelinePage v-if="timeline && !classic" />
  <QueueManager v-else-if="timeline !== null && shown" />
</template>
