<template>
  <div
    ref="rootRef"
    :class="[contentClass, { 'config-panel-with-outline': showOutline }]"
    :inert="configLocked || disabled || saving"
    :aria-busy="saving"
  >
    <!-- 宽屏吸顶左侧章节目录浮岛（仅在长表单 >= 3 个分段时显示） -->
    <aside
      v-if="showOutline"
      class="config-outline-rail"
      :aria-label="t('bootstrap.uiEnhance.outlineTitle')"
    >
      <div class="config-outline-title">{{ t('bootstrap.uiEnhance.outlineTitle') }}</div>
      <nav
        ref="outlineListRef"
        class="config-outline-list"
        :aria-label="t('bootstrap.uiEnhance.outlineTitle')"
      >
        <SelectionIndicator
          :container-ref="outlineListRef"
          :active-key="activeSectionId"
          variant="nav"
          :traverse-ordered="true"
          :layout-key="String(sections.length)"
        />
        <button
          v-for="item in sections"
          :key="item.id"
          type="button"
          class="config-outline-item"
          :class="{ 'config-outline-item--active': activeSectionId === item.id }"
          :data-selection-key="item.id"
          :aria-current="activeSectionId === item.id ? 'location' : undefined"
          :aria-controls="item.id"
          @click="scrollToSection(item)"
        >
          {{ item.label }}
        </button>
      </nav>
    </aside>

    <div class="config-panel-body">
      <!-- 窄屏折叠章节目录入口（<= 1180px 且长表单 >= 3 个分段时显示） -->
      <div v-if="showOutline" class="config-outline-mobile">
        <button
          type="button"
          class="config-outline-mobile-toggle"
          :aria-expanded="mobileOutlineOpen"
          :aria-controls="mobileOutlineMenuId"
          @click="mobileOutlineOpen = !mobileOutlineOpen"
        >
          <span class="config-outline-mobile-heading">
            <UnorderedListOutlined />
            <span>{{ t('bootstrap.uiEnhance.outlineTitle') }}</span>
            <span class="config-outline-mobile-current">{{ activeSectionLabel }}</span>
          </span>
          <DownOutlined
            class="config-outline-mobile-arrow"
            :class="{ 'config-outline-mobile-arrow--open': mobileOutlineOpen }"
          />
        </button>
        <nav
          v-if="mobileOutlineOpen"
          :id="mobileOutlineMenuId"
          class="config-outline-mobile-pills"
          :aria-label="t('bootstrap.uiEnhance.outlineTitle')"
        >
          <button
            v-for="item in sections"
            :key="item.id"
            type="button"
            class="config-outline-pill"
            :class="{ 'config-outline-pill--active': activeSectionId === item.id }"
            :aria-current="activeSectionId === item.id ? 'location' : undefined"
            :aria-controls="item.id"
            @click="scrollToSection(item, true)"
          >
            {{ item.label }}
          </button>
        </nav>
      </div>

      <ConfigProvider :component-disabled="configLocked || disabled">
        <a-alert
          v-if="configLocked"
          class="config-lock-alert"
          type="warning"
          show-icon
          :message="t('core.edit.configLocked')"
        />
        <slot :locked="configLocked" />
        <GameBindingFields v-if="showBottomGameBinding" :script-id="scriptId" />
      </ConfigProvider>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref } from 'vue'
import { useRoute } from 'vue-router'
import { useI18n } from 'vue-i18n'
import { ConfigProvider } from 'ant-design-vue'
import { DownOutlined, UnorderedListOutlined } from '@ant-design/icons-vue'
import { useScriptConfigLock } from '@/core/scripts/useScriptConfigLock'
import GameBindingFields from '@/plugin-panel/widgets/GameBindingFields.vue'
import SelectionIndicator from '@/shared/ui/SelectionIndicator.vue'
import { isInterfaceMotionActive } from '@/shared/utils/interfaceMotion'

interface OutlineItem {
  id: string
  label: string
  heading: HTMLElement
  element: HTMLElement
}

const SECTION_OFFSET = 24
let outlineInstanceSequence = 0

