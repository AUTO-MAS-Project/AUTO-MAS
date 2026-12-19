<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { handleExternalLink } from '@/utils/openExternal'
import {
  detailFieldKeys,
  joinSegments,
  sourceLabelKey,
  type DetailFieldKey,
  type PluginView,
} from '../pluginCenterModel'

/**
 * 已安装与市场详情共用的信息块：描述、字段网格、三类链接。
 * 缺哪项不显示哪项；超长许可证正文默认折叠只显示首行摘要，避免撑高抽屉。
 */
const props = withDefaults(defineProps<{ view: PluginView; minColumnWidth?: number }>(), {
  minColumnWidth: 180,
})
const { t } = useI18n()

const LICENSE_MAX_INLINE = 60

const LABELS: Record<DetailFieldKey, string> = {
  author: 'core.plugins.attribute.author',
  license: 'core.plugins.attribute.license',
  publisher: 'core.plugins.attribute.publisher',
  source: 'core.plugins.attribute.source',
  packageName: 'core.plugins.attribute.packageName',
  tags: 'core.plugins.tags',
  dependencies: 'core.plugins.attribute.dependencies',
}

const licenseExpanded = ref(false)
watch(
  () => props.view.uid,
  () => {
    licenseExpanded.value = false
  }
)

const isLongLicense = computed(() => {
  const text = props.view.license ?? ''
  return text.includes('\n') || text.length > LICENSE_MAX_INLINE
})

const licenseSummary = computed(() => {
  const text = (props.view.license ?? '').trim()
  if (!text) return ''
  const firstLine =
    text
      .split(/\r?\n/)
      .map(line => line.trim())
      .find(Boolean) ?? text
  return firstLine.length > LICENSE_MAX_INLINE
    ? `${firstLine.slice(0, LICENSE_MAX_INLINE)}…`
    : firstLine
})

const fields = computed(() => detailFieldKeys(props.view))
const descriptionLines = computed(() =>
  (props.view.description ?? '')
    .split(/\r?\n/)
    .map(line => line.trim())
    .filter(Boolean)
)
const textOf = (key: DetailFieldKey): string => {
  const view = props.view
  if (key === 'author') return view.author ?? ''
  if (key === 'license') return view.license ?? ''
  if (key === 'packageName') return view.packageName ?? ''
  if (key === 'publisher')
    return view.publisher ? t(`core.plugins.publisher.${view.publisher}`) : ''
  if (key === 'source' && view.kind === 'installed') {
    const labelKey = sourceLabelKey(view.source)
    return joinSegments([labelKey ? t(labelKey) : view.source, view.packageName])
  }
  return ''
}
</script>

<template>
  <div class="plugin-metadata">
    <p
      v-if="descriptionLines.length"
      class="plugin-metadata-description"
      :class="{ 'plugin-metadata-description--lines': descriptionLines.length > 1 }"
    >
      <template v-if="descriptionLines.length > 1">
        <span
          v-for="(line, index) in descriptionLines"
          :key="`${index}-${line}`"
          class="plugin-metadata-description-line"
          >{{ line }}</span
        >
      </template>
      <template v-else>{{ descriptionLines[0] }}</template>
    </p>
    <dl
      v-if="fields.length"
      class="plugin-metadata-fields"
      :style="{ gridTemplateColumns: `repeat(auto-fill, minmax(${minColumnWidth}px, 1fr))` }"
    >
      <div
        v-for="key in fields"
        :key="key"
        class="plugin-metadata-field"
        :class="{ 'is-full-row': key === 'license' && isLongLicense && licenseExpanded }"
      >
        <dt>{{ t(LABELS[key]) }}</dt>
        <dd v-if="key === 'tags'">
          <a-space wrap :size="4">
            <a-tag v-for="tag in view.tags" :key="tag" :bordered="false">{{ tag }}</a-tag>
          </a-space>
        </dd>
        <dd v-else-if="key === 'dependencies'">
          <div v-for="line in view.dependencies" :key="line" class="plugin-metadata-dependency">
            {{ line }}
          </div>
        </dd>
        <dd v-else-if="key === 'license' && isLongLicense" class="plugin-metadata-license">
          <div class="plugin-metadata-license-summary">
            <span :title="licenseSummary">{{ licenseSummary }}</span>
            <a-button
              type="link"
              size="small"
              class="plugin-metadata-license-toggle"
              @click="licenseExpanded = !licenseExpanded"
              >{{
                t(
                  licenseExpanded
                    ? 'core.plugins.featured.collapse'
                    : 'core.plugins.featured.expand'
                )
              }}</a-button
            >
          </div>
          <pre v-if="licenseExpanded" class="plugin-metadata-license-full">{{ view.license }}</pre>
        </dd>
        <dd v-else>{{ textOf(key) }}</dd>
      </div>
    </dl>
    <div v-if="view.links.length" class="plugin-metadata-links">
      <a
        v-for="link in view.links"
        :key="link.kind"
        :href="link.href"
        target="_blank"
        rel="noopener noreferrer"
        @click="handleExternalLink"
        >{{ t(`core.plugins.link.${link.kind}`) }}</a
      >
    </div>
    <slot />
  </div>
</template>

<style scoped>
.plugin-metadata {
  display: flex;
  min-width: 0;
  flex-direction: column;
  gap: 12px;
  overflow-wrap: anywhere;
}

.plugin-metadata-description {
  margin: 0;
}

.plugin-metadata-description--lines {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 8px;
}

.plugin-metadata-description-line {
  display: inline-flex;
  max-width: 100%;
  align-items: center;
  box-sizing: border-box;
  padding: 2px 10px;
  border-radius: 8px;
  background: var(--ant-color-fill-tertiary);
  line-height: 20px;
  overflow-wrap: anywhere;
}

.plugin-metadata-fields {
  display: grid;
  margin: 0;
  gap: 12px 24px;
}

.plugin-metadata-field {
  min-width: 0;
}

.plugin-metadata-field.is-full-row {
  grid-column: 1 / -1;
}

.plugin-metadata-field dt {
  color: var(--ant-color-text-secondary);
  font-size: 12px;
  line-height: 20px;
}

.plugin-metadata-field dd {
  margin: 0;
}

.plugin-metadata-dependency {
  font-family: var(--font-monospace);
  font-size: 12px;
}

.plugin-metadata-license-summary {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 4px;
}

.plugin-metadata-license-toggle {
  height: auto;
  padding: 0 2px;
  font-size: 12px;
}

.plugin-metadata-license-full {
  max-height: 220px;
  margin: 8px 0 0;
  padding: 10px;
  overflow: auto;
  border: 1px solid var(--ant-color-border-secondary);
  border-radius: 6px;
  background: var(--ant-color-fill-tertiary);
  font-family: var(--font-monospace);
  font-size: 11px;
  line-height: 18px;
  white-space: pre-wrap;
}

.plugin-metadata-links {
  display: flex;
  flex-wrap: wrap;
  gap: 8px 20px;
}
</style>
