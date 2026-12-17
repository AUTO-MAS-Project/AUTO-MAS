import { app, dialog, type BrowserWindow } from 'electron'
import { normalizeLocale } from '../utils/appLocale'

const MIN_PAGE_ZOOM = 0.75
const DEFAULT_PAGE_ZOOM = 1

const messages = {
  'de-DE': {
    message: 'Die Ansicht ist auf weniger als 75 % verkleinert. Auf 100 % zurücksetzen?',
    buttons: ['Auf 100 % zurücksetzen', 'Aktuelle Größe beibehalten'],
  },
  'sv-SE': {
    message: 'Zoomnivån är lägre än 75 %. Vill du återställa den till 100 %?',
    buttons: ['Återställ till 100 %', 'Behåll aktuell zoomnivå'],
  },
  'zh-CN': {
    message: '当前界面缩放低于 75%，要恢复到 100% 吗？',
    buttons: ['恢复到 100%', '保持当前缩放'],
  },
  'zh-TW': {
    message: '目前的介面縮放比例低於 75%，要還原為 100% 嗎？',
    buttons: ['還原為 100%', '保留目前的縮放比例'],
  },
  'en-US': {
    message: 'The interface zoom is below 75%. Restore it to 100%?',
    buttons: ['Restore to 100%', 'Keep current zoom'],
  },
  'ja-JP': {
    message: '画面の拡大率が 75% 未満です。100% に戻しますか？',
    buttons: ['100% に戻す', '現在の拡大率を維持'],
  },
}

export async function promptLowPageZoom(win: BrowserWindow, language: unknown): Promise<void> {
  const contents = win.webContents
  if (contents.getZoomFactor() >= MIN_PAGE_ZOOM) return

  const locale = normalizeLocale(
    typeof language === 'string' && language ? language : app.getLocale()
  )
  const copy = messages[locale]
  const { response } = await dialog.showMessageBox(win, {
    ...copy,
    type: 'question',
    title: 'AUTO-MAS',
    defaultId: 1,
    cancelId: 1,
  })
  if (response === 0 && !contents.isDestroyed()) contents.setZoomFactor(DEFAULT_PAGE_ZOOM)
}
