<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import DocLink from '@/components/DocLink.vue'
import { SCRIPT_METADATA } from '@/utils/scriptMetadata'
import { fallbackToMaaFWLogo } from '@/utils/maafwProjectIcon'
import {
  createDeclarativeI18n,
  type DeclarativeI18nScope,
} from '@/components/declarative/declarativeI18n'

const props = defineProps<{
  title: string
  scriptType: string
  logoSrc: string
  namespace?: string
  scope: DeclarativeI18nScope
}>()

const { t, te, locale } = useI18n()
const docUrl = computed(() =>
  createDeclarativeI18n(t, te, locale.value, props.namespace ?? '', props.scope).config('doc')
)
</script>

<template>
  <div class="editor-hero-heading">
    <img
      :src="logoSrc"
      :alt="scriptType"
      class="editor-hero-icon"
      @error="fallbackToMaaFWLogo($event, SCRIPT_METADATA.General.logo)"
    />
    <div class="editor-hero-meta">
      <h1 :title="title">{{ title }}</h1>
      <a-tag color="blue" class="editor-hero-tag">{{ scriptType }}</a-tag>
    </div>
    <DocLink v-if="docUrl" :url="docUrl" entry-source="script" />
    <slot />
  </div>
</template>

<style scoped>
.editor-hero-heading {
  display: flex;
  align-items: center;
  gap: 14px;
  min-width: 0;
}

.editor-hero-icon {
  width: 44px;
  height: 44px;
  border-radius: 10px;
  object-fit: contain;
  flex-shrink: 0;
}

.editor-hero-meta {
  min-width: 0;
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 2px;
}

.editor-hero-meta h1 {
  margin: 0;
  font-size: 20px;
  font-weight: 600;
  line-height: 24px;
  color: var(--ant-color-text-heading);
  max-width: 100%;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.editor-hero-tag {
  margin: 0;
  padding-inline: 6px;
  font-size: 11px;
  line-height: 16px;
}
</style>
