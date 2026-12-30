<script setup lang="ts">
import { useI18n } from 'vue-i18n'

/** 插件可更新时的红色状态点，供已安装卡片、列表行和市场卡片共用。 */
const { t } = useI18n()
</script>

<template>
  <span
    class="plugin-update-dot"
    role="img"
    :aria-label="t('core.plugins.filter.update')"
    :title="t('core.plugins.filter.update')"
  />
</template>

<style scoped>
.plugin-update-dot {
  display: inline-block;
  width: 8px;
  height: 8px;
  flex: 0 0 auto;
  border-radius: 50%;
  background: var(--ant-color-error);
  box-shadow: 0 0 0 3px color-mix(in srgb, var(--ant-color-error) 16%, transparent);
}
</style>
