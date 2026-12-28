<script setup lang="ts">
import { computed, defineComponent, inject, onErrorCaptured, provide, ref } from 'vue'
import type { PluginPanelContext } from '../contract'
import { evaluateShowWhen, type LayoutNode } from './layout'
import { PANEL_CONTEXT_KEY, PANEL_REGISTRY_KEY, type PanelRegistry } from './registry'

const props = defineProps<{
  panel: PluginPanelContext
  nodes: LayoutNode[]
  registry?: PanelRegistry
  failedComponents?: Record<string, string>
}>()

// 仅隔离单个插件组件槽位的渲染异常，避免连累同一布局中的宿主组件与页脚入口。
const LayoutSlotBoundary = defineComponent({
  name: 'LayoutSlotBoundary',
  props: {
    name: { type: String, required: true },
  },
  setup(slotProps, { slots }) {
    const failed = ref(false)
    onErrorCaptured(err => {
      console.error(`[LayoutRenderer] 插件组件渲染失败: ${slotProps.name}`, err)
      failed.value = true
      return false
    })
    return () => (failed.value ? slots.fallback?.() : slots.default?.())
  },
})

const inheritedRegistry = inject(PANEL_REGISTRY_KEY, null)
const activeRegistry = computed(() => props.registry ?? inheritedRegistry)

provide(PANEL_CONTEXT_KEY, props.panel)
if (props.registry) provide(PANEL_REGISTRY_KEY, props.registry)

const visibleNodes = computed(() =>
  props.nodes.flatMap((node, index) => {
    if (!evaluateShowWhen(node.showWhen, props.panel.values.value as Record<string, Record<string, unknown>>)) {
      return []
    }
    const entry = activeRegistry.value?.resolve(node.use)
    return [
      {
        key: node.key ?? `${node.use}:${index}`,
        node,
        entry,
      },
    ]
  })
)
</script>

<template>
  <div class="mas-layout-root">
    <template v-for="item in visibleNodes" :key="item.key">
      <div
        class="mas-layout-node"
        :style="item.node.span ? { '--config-field-span': item.node.span } : undefined"
      >
        <LayoutSlotBoundary
          v-if="item.entry?.kind === 'block' && !failedComponents?.[item.node.use]"
          :name="item.node.use"
        >
          <component :is="item.entry.component" v-bind="item.node.props" :panel="panel" />
          <template #fallback>
            <a-alert
              type="warning"
              show-icon
              :message="`插件组件不可用：${item.node.use}`"
            />
          </template>
        </LayoutSlotBoundary>
        <LayoutSlotBoundary
          v-else-if="item.entry?.kind === 'control' && !failedComponents?.[item.node.use]"
          :name="item.node.use"
        >
          <component
            :is="item.entry.component"
            v-bind="item.node.props"
            :panel="panel"
            :group="item.node.group"
            :field="item.node.field"
          />
          <template #fallback>
            <a-alert
              type="warning"
              show-icon
              :message="`插件组件不可用：${item.node.use}`"
            />
          </template>
        </LayoutSlotBoundary>
        <a-alert
          v-else-if="failedComponents?.[item.node.use]"
          type="warning"
          show-icon
          :message="`插件组件不可用：${item.node.use}`"
        />
        <a-alert
          v-else
          type="warning"
          show-icon
          :message="`未找到组件：${item.node.use}`"
        />
      </div>
    </template>
  </div>
</template>

<style scoped>
.mas-layout-root {
  display: grid;
  grid-template-columns: repeat(24, minmax(0, 1fr));
  row-gap: 24px;
  margin-inline: -8px;
  min-width: 0;
}
.mas-layout-node {
  grid-column: span var(--config-field-span, 24);
  min-width: 0;
  padding-inline: 8px;
}
/* 保持声明顺序，仅窄竖屏改为每项一行，避免固定列间距撑爆窄窗口。 */
@media (max-width: 768px) and (max-aspect-ratio: 1/1) {
  .mas-layout-node {
    grid-column: span 24;
  }
}
</style>