const props = withDefaults(
  defineProps<{
    scriptId: string
    userId?: string
    contentClass: string
    disabled?: boolean
    saving?: boolean
    gameBinding?: 'auto' | 'none'
  }>(),
  { gameBinding: 'auto', userId: undefined }
)

const { t } = useI18n()
const route = useRoute()
const { configLocked } = useScriptConfigLock(() =>
  props.userId ? { scriptId: props.scriptId, userId: props.userId } : props.scriptId
)
const isAccountPage = computed(() => typeof route.params.userId === 'string')
const isExcludedSubPage = computed(
  () =>
    route.meta.scriptPage === 'userAdd' ||
    route.path.includes('/users/add/') ||
    route.path.includes('/cultivation')
)
const showBottomGameBinding = computed(
  () => props.gameBinding !== 'none' && !isExcludedSubPage.value && isAccountPage.value
)

const instanceId = ++outlineInstanceSequence
const mobileOutlineMenuId = `config-outline-mobile-menu-${instanceId}`

const rootRef = ref<HTMLElement | null>(null)
const outlineListRef = ref<HTMLElement | null>(null)
const sections = ref<OutlineItem[]>([])
const activeSectionId = ref('')
const mobileOutlineOpen = ref(false)

const showOutline = computed(() => sections.value.length >= 3)
const activeSectionLabel = computed(
  () => sections.value.find(item => item.id === activeSectionId.value)?.label ?? ''
)

let observer: MutationObserver | null = null
let scanTimer: number | null = null
let scrollFrame: number | null = null
let scroller: HTMLElement | null = null
let listeningWindowScroll = false
let sectionSequence = 0
let clickedSection: { id: string; top: number; settled: boolean } | null = null
let disposed = false

const hasScrollableOverflowY = (el: HTMLElement): boolean => {
  if (typeof window.getComputedStyle !== 'function') return false
  const overflowY = window.getComputedStyle(el).overflowY
  return overflowY === 'auto' || overflowY === 'scroll' || overflowY === 'overlay'
}

const canScrollVertically = (el: HTMLElement): boolean =>
  hasScrollableOverflowY(el) && el.scrollHeight > el.clientHeight + 1

const findScrollContainer = (root: HTMLElement): HTMLElement | null => {
  let firstOverflowCandidate: HTMLElement | null = null
  let cursor: HTMLElement | null = root.parentElement
  while (cursor && cursor !== document.body && cursor !== document.documentElement) {
    if (canScrollVertically(cursor)) {
      return cursor
    }
    if (!firstOverflowCandidate && hasScrollableOverflowY(cursor)) {
      firstOverflowCandidate = cursor
    }
    cursor = cursor.parentElement
  }

  const contentArea = document.querySelector<HTMLElement>('.content-area')
  if (contentArea && canScrollVertically(contentArea)) {
    return contentArea
  }
  return (
    firstOverflowCandidate ??
    (contentArea && hasScrollableOverflowY(contentArea) ? contentArea : null)
  )
}

const syncActiveSection = () => {
  if (disposed || !sections.value.length) return
  const containerTop = scroller ? scroller.getBoundingClientRect().top : 0

  if (clickedSection) {
    if (scroller) {
      const reachedTarget = Math.abs(scroller.scrollTop - clickedSection.top) <= 2
      if (!clickedSection.settled || reachedTarget) {
        clickedSection.settled ||= reachedTarget
        activeSectionId.value = clickedSection.id
        return
      }
      clickedSection = null
    } else {
      activeSectionId.value = clickedSection.id
      return
    }
  }

  let current = sections.value[0]
  for (const section of sections.value) {
    if (section.heading.getBoundingClientRect().top <= containerTop + SECTION_OFFSET + 1) {
      current = section
    }
  }

  if (
    scroller &&
    scroller.scrollHeight > scroller.clientHeight + 1 &&
    scroller.scrollTop + scroller.clientHeight >= scroller.scrollHeight - 1
  ) {
    current = sections.value[sections.value.length - 1]
  }

  activeSectionId.value = current.id
}

const scheduleScrollSync = () => {
  if (disposed || scrollFrame !== null) return
  if (typeof requestAnimationFrame !== 'function') {
    syncActiveSection()
    return
  }
  scrollFrame = requestAnimationFrame(() => {
    scrollFrame = null
    syncActiveSection()
  })
}

