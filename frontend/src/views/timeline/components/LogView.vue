<script setup lang="ts">
import type { editor } from 'monaco-editor'
import { computed, onDeactivated, onUnmounted, ref, watch } from 'vue'
import { refThrottled } from '@vueuse/core'
import { useI18n } from 'vue-i18n'
import DownloadLogLine from '@/components/DownloadLogLine.vue'
import VueMonacoEditor from '@/components/LocalMonacoEditor'
import { useDownloadLogStyle } from '@/composables/useDownloadLogStyle'
import { useLogHighlight } from '@/composables/useLogHighlight'
import { useTheme } from '@/composables/useTheme'
import type { WSTaskPrefetchData } from '@/services/websocket/types'

/** 一次运行的日志：在跑的跟到最后一行，跑完的从头看，或者翻到点的那一刻。 */
const props = defineProps<{
  title: string
  log: string
  /** 第一行在完整日志里是第几行：在跑的只推最近一段 */
  firstLine: number
  prefetch?: WSTaskPrefetchData | null
  /** 看的是哪一次；同一次跑完了不算换 */
  runKey: string | null
  running: boolean
  /** 翻到 log 的第几行，给一次翻一次 */
  jumpTo?: { line: number }
  emptyText: string
  /** 页面藏起来时不跟着刷 */
  active: boolean
}>()

const { t } = useI18n()

/** 编辑器里最多放这么多字，再长滚起来会卡 */
const LIMIT = 120_000
/** 在跑的日志推得很密，隔这么久换一次 */
const PACE = 200

interface Shown {
  key: string | null
  text: string
  /** 头上少了几行；行号照旧接着完整日志排 */
  dropped: number
  firstLine: number
}
const latest = computed<Shown>(old => {
  if (old && !props.active) return old
  const { runKey: key, log, firstLine } = props
  const cut = log.length > LIMIT ? log.indexOf('\n', log.length - LIMIT) + 1 : 0
  if (!cut) return { key, text: log, dropped: 0, firstLine }
  const lost = log.slice(0, cut).split('\n').length - 1
  // 截掉的地方写一句，占一行
  const text = `${t('core.scheduler.log.truncated')}\n${log.slice(cut)}`
  return { key, text, dropped: lost - 1, firstLine: firstLine + lost - 1 }
})
const paced = refThrottled(latest, PACE)
/** 换了一次的、跑完了的马上换，不等 */
const shown = computed(() =>
  props.running && paced.value.key === latest.value.key ? paced.value : latest.value
)

const { isDark } = useTheme()
const { downloadClasses, downloadVariables } = useDownloadLogStyle(isDark)
const { registerLogLanguage, editorTheme, editorConfig } = useLogHighlight()
const options = computed(() => ({
  readOnly: true,
  minimap: { enabled: false },
  scrollBeyondLastLine: false,
  fontSize: editorConfig.value.fontSize,
  fontFamily: 'SFMono-Regular, Consolas, Liberation Mono, Menlo, Courier, monospace',
  lineHeight: editorConfig.value.lineHeight * editorConfig.value.fontSize,
  lineNumbers: (line: number) => String(line + shown.value.firstLine - 1),
  wordWrap: 'on' as const,
  automaticLayout: true,
  scrollbar: { useShadows: false, verticalScrollbarSize: 10, horizontalScrollbarSize: 10 },
  folding: false,
  renderLineHighlight: 'none' as const,
  occurrencesHighlight: 'off' as const,
  unicodeHighlight: { ambiguousCharacters: false, invisibleCharacters: false },
}))

const following = ref(props.running)
let view: editor.IStandaloneCodeEditor | null = null
let layout: { dispose(): void } | null = null
/** 自由浏览看到了哪：换正文前、离开页面前记下 */
let top = 0
let kept: editor.ICodeEditorViewState | null = null

/** 跟着的到最后；没跟的翻到点的那一刻，没点过就从头。 */
function seek() {
  const lines = view?.getModel()?.getLineCount()
  if (!view || !lines) return
  if (following.value) {
    view.revealLine(lines)
    view.setScrollTop(view.getScrollHeight())
    return
  }
  const line = Math.max(1, (props.jumpTo?.line ?? 1) - shown.value.dropped)
  view.setScrollTop(view.getTopForLineNumber(line), 1) // 1 = 不要滚动动画
}
watch(
  () => props.runKey,
  () => (following.value = props.running)
)
watch(
  () => props.jumpTo,
  to => to && (following.value = false)
)
watch(() => props.jumpTo, seek, { flush: 'post' })
watch(following, on => on && seek(), { flush: 'post' })
// 换正文时编辑器自己会挪：换了一次的重新翻，自由浏览的按回原处；前面又截掉几行的，往上收这几行
watch(shown, (now, old) => {
  if (!view) return
  const first = old.dropped ? 2 : 1 // 截过的，第 1 行一直是那句说明
  const gone = view.getTopForLineNumber(first + now.firstLine - old.firstLine)
  top = view.getScrollTop() - gone + view.getTopForLineNumber(first)
})
watch(
  shown,
  (now, old) => {
    if (following.value || now.key !== old.key) seek()
    else view?.setScrollTop(top, 1)
  },
  { flush: 'post' }
)

function mounted(instance: editor.IStandaloneCodeEditor) {
  view = instance
  layout?.dispose()
  // 页面藏起来再拿回来，编辑器会滚到最后
  layout = instance.onDidLayoutChange(() => {
    if (!props.active) return
    if (following.value) seek()
    else if (kept) instance.restoreViewState(kept)
    kept = null
  })
  seek()
}
onDeactivated(() => (kept = view?.saveViewState() ?? null))
onUnmounted(() => layout?.dispose())
</script>

<template>
  <div class="log-view app-page-section">
    <div class="log-head">
      <h3>{{ title }}</h3>
      <DownloadLogLine
        v-if="prefetch"
        :data="prefetch"
        class="log-prefetch"
        :class="downloadClasses"
        :style="{ ...downloadVariables, fontSize: `${editorConfig.fontSize}px` }"
      />
      <a-button size="small" :aria-pressed="following" @click="following = !following">
        {{ following ? t('core.scheduler.log.follow') : t('core.scheduler.log.browse') }}
      </a-button>
    </div>
    <div v-if="!shown.text" class="log-empty">
      <NoData :image-style="{ height: '56px' }" :description="emptyText || false" />
    </div>
    <div v-else class="log-text">
      <VueMonacoEditor
        :value="shown.text"
        language="logfile"
        :theme="editorTheme"
        :options="options"
        @before-mount="registerLogLanguage"
        @mount="mounted"
      />
    </div>
  </div>
</template>

<style src="@/components/downloadLog.css"></style>
<style scoped>
.log-view {
  display: flex;
  flex-direction: column;
  height: 100%;
  overflow: hidden;
}

.log-head {
  display: flex;
  flex: none;
  align-items: center;
  gap: 8px;
  min-height: 40px;
  padding: 4px 8px 4px 16px;
  border-bottom: 1px solid var(--ant-color-border-secondary);
}

.log-head h3 {
  flex: 1 0 auto;
  margin: 0;
  color: var(--ant-color-text-heading);
  font-weight: var(--app-page-card-title-weight);
  font-size: 13px;
}

.log-prefetch {
  min-width: 0;
  font-family: 'SFMono-Regular', Consolas, 'Liberation Mono', Menlo, Courier, monospace;
  text-align: right;
}

.log-text,
.log-empty {
  flex: 1;
  min-height: 0;
}

.log-empty {
  display: grid;
  place-items: center;
}
</style>
