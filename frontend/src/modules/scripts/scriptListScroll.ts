import { nextTick } from 'vue'

const scriptsPath = '/scripts'
let savedScrollTop: number | undefined

const contentArea = () => document.querySelector<HTMLElement>('.content-area')
const isScriptEditor = (path: string) => path.startsWith(`${scriptsPath}/`)

export function resetContentScroll(path: string, previousPath: string): void {
  if (previousPath === scriptsPath) {
    savedScrollTop = isScriptEditor(path) ? contentArea()?.scrollTop : undefined
  } else if (!isScriptEditor(previousPath) || (path !== scriptsPath && !isScriptEditor(path))) {
    savedScrollTop = undefined
  }
  void nextTick(() => contentArea()?.scrollTo({ top: 0 }))
}

export function restoreScriptListScroll(): void {
  const area = contentArea()
  if (area && savedScrollTop !== undefined) {
    area.scrollTo({ top: savedScrollTop })
    savedScrollTop = undefined
  }
}
