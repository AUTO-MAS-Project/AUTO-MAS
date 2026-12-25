<template>
  <a
    class="doc-link"
    :href="href"
    target="_blank"
    rel="noreferrer"
    :aria-label="title"
    :title="title"
    @click.prevent="openDocs"
  >
    <BookOutlined aria-hidden="true" />
  </a>
</template>

<script setup lang="ts">
import { useI18n } from 'vue-i18n'
import { computed } from 'vue'
import { BookOutlined } from '@ant-design/icons-vue'
import { localizeDocUrl, openExternalUrl, openHelpLink } from '@/platform/runtime/openExternal'
import type { AnalyticsEventProps } from '@/platform/telemetry/analyticsTypes'
import { useLocale } from '@/platform/i18n/useLocale'
import { useRoute } from 'vue-router'

const props = defineProps<{
  url: string
  label?: string
  /** 固定地址沿用普通外链的打开方式，不改写语言路径。 */
  direct?: boolean
  entrySource?: AnalyticsEventProps['help_link_requested']['entry_source']
}>()
const route = useRoute()
const entrySource = computed(
  () =>
    props.entrySource ??
    (route.name === 'Home'
      ? 'home'
      : route.name === 'Settings'
        ? 'settings'
        : route.name === 'Initialization'
          ? 'initialization'
          : /ScriptEdit|UserEdit|SetupWizard/.test(String(route.name))
            ? 'script'
            : 'other')
)
const { t } = useI18n()
const { locale } = useLocale()
const title = computed(() => props.label ?? t('core.common.viewPageDocs'))
const href = computed(() => (props.direct ? props.url : localizeDocUrl(props.url, locale.value)))

function openDocs() {
  if (props.direct) return openExternalUrl(href.value)
  return openHelpLink(href.value, 'docs', entrySource.value)
}
</script>

<style scoped>
.doc-link {
  display: inline-flex;
  flex-shrink: 0;
  align-items: center;
  justify-content: center;
  width: 40px;
  height: 40px;
  font-size: 24px;
  color: var(--ant-color-primary);
}
</style>
