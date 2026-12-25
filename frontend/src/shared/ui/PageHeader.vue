<script setup lang="ts">
import type { Component } from 'vue'

withDefaults(
  defineProps<{
    title?: string
    subtitle?: string
    icon?: Component | unknown
  }>(),
  {
    title: '',
    subtitle: undefined,
    icon: undefined,
  }
)
</script>

<template>
  <header class="app-page-header">
    <div class="page-header-main">
      <slot name="leading" />
      <div class="page-header-heading">
        <div class="page-header-title-row">
          <slot name="title">
            <h1 class="app-page-title">
              <component :is="icon" v-if="icon" />
              {{ title }}
            </h1>
          </slot>
          <div v-if="$slots.meta" class="page-header-meta">
            <slot name="meta" />
          </div>
        </div>
        <p v-if="subtitle" class="page-header-subtitle">{{ subtitle }}</p>
      </div>
    </div>
    <div v-if="$slots.search" class="page-header-search">
      <slot name="search" />
    </div>
    <div v-if="$slots.actions" class="page-header-actions">
      <slot name="actions" />
    </div>
  </header>
</template>

<style scoped>
.page-header-main,
.page-header-actions,
.page-header-title-row,
.page-header-meta {
  display: flex;
  align-items: center;
  min-width: 0;
}

.page-header-main {
  gap: 8px;
  max-width: 100%;
}

/* 先按标题宽度排布，副标题只在分配到的剩余空间内折行。 */
.page-header-main:has(.page-header-subtitle) {
  flex-grow: 1;
}

.page-header-heading {
  display: flex;
  flex-direction: column;
  min-width: 0;
  flex: 1;
}

.page-header-title-row {
  flex-wrap: wrap;
  gap: 12px;
}

.page-header-title-row:has(.doc-link) {
  column-gap: 8px;
}

.page-header-meta {
  gap: 8px;
}

.page-header-search {
  flex: 1 1 160px;
  min-width: 0;
}

.page-header-subtitle {
  contain: inline-size;
  overflow-wrap: anywhere;
  margin: 4px 0 0;
  color: var(--ant-color-text-secondary);
  font-size: 13px;
  line-height: 20px;
}

.page-header-actions {
  margin-inline-start: auto;
  gap: 8px;
}

.page-header-actions,
.page-header-actions > :slotted(.ant-space) {
  max-width: 100%;
  flex-wrap: wrap;
  justify-content: flex-end;
}
</style>
