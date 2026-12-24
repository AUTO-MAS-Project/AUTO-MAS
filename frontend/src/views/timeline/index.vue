<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRoute } from 'vue-router'
import { AppPage, StateView } from '@/components/ui'
import { navigateTo } from '@/router'
import { useTimelinePage } from '@/composables/useTimelinePage'
import FoldBar from './components/FoldBar.vue'
import RunPanel from './components/RunPanel.vue'
import ScriptBin from './components/ScriptBin.vue'
import TimelineBoard from './components/TimelineBoard.vue'
import TimelineHeader from './components/TimelineHeader.vue'
import { provideTimeline } from './context'
import { usePaneHeights } from './usePaneHeights'
import { useTimeline } from './useTimeline'

defineOptions({ name: 'TimelinePage' })

/** 上下之间那一道的高度，和 timelinePage.css 一致 */
const SPLIT = 16

const { t } = useI18n()
const route = useRoute()

const { loading, error, reload, lanes, collapsed } = provideTimeline(useTimeline())
/** 读出来过就一直显示，重读时不闪 */
const ready = computed(() => lanes.value.length > 0)

const body = ref<HTMLElement | null>(null)
const { top, boardHeight, folding, onSplitDown } = usePaneHeights(
  body,
  SPLIT,
  () => lanes.value.length,
  collapsed
)

// 菜单里已经没有这一页了，不把人留在这里
const { enabled } = useTimelinePage()
watch(enabled, value => {
  if (!value && route.path === '/timeline') void navigateTo('/scheduler', { replace: true })
})
</script>

<template>
  <AppPage layout="fill" class="timeline-page">
    <TimelineHeader />
    <StateView v-if="!ready" empty :loading="loading" :error="error" @retry="reload" />
    <div v-else ref="body" class="timeline-body" :class="{ folding }">
      <div class="timeline-top" :style="{ flexBasis: `${top}px` }">
        <ScriptBin />
        <RunPanel />
      </div>
      <div
        class="timeline-split"
        role="separator"
        aria-orientation="horizontal"
        :aria-label="t('core.timeline.resize')"
        @pointerdown="onSplitDown"
      />
      <div class="timeline-bottom" :class="{ collapsed }">
        <FoldBar v-if="collapsed" />
        <div
          class="timeline-board-box"
          :style="{ height: `${boardHeight}px` }"
          :inert="collapsed || undefined"
        >
          <TimelineBoard />
        </div>
      </div>
    </div>
  </AppPage>
</template>

<style scoped src="./timelinePage.css"></style>
