import MarkdownIt from 'markdown-it'

export interface ReleaseNoteContent {
  body?: unknown
  summary?: unknown
}

export interface RenderedReleaseNote<T extends ReleaseNoteContent> {
  note: T
  html: string
}

const MAX_CACHE_ENTRIES = 200

// 插件正文来自外部仓库，只展示排版和文本，不加载外部图片或提供页内导航。
const markdown = new MarkdownIt({ html: false }).disable(['image', 'link', 'autolink', 'reference'])
const renderedCache = new Map<string, string>()

export function resolveReleaseNoteSource(note: ReleaseNoteContent): string {
  if (typeof note.body === 'string' && note.body.trim()) {
    return note.body
  }
  if (typeof note.summary === 'string' && note.summary.trim()) {
    return note.summary
  }
  return ''
}

export function renderReleaseNoteMarkdown(note: ReleaseNoteContent): string {
  const source = resolveReleaseNoteSource(note)
  if (!source) return ''

  const cached = renderedCache.get(source)
  if (cached !== undefined) return cached

  const html = markdown.render(source)
  if (renderedCache.size >= MAX_CACHE_ENTRIES) {
    const oldestKey = renderedCache.keys().next().value
    if (oldestKey !== undefined) {
      renderedCache.delete(oldestKey)
    }
  }
  renderedCache.set(source, html)
  return html
}

export function prepareReleaseNotes<T extends ReleaseNoteContent>(
  notes: readonly T[]
): RenderedReleaseNote<T>[] {
  return notes.map(note => ({
    note,
    html: renderReleaseNoteMarkdown(note),
  }))
}

export function clearReleaseNoteMarkdownCache(): void {
  renderedCache.clear()
}
