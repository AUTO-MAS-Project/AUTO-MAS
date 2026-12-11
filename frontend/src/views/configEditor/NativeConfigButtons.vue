<script setup lang="ts">
import { useI18n } from 'vue-i18n'
import type { useDeclarativeConfigEditor } from './useDeclarativeConfigEditor'

const props = defineProps<{
  editor: ReturnType<typeof useDeclarativeConfigEditor>
  scriptType: string
  locked: boolean
}>()
const { t } = useI18n()
const { activeFields, busy, loading, native, nativeActions, startNative } = props.editor
</script>

<template>
  <a-space v-if="nativeActions.length && !native.taskId.value">
    <a-button
      v-for="hint in nativeActions"
      :key="hint.field"
      :disabled="hint.editable !== true || locked || busy || loading || !!activeFields.length"
      :loading="
        native.configLoading.value &&
        native.currentSessionViewOnly.value === (hint.format === 'native-config-view')
      "
      @click="startNative(hint)"
    >
      {{
        hint.format === 'native-config-view'
          ? t('core.scheduler.mode.scriptView')
          : t('core.edit.openConfigWindow', { script: scriptType })
      }}
    </a-button>
  </a-space>
</template>
