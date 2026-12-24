<script setup lang="ts">
import { computed } from 'vue'
import { DownOutlined, EyeOutlined, SettingOutlined } from '@ant-design/icons-vue'
import type { ConfigOperation } from '@/shared/composables/scriptConfig'

const props = defineProps<{
  actions: ConfigOperation[]
  configLabel: string
  viewLabel: string
  disabled?: boolean
  compact?: boolean
}>()
defineEmits<{ start: [operation: ConfigOperation] }>()
const canEdit = computed(() => props.actions.includes('config'))
const canView = computed(() => props.actions.includes('view'))
</script>

<template>
  <a-dropdown-button
    v-if="canEdit && canView"
    class="config-source-action"
    :size="compact ? 'middle' : 'large'"
    :trigger="['click']"
    :disabled="disabled"
    @click="$emit('start', 'config')"
  >
    <SettingOutlined v-if="compact" />
    <span>{{ configLabel }}</span>
    <template #icon><DownOutlined :aria-label="viewLabel" /></template>
    <template #overlay>
      <a-menu>
        <a-menu-item key="view" :disabled="disabled" @click="$emit('start', 'view')">
          {{ viewLabel }}
        </a-menu-item>
      </a-menu>
    </template>
  </a-dropdown-button>
  <a-button
    v-else-if="canEdit || canView"
    class="config-source-action"
    :size="compact ? 'middle' : 'large'"
    :disabled="disabled"
    @click="$emit('start', canEdit ? 'config' : 'view')"
  >
    <template v-if="compact" #icon>
      <SettingOutlined v-if="canEdit" />
      <EyeOutlined v-else />
    </template>
    {{ canEdit ? configLabel : viewLabel }}
  </a-button>
</template>

<style scoped>
.config-source-action.ant-btn:not(:disabled),
.config-source-action :deep(.ant-btn:not(:disabled)) {
  color: var(--ant-color-primary);
  border-color: currentColor;
  background: var(--ant-color-primary-bg);
}

.config-source-action.ant-btn:not(:disabled):is(:hover, :focus-visible),
.config-source-action
  :deep(.ant-btn:not(:disabled):is(:hover, :focus-visible, .ant-dropdown-open)) {
  background: var(--ant-color-primary-bg-hover);
}
</style>
