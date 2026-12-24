<template>
  <div class="scheduler-panel log-panel app-page-section">
    <div class="scheduler-panel-header">
      <h3>{{ title ?? t('core.scheduler.log.title') }}</h3>
      <DownloadLogLine
        v-if="renderedPrefetch"
        :data="renderedPrefetch"
        class="prefetch-status"
        :class="downloadClasses"
        :style="{ ...downloadVariables, fontSize: `${editorConfig.fontSize}px` }"
      />
      <a-button
        class="log-controls"
        size="small"
        :aria-pressed="logMode === 'follow'"
        @click="toggleLogMode"
      >
        {{ logMode === 'follow' ? t('core.scheduler.log.follow') : t('core.scheduler.log.browse') }}
      </a-button>
    </div>
    <div ref="logContentRef" class="log-content" :class="{ 'log-locked': logMode === 'follow' }">
      <div v-if="!renderedLog" class="empty-state">
        <NoData :image-style="{ height: '80px' }" :description="emptyText || false" />
      </div>
      <div v-else class="monaco-container">
        <vue-monaco-editor
          :value="renderedLog"
          language="logfile"
          :theme="editorTheme"
          :options="editorOptions"
          @before-mount="registerLogLanguage"
          @mount="handleEditorMount"
        />
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { useI18n } from 'vue-i18n'
import { useLogHighlight } from '@/composables/useLogHighlight'
import { useDownloadLogStyle } from '@/composables/useDownloadLogStyle'
import type { WSTaskPrefetchData } from '@/services/websocket/types'
import { useTheme } from '@/composables/useTheme'
import VueMonacoEditor from '@/components/LocalMonacoEditor'
import DownloadLogLine from '@/components/DownloadLogLine.vue'
import { computed, nextTick, onUnmounted, ref, shallowRef, watch } from 'vue'

const { t } = useI18n()

interface Props {
  title?: string // 缺省写「日志」
  logContent: string
  prefetch?: WSTaskPrefetchData | null
  active?: boolean
  runId?: string | null
  externalLogMode?: 'follow' | 'browse' // 外部控制的日志模式
  // 日志首行在完整日志里的行号。后端只推最近一段日志，行号得接着完整日志排。
  // 调用方（scheduler/index.vue）保证一定给值，这里不再做第二层兜底。
  firstLine: number
  // 自由浏览时翻到第几行，给一次翻一次；不给就停在原处
  jumpTo?: { line: number }
  emptyText?: string // 没有日志时写什么，缺省只放图
}

// 日志显示模式类型
type LogMode = 'follow' | 'browse'

const props = defineProps<Props>()

// 解构 props 以便在模板中直接使用（保持响应性）
const renderedLog = shallowRef('')
const renderedPrefetch = shallowRef<WSTaskPrefetchData | null>(null)
const displayFirstLine = ref(props.firstLine)
let renderTimer: number | undefined
let displayedRunId: string | null | undefined
let wasActive = false
const flushLog = () => {
  displayedRunId = props.runId
  renderedPrefetch.value = props.prefetch ?? null
  const content = props.logContent
  const dropped = Math.max(0, content.length - 120000)
  let offset = dropped ? content.indexOf('\n', dropped) + 1 : 0
  if (offset <= 0) offset = dropped
  const notice = dropped ? t('core.scheduler.log.truncated') + '\n\n' : ''
  renderedLog.value = notice + content.slice(offset)
  displayFirstLine.value =
    props.firstLine + content.slice(0, offset).split('\n').length - 1 - (dropped ? 2 : 0)
}
watch(
  () => [
    props.logContent,
    props.prefetch,
    props.firstLine,
    props.active,
    props.externalLogMode,
    props.runId,
  ],
  () => {
    if (renderTimer !== undefined && props.active === false) {
      window.clearTimeout(renderTimer)
      renderTimer = undefined
    }
    if (props.active === false) {
      wasActive = false
      return
    }
    const immediate =
      !wasActive ||
      props.runId !== displayedRunId ||
      !renderedLog.value ||
      props.externalLogMode === 'browse'
    wasActive = true
    if (immediate) {
      if (renderTimer !== undefined) window.clearTimeout(renderTimer)
      renderTimer = undefined
      flushLog()
    } else if (renderTimer === undefined) {
      renderTimer = window.setTimeout(() => {
        renderTimer = undefined
        flushLog()
      }, 200)
    }
  },
  { immediate: true }
)

const { isDark } = useTheme()
const { downloadClasses, downloadVariables } = useDownloadLogStyle(isDark)

const { registerLogLanguage, editorTheme, editorConfig } = useLogHighlight()

const logContentRef = ref<HTMLElement | null>(null)
const logMode = ref<LogMode>(props.jumpTo ? 'browse' : 'follow')

// 监听外部控制的日志模式变化
watch(
  () => props.externalLogMode,
  newMode => {
    if (newMode && logMode.value !== newMode) {
      logMode.value = newMode
      if (newMode === 'follow') {
        setTimeout(scrollToBottom, 10)
      }
    }
  }
)

// Monaco Editor 实例
let editorInstance: import('monaco-editor').editor.IStandaloneCodeEditor | null = null
let layoutListener: import('monaco-editor').IDisposable | null = null

