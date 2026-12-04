<script setup lang="ts">
import { FolderOpenOutlined } from '@ant-design/icons-vue'
import { useI18n } from 'vue-i18n'
import { useUserApi } from '@/composables/useUserApi'

defineProps<{ scriptId: string; userId: string }>()

const { t } = useI18n()
const { loading, openUserConfigFolder } = useUserApi()
</script>

<template>
  <a-button :loading="loading" @click="openUserConfigFolder(scriptId, userId)">
    <template #icon>
      <FolderOpenOutlined />
    </template>
    {{ t('core.comp.openConfigFolder') }}
  </a-button>
</template>
