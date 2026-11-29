<script setup lang="ts">
import { computed, ref, onMounted, onBeforeUnmount, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { ExportOutlined } from '@ant-design/icons-vue'
import type { OverviewTarget } from '../../../../electron/services/gameOverviewProtocol'

const props = defineProps<{ target: OverviewTarget; label: string; pageVisible: boolean }>()
const { t } = useI18n()
const windowApiShow = () => window.electronAPI?.gameOverview?.showDesktop()
const element = ref<HTMLElement>()
const visible = ref(false)
const image = ref('')
const waiting = ref(false)
let observer: IntersectionObserver | undefined
onMounted(() => {
  observer = new IntersectionObserver(([entry]) => {
    visible.value = entry?.isIntersecting === true
  })
  if (element.value) observer.observe(element.value)
})
onBeforeUnmount(() => observer?.disconnect())
const source = computed(() =>
  props.target.kind === 'desktop'
    ? 'desktop/' + props.target.sessionId
    : props.target.preview
      ? props.target.gameId + '/' + props.target.deviceId
      : ''
)
watch([source, visible, () => props.pageVisible], ([key, inView, foreground], _, cleanup) => {
  const target = props.target
  const api = window.electronAPI?.gameOverview
  image.value = ''
  waiting.value = false
  if (!key || !inView || !foreground || !api) return
  waiting.value = true
  let active = true
  const stop = api.watch({ ...target }, jpeg => {
    if (!active) return
    waiting.value = false
    image.value = jpeg ? 'data:image/jpeg;base64,' + jpeg : ''
  })
  cleanup(() => {
    active = false
    stop()
  })
})
</script>
<template>
  <article ref="element" class="overview-card">
    <div class="card-title">
      <strong>{{ label }}</strong>
      <a-badge status="success" :text="t('core.games.states.0')" />
    </div>
    <div class="frame">
      <img v-if="image" :src="image" :alt="label" />
      <a-spin v-else-if="waiting" />
      <span v-else>{{ t('core.games.overview.unavailable') }}</span>
      <button
        v-if="target.kind === 'desktop'"
        class="open-frame"
        :aria-label="t('core.games.overview.show')"
        @click="windowApiShow"
      >
        <ExportOutlined />
      </button>
    </div>
  </article>
</template>
<style scoped>
.overview-card {
  min-width: 0;
  border: 1px solid var(--ant-color-border-secondary);
  border-radius: 12px;
  overflow: hidden;
}
.card-title {
  display: flex;
  gap: 8px;
  justify-content: space-between;
  align-items: center;
  padding: 8px 12px;
  min-height: 38px;
}
.card-title strong {
  overflow-wrap: anywhere;
}
.frame {
  aspect-ratio: 16 / 9;
  background: var(--ant-color-fill-secondary);
  display: grid;
  place-items: center;
  color: var(--ant-color-text-secondary);
}
.frame {
  position: relative;
}
.open-frame {
  position: absolute;
  inset: 0;
  display: flex;
  justify-content: flex-end;
  align-items: flex-start;
  background: transparent;
  border: 0;
  color: inherit;
  cursor: pointer;
  padding: 8px;
}
.open-frame > span {
  padding: 5px;
  border-radius: 4px;
  background: var(--ant-color-bg-container);
}
.frame img {
  width: 100%;
  height: 100%;
  min-height: 0;
  object-fit: contain;
}
</style>
