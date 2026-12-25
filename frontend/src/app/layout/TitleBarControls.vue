<template>
  <!-- 远程网页没有原生窗口，标题栏右侧改为退出登录 -->
  <form v-if="isRemoteWeb" action="/logout" method="post">
    <a-button html-type="submit" type="text" size="small">
      {{ t('bootstrap.comp.remoteSignOut') }}
    </a-button>
  </form>
  <WindowControls v-else :show-controls="showControls" />
</template>

<script setup lang="ts">
import { useI18n } from 'vue-i18n'
import WindowControls from '@/app/layout/WindowControls.vue'
import { isRemoteWeb } from '@/platform/runtime/environment'

defineProps<{ showControls: boolean }>()

const { t } = useI18n()
</script>