const clearClickedSection = () => {
  clickedSection = null
  scheduleScrollSync()
}

const detachScrollListeners = () => {
  if (scroller) {
    scroller.removeEventListener('scroll', scheduleScrollSync)
    scroller.removeEventListener('wheel', clearClickedSection)
    scroller.removeEventListener('touchstart', clearClickedSection)
    scroller.removeEventListener('pointerdown', clearClickedSection)
    scroller.removeEventListener('keydown', clearClickedSection)
    scroller = null
  }
  if (listeningWindowScroll) {
    window.removeEventListener('scroll', scheduleScrollSync)
    window.removeEventListener('wheel', clearClickedSection)
    listeningWindowScroll = false
  }
}

const attachScrollListeners = () => {
  const root = rootRef.value
  if (!root) return
  const nextScroller = findScrollContainer(root)
  if (nextScroller === scroller && (nextScroller !== null || listeningWindowScroll)) return

  detachScrollListeners()
  if (nextScroller) {
    scroller = nextScroller
    scroller.addEventListener('scroll', scheduleScrollSync, { passive: true })
    scroller.addEventListener('wheel', clearClickedSection, { passive: true })
    scroller.addEventListener('touchstart', clearClickedSection, { passive: true })
    scroller.addEventListener('pointerdown', clearClickedSection, { passive: true })
    scroller.addEventListener('keydown', clearClickedSection)
  } else {
    listeningWindowScroll = true
    window.addEventListener('scroll', scheduleScrollSync, { passive: true })
    window.addEventListener('wheel', clearClickedSection, { passive: true })
  }
}

const handleWindowResize = () => {
  attachScrollListeners()
  scheduleScrollSync()
}

const collectSections = () => {
  const root = rootRef.value
  if (!root || typeof root.querySelectorAll !== 'function') return
  attachScrollListeners()
  const headings = Array.from(
    root.querySelectorAll<HTMLElement>('.form-section > .section-header h3')
  )
  const items: OutlineItem[] = []
  headings.forEach(heading => {
    const label = heading.textContent?.replace(/\s+/g, ' ').trim() ?? ''
    if (!label) return
    const section = heading.closest<HTMLElement>('.form-section') ?? heading
    heading.id ||= `cfg-sec-${instanceId}-${sectionSequence++}`
    heading.tabIndex = -1
    items.push({ id: heading.id, label, heading, element: section })
  })
  sections.value = items
  if (items.length && !items.some(item => item.id === activeSectionId.value)) {
    activeSectionId.value = items[0].id
  }
  syncActiveSection()
}

const scheduleCollect = () => {
  if (scanTimer !== null) window.clearTimeout(scanTimer)
  scanTimer = window.setTimeout(() => {
    scanTimer = null
    collectSections()
  }, 120)
}

const scrollToSection = async (item: OutlineItem, closeMobile = false) => {
  activeSectionId.value = item.id
  if (closeMobile) {
    mobileOutlineOpen.value = false
    await nextTick()
    if (disposed) return
  }

  attachScrollListeners()

  const behavior: ScrollBehavior = isInterfaceMotionActive() ? 'smooth' : 'auto'
  item.heading.focus?.({ preventScroll: true })

  if (scroller) {
    const rawTop =
      scroller.scrollTop +
      item.heading.getBoundingClientRect().top -
      scroller.getBoundingClientRect().top -
      SECTION_OFFSET
    const maxScroll = Math.max(0, scroller.scrollHeight - scroller.clientHeight)
    const targetTop = Math.max(0, Math.min(rawTop, maxScroll))
    clickedSection = { id: item.id, top: targetTop, settled: false }
    if (typeof scroller.scrollTo === 'function') {
      scroller.scrollTo({ top: targetTop, behavior })
    } else {
      scroller.scrollTop = targetTop
    }
  } else {
    clickedSection = { id: item.id, top: 0, settled: false }
    item.element.scrollIntoView?.({ behavior, block: 'start' })
  }
}

