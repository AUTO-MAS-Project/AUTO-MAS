<script setup lang="ts">
import { computed, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { ArrowLeftOutlined, PlusOutlined } from '@ant-design/icons-vue'
import type { QueueScriptCatalogItem } from '../useQueueScripts'
import QueueTaskIcon from './QueueTaskIcon.vue'

const props = defineProps<{
  catalog: QueueScriptCatalogItem[]
  isReplacing: boolean
  hasItems: boolean
  currentName?: string
  lastItemName?: string
  submitting?: boolean
}>()

const emit = defineEmits<{
  pick: [scriptId: string]
  back: []
}>()

const { t } = useI18n()
const keyword = ref('')

const results = computed(() => {
  const q = keyword.value.trim().toLowerCase()
  if (!q) return props.catalog
  return props.catalog.filter(item =>
    `${item.name} ${item.typeLabel} ${item.type}`.toLowerCase().includes(q)
  )
})

function onEnter() {
  if (results.value.length === 1 && !props.submitting) {
    emit('pick', results.value[0].id)
  }
}
</script>

<template>
  <div class="picker-panel">
    <button v-if="isReplacing && currentName" type="button" class="link" @click="$emit('back')">
      <ArrowLeftOutlined /> {{ t('core.queue.flow.backToTask', { name: currentName }) }}
    </button>
    <h2>
      {{
        isReplacing
          ? t('core.queue.flow.replaceScript')
          : hasItems
            ? t('core.queue.flow.addScript')
            : t('core.queue.flow.addFirstScript')
      }}
    </h2>
    <p class="context">
      {{
        isReplacing
          ? t('core.queue.flow.replaceHint')
          : hasItems && lastItemName
            ? t('core.queue.flow.appendAfterHint', { name: lastItemName })
            : t('core.queue.flow.addFirstHint')
      }}
    </p>
    <a-input
      v-model:value="keyword"
      allow-clear
      :placeholder="t('core.queue.flow.searchScriptPlaceholder')"
      @press-enter="onEnter"
    />
    <div class="choice-list">
      <button
        v-for="item in results"
        :key="item.id"
        type="button"
        class="choice"
        :disabled="submitting"
        @click="$emit('pick', item.id)"
      >
        <QueueTaskIcon :script="item" />
        <span class="choice-name">{{ item.name }}</span>
        <span class="choice-game">{{ item.typeLabel }}</span>
        <PlusOutlined />
      </button>
      <p v-if="!results.length" class="context empty-picker">
        {{ t('core.queue.flow.noMatchingScript') }}
      </p>
    </div>
  </div>
</template>
