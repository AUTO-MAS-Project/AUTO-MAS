<script setup lang="ts">
import { FolderOpenOutlined } from '@ant-design/icons-vue'
import { useI18n } from 'vue-i18n'
import { useUserApi } from '@/platform/scripts/useUserApi'
import { isRemoteWeb } from '@/platform/runtime/environment'

defineProps<{ scriptId: string; userId: string }>()

const { t } = useI18n()
const { loading, openUserConfigFolder } = useUserApi()
</script>

<template>
  <!-- 浏览器打不开主机上的文件夹，远程网页不显示 -->
  <a-button v-if="!isRemoteWeb" :loading="loading" @click="openUserConfigFolder(scriptId, userId)">
    <template #icon>
      <FolderOpenOutlined />
    </template>
    {{ t('core.comp.openConfigFolder') }}
  </a-button>
</template>
