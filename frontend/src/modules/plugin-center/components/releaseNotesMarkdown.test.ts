// @vitest-environment vue-client
import { beforeEach, describe, expect, it, vi } from 'vite-plus/test'
import { defineComponent, h } from 'vue'
import MarkdownIt from 'markdown-it'
import type { PluginReleaseNote } from '@/api/models/PluginReleaseNote'
import { fire, testView } from '../../../../tests/vueRenderer'
import {
  clearReleaseNoteMarkdownCache,
  prepareReleaseNotes,
  renderReleaseNoteMarkdown,
} from './releaseNotesMarkdown'
import PluginReleaseNotes from './PluginReleaseNotes.vue'

vi.mock('vue-i18n', () => ({
  useI18n: () => ({
    t: (key: string) =>
      key === 'core.plugins.updates.noReleaseNotes' ? '此版本未提供更新说明。' : key,
  }),
}))

describe('releaseNotesMarkdown & PluginReleaseNotes', () => {
  beforeEach(() => {
    clearReleaseNoteMarkdownCache()
  })

  it('优先渲染正文，缺失正文时回退摘要，均为空时返回空串并按内容缓存', () => {
    const renderSpy = vi.spyOn(MarkdownIt.prototype, 'render')
    const sampleBody = '### 新特性\n- 支持自动重试\n<script>alert(1)</script>'

    const fromBody = renderReleaseNoteMarkdown({
      body: sampleBody,
      summary: '摘要',
    })
    expect(fromBody).toContain('<h3>新特性</h3>')
    expect(fromBody).toContain('支持自动重试')
    expect(fromBody).not.toContain('<script>')
    expect(renderSpy).toHaveBeenCalledTimes(1)

    // 相同内容命中缓存，不重复调用 Markdown 渲染
    expect(renderReleaseNoteMarkdown({ body: sampleBody })).toBe(fromBody)
    expect(renderSpy).toHaveBeenCalledTimes(1)

    const fromSummary = renderReleaseNoteMarkdown({ body: '   ', summary: '仅提供摘要' })
    expect(fromSummary).toContain('仅提供摘要')
    expect(renderSpy).toHaveBeenCalledTimes(2)

    const empty = renderReleaseNoteMarkdown({ body: null, summary: '' })
    expect(empty).toBe('')
    expect(renderSpy).toHaveBeenCalledTimes(2)

    const prepared = prepareReleaseNotes([
      { version: '1.2.0', body: sampleBody },
      { version: '1.1.0', body: undefined, summary: '' },
    ])
    expect(prepared[0].html).toBe(fromBody)
    expect(prepared[1].html).toBe('')
    expect(renderSpy).toHaveBeenCalledTimes(2)

    renderSpy.mockRestore()
  })

  it('PluginReleaseNotes 在正文与摘要皆为空时展示统一的 noReleaseNotes 空态', async () => {
    const Host = defineComponent({
      setup() {
        return () =>
          h(PluginReleaseNotes, {
            notes: [{ version: '1.5.2', body: '' } as PluginReleaseNote],
          })
      },
    })

    const view = testView(Host)
    view.app.component(
      'AButton',
      defineComponent({
        emits: ['click'],
        setup(_, { slots, emit }) {
          return () => h('button', { onClick: () => emit('click') }, slots.default?.())
        },
      })
    )
    view.mount()

    const toggleButton = view.find('button')
    expect(toggleButton).toBeTruthy()
    await fire(toggleButton!, 'onClick')

    const emptyParagraph = view
      .all()
      .find(
        el =>
          el.tag === 'p' &&
          typeof el.props.class === 'string' &&
          el.props.class.includes('release-notes-empty')
      )
    expect(emptyParagraph).toBeTruthy()
    expect(view.text(emptyParagraph)).toBe('此版本未提供更新说明。')
  })
})
