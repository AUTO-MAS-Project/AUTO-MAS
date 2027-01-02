<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRoute, useRouter } from 'vue-router'
import { useDownloadCenterStore } from '@/core/download/useDownloadCenter'

defineOptions({ name: 'ResourceCenterBar' })

type ResourceTab = 'plugins' | 'appearance' | 'downloads'

const { t } = useI18n()
const route = useRoute()
const router = useRouter()
const downloadStore = useDownloadCenterStore()

const activeTab = computed<ResourceTab | null>(() => {
  const path = route.path
  if (path === '/plugins' || path === '/plugins/market' || path === '/plugins/updates') {
    return 'plugins'
  }
  if (path === '/theme-store') return 'appearance'
  if (path === '/downloads') return 'downloads'
  return null
})

function handleTabChange(key: string | number): void {
  const next = key as ResourceTab
  if (next === activeTab.value) return
  if (next === 'plugins') void router.push('/plugins')
  else if (next === 'appearance') void router.push('/theme-store')
  else if (next === 'downloads') void router.push('/downloads')
}
</script>

<template>
  <header
    v-if="activeTab !== null"
    class="resource-center-header"
    :aria-label="t('core.resourceCenter.title')"
  >
    <h1 class="resource-center-title app-page-title">{{ t('core.resourceCenter.title') }}</h1>
    <span class="resource-center-divider" aria-hidden="true" />
    <a-tabs
      :active-key="activeTab"
      :animated="false"
      class="resource-center-tabs"
      @change="handleTabChange"
    >
      <a-tab-pane key="plugins" :tab="t('core.resourceCenter.tabs.plugins')" />
      <a-tab-pane key="appearance" :tab="t('core.resourceCenter.tabs.appearance')" />
      <a-tab-pane key="downloads">
        <template #tab>
          <span class="resource-center-tab-label">
            <span>{{ t('core.resourceCenter.tabs.downloads') }}</span>
            <span v-if="downloadStore.activeCount > 0" class="resource-center-badge">
              {{ downloadStore.activeCount }}
            </span>
          </span>
        </template>
      </a-tab-pane>
    </a-tabs>
    <span class="resource-center-intro">{{ t('core.resourceCenter.subtitle') }}</span>
  </header>
</template>

<style scoped>
/* 标题与页签同行排布，共用一条底部分隔线，把纵向空间留给正文内容 */
.resource-center-header {
  flex: 0 0 auto;
  display: flex;
  align-items: center;
  gap: 20px;
  min-width: 0;
  margin-bottom: 10px;
  border-bottom: 1px solid var(--ant-color-border-secondary);
}

.resource-center-title {
  flex: 0 0 auto;
  margin: 0;
  padding-bottom: 8px;
  color: var(--app-page-title-color, var(--ant-color-text));
  background: none;
  font-size: 22px;
  line-height: 28px;
  font-weight: 700;
  white-space: nowrap;
  -webkit-text-fill-color: currentcolor;
}

.resource-center-divider {
  flex: 0 0 auto;
  width: 1px;
  height: 16px;
  margin-bottom: 8px;
  background: var(--ant-color-border-secondary);
}

.resource-center-tabs {
  flex: 1;
  min-width: 0;
  margin-bottom: -1px;
}

.resource-center-tabs :deep(.ant-tabs-nav) {
  margin: 0;
}

.resource-center-tabs :deep(.ant-tabs-nav::before) {
  display: none;
}

.resource-center-tabs :deep(.ant-tabs-content-holder) {
  display: none;
}

.resource-center-tabs :deep(.ant-tabs-tab) {
  padding: 4px 0 11px;
  color: var(--ant-color-text-secondary);
  font-size: 14px;
  transition: color 0.16s ease;
}

.resource-center-tabs :deep(.ant-tabs-tab + .ant-tabs-tab) {
  margin-left: 24px;
}

.resource-center-tabs :deep(.ant-tabs-tab:hover),
.resource-center-tabs :deep(.ant-tabs-tab-active .ant-tabs-tab-btn) {
  color: var(--ant-color-primary);
}

.resource-center-tabs :deep(.ant-tabs-ink-bar) {
  height: 2px;
  border-radius: 1px;
  background: var(--ant-color-primary);
}

.resource-center-tab-label {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}

.resource-center-badge {
  display: inline-flex;
  min-width: 18px;
  height: 18px;
  padding: 0 5px;
  align-items: center;
  justify-content: center;
  border-radius: 999px;
  background: var(--ant-color-primary);
  color: #fff;
  font-size: 11px;
  font-weight: 600;
  line-height: 1;
}

.resource-center-intro {
  flex: 0 1 auto;
  margin-left: auto;
  padding-bottom: 8px;
  color: var(--ant-color-text-tertiary);
  font-size: 12px;
  line-height: 20px;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

@media (max-width: 820px) {
  .resource-center-intro {
    display: none;
  }
}
</style>