// Monaco Editor 配置
const editorOptions = computed(() => ({
  readOnly: true,
  minimap: { enabled: false },
  scrollBeyondLastLine: false,
  fontSize: editorConfig.value.fontSize,
  fontFamily: 'SFMono-Regular, Consolas, Liberation Mono, Menlo, Courier, monospace',
  lineHeight: editorConfig.value.lineHeight * editorConfig.value.fontSize,
  // 显示真实行号：后端只推最近一段日志，但编号要接着完整日志往下排，
  // 否则每轮都从 1 重数，和存下来的日志对不上
  lineNumbers: (lineNumber: number) => String(lineNumber + displayFirstLine.value - 1),
  wordWrap: 'on' as const,
  automaticLayout: true,
  scrollbar: {
    vertical: 'visible' as const,
    horizontal: 'visible' as const,
    useShadows: false,
    verticalScrollbarSize: 10,
    horizontalScrollbarSize: 10,
  },
  renderWhitespace: 'none' as const,
  contextmenu: true,
  folding: false,
  renderLineHighlight: 'none' as const,
  occurrencesHighlight: 'off' as const,
  codeLens: false,
  smoothScrolling: true,
  cursorBlinking: 'smooth' as const,
  unicodeHighlight: {
    ambiguousCharacters: false,
    invisibleCharacters: false,
  },
}))

// 处理编辑器挂载
const handleEditorMount = (editor: import('monaco-editor').editor.IStandaloneCodeEditor) => {
  editorInstance = editor
  layoutListener?.dispose()
  layoutListener = editor.onDidLayoutChange(() => {
    // 标题状态换行会改变日志高度，保持最新模式仍需跟随到底部。
    if (logMode.value === 'follow') nextTick(scrollToBottom)
  })
  // 初始滚动到底部
  if (logMode.value === 'follow' && renderedLog.value) {
    nextTick(() => scrollToBottom())
  }
  jump()
}

const toggleLogMode = () => {
  if (logMode.value === 'follow') {
    // 从保持最新切换到自由浏览
    logMode.value = 'browse'
  } else {
    // 从自由浏览切换到保持最新
    logMode.value = 'follow'
    // 简单延迟滚动，避免nextTick的递归风险
    setTimeout(scrollToBottom, 10)
  }
}

// 滚动到底部
const scrollToBottom = () => {
  if (editorInstance) {
    const lineCount = editorInstance.getModel()?.getLineCount()
    if (lineCount) {
      editorInstance.revealLine(lineCount)
      editorInstance.setScrollTop(editorInstance.getScrollHeight())
    }
  } else if (logContentRef.value) {
    logContentRef.value.scrollTop = logContentRef.value.scrollHeight
  }
}

const jump = () => {
  if (!editorInstance || !props.jumpTo || logMode.value === 'follow') return
  // 太长的日志只留后面一截，行号跟着往前挪
  const line = Math.max(1, props.jumpTo.line - displayFirstLine.value + props.firstLine)
  editorInstance.setScrollTop(editorInstance.getTopForLineNumber(line), 1) // 1 = 不要滚动动画
}
watch(
  () => props.jumpTo,
  to => {
    if (to) logMode.value = 'browse'
  }
)
// 等编辑器先换上新的正文
watch([() => props.jumpTo, renderedLog], () => setTimeout(jump, 10))

// 只监听日志内容变化
watch(renderedLog, () => {
  if (logMode.value === 'follow') {
    // 使用简单的延迟，避免nextTick可能导致的递归
    setTimeout(scrollToBottom, 10)
  }
})

onUnmounted(() => {
  layoutListener?.dispose()
  if (renderTimer !== undefined) window.clearTimeout(renderTimer)
  editorInstance = null
})
</script>

<style src="@/components/downloadLog.css"></style>
<style scoped src="./schedulerPanel.css"></style>

<style scoped>
.log-panel {
  container-type: inline-size;
  container-name: scheduler-log;
}

.scheduler-panel-header {
  display: grid;
  grid-template-columns: auto minmax(0, 1fr) auto;
  gap: 8px;
}

.prefetch-status {
  min-width: 0;
  font-family: 'SFMono-Regular', Consolas, 'Liberation Mono', Menlo, Courier, monospace;
  text-align: right;
}

.log-controls {
  grid-column: 3;
}

.log-content {
  flex: 1;
  overflow: hidden;
  font-family: 'SFMono-Regular', Consolas, 'Liberation Mono', Menlo, Courier, monospace;
  font-size: 14px;
  line-height: 1.5;
  transition: all 0.2s ease;
}

.monaco-container {
  height: 100%;
  width: 100%;
}

.monaco-container :deep(.monaco-editor) {
  height: 100% !important;
}

/* 保持最新模式：滚动条样式调整，表示锁定状态 */
.log-locked {
  position: relative;
}

.log-locked::-webkit-scrollbar-thumb {
  background-color: var(--ant-color-primary) !important;
  border-radius: 6px;
}

.empty-state-mini {
  display: flex;
  align-items: center;
  justify-content: center;
  height: 100%;
}

@container scheduler-log (max-width: 640px) {
  .scheduler-panel-header {
    grid-template-columns: minmax(0, 1fr) auto;
  }

  .prefetch-status {
    grid-column: 1 / -1;
    grid-row: 2;
  }

  .log-controls {
    grid-column: 2;
    grid-row: 1;
  }
}

@media (max-width: 768px) {
  .log-content {
    padding: 12px;
  }
}

/* 空状态样式 */
.empty-state {
  display: flex;
  align-items: center;
  justify-content: center;
  height: 100%;
  min-height: 200px;
  text-align: center;
}
</style>
