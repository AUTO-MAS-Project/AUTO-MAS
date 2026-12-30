<script setup lang="ts">
import { ref, watch } from 'vue'
import { AppstoreOutlined } from '@ant-design/icons-vue'
import type { QueueScriptCatalogItem } from '../useQueueScripts'

const props = defineProps<{
  script?: QueueScriptCatalogItem
}>()

const currentSrc = ref(props.script?.iconUrl ?? '')
const broken = ref(false)

watch(
  () => [props.script?.iconUrl, props.script?.fallbackIconUrl],
  ([url]) => {
    currentSrc.value = url ?? ''
    broken.value = false
  }
)

function onError() {
  const fallback = props.script?.fallbackIconUrl
  if (fallback && currentSrc.value !== fallback) {
    currentSrc.value = fallback
    return
  }
  broken.value = true
}
</script>

<template>
  <span class="queue-task-icon" aria-hidden="true">
    <img v-if="currentSrc && !broken" :src="currentSrc" alt="" @error="onError" />
    <AppstoreOutlined v-else class="queue-task-icon-fallback" />
  </span>
</template>