onMounted(() => {
  window.addEventListener('keydown', clearClickedSection)
  window.addEventListener('resize', handleWindowResize, { passive: true })
  void nextTick(() => {
    if (disposed) return
    collectSections()
    if (
      rootRef.value &&
      typeof rootRef.value.querySelectorAll === 'function' &&
      typeof MutationObserver !== 'undefined' &&
      typeof Node !== 'undefined' &&
      rootRef.value instanceof Node
    ) {
      observer = new MutationObserver(scheduleCollect)
      observer.observe(rootRef.value, { childList: true, subtree: true })
    }
  })
})

onBeforeUnmount(() => {
  disposed = true
  window.removeEventListener('keydown', clearClickedSection)
  window.removeEventListener('resize', handleWindowResize)
  if (scanTimer !== null) window.clearTimeout(scanTimer)
  if (scrollFrame !== null && typeof cancelAnimationFrame === 'function') {
    cancelAnimationFrame(scrollFrame)
  }
  detachScrollListeners()
  observer?.disconnect()
  observer = null
})
</script>

<style scoped>
.config-lock-alert {
  margin-bottom: 16px;
}

.config-panel-with-outline {
  display: grid;
  grid-template-columns: 184px minmax(0, 1fr);
  gap: 16px;
  align-items: start;
}

.config-panel-body {
  min-width: 0;
}

.config-outline-rail {
  position: sticky;
  top: 10px;
  padding: 10px 8px;
  border-radius: var(--app-radius-card, 12px);
  border: 1px solid var(--app-page-surface-border-color, var(--app-border));
  background: var(--app-appearance-surface-bg, var(--app-surface-panel));
  box-shadow: var(--app-shadow-card);
  max-height: calc(100vh - 180px);
  overflow-y: auto;
}

.config-outline-title {
  padding: 2px 10px 8px;
  font-size: 11.5px;
  font-weight: 600;
  color: var(--ant-color-text-tertiary);
}

.config-outline-list {
  position: relative;
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.config-outline-item {
  position: relative;
  z-index: 1;
  width: 100%;
  padding: 7px 10px;
  border: 1px solid transparent;
  border-radius: 8px;
  background: transparent;
  color: var(--ant-color-text-secondary);
  font-size: 12.5px;
  font-weight: 500;
  line-height: 1.4;
  text-align: left;
  cursor: pointer;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  transition: color var(--app-dur-fast) var(--app-ease);
}

.config-outline-item:hover:not(.config-outline-item--active) {
  color: var(--ant-color-text);
  background: var(--app-bg-hover);
}

.config-outline-item--active {
  color: var(--app-primary-text);
  font-weight: 600;
}

.config-outline-mobile {
  display: none;
  margin-bottom: 14px;
  border-radius: var(--app-radius-ctrl, 8px);
  border: 1px solid var(--app-border);
  background: var(--app-surface-elevated);
  overflow: hidden;
}

.config-outline-mobile-toggle {
  width: 100%;
  padding: 8px 12px;
  border: 0;
  background: transparent;
  color: var(--ant-color-text);
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  font-size: 12.5px;
  font-weight: 600;
  cursor: pointer;
}

.config-outline-mobile-heading {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
}

.config-outline-mobile-current {
  font-weight: 500;
  color: var(--app-primary-text);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.config-outline-mobile-arrow {
  font-size: 11px;
  color: var(--ant-color-text-tertiary);
  transition: transform 180ms var(--app-ease);
}

.config-outline-mobile-arrow--open {
  transform: rotate(180deg);
}

.config-outline-mobile-pills {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  padding: 8px 12px 10px;
  border-top: 1px solid var(--app-border);
}

.config-outline-pill {
  padding: 4px 10px;
  border-radius: 999px;
  border: 1px solid var(--app-border);
  background: var(--app-surface-panel);
  color: var(--ant-color-text-secondary);
  font-size: 12px;
  font-weight: 500;
  cursor: pointer;
}

.config-outline-pill--active {
  border-color: var(--app-primary-border);
  background: var(--app-primary-soft);
  color: var(--app-primary-text);
  font-weight: 600;
}

@media (max-width: 1180px) {
  .config-panel-with-outline {
    grid-template-columns: 1fr;
  }

  .config-outline-rail {
    display: none;
  }

  .config-outline-mobile {
    display: block;
  }
}
</style>
