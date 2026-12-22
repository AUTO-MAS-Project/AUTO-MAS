import type { BrowserWindow } from 'electron'

/** A native close event is never permission to destroy an owned preview. Keep
 * intercepting repeated events until this window's prompt/host request settles. */
export function guardSessionPreviewClose(
  window: BrowserWindow,
  released: () => boolean,
  requestClose: () => Promise<unknown>
): void {
  let pending = false
  window.on('close', event => {
    if (released()) return
    event.preventDefault()
    if (pending) return
    pending = true
    void requestClose().finally(() => {
      pending = false
    })
  })
}
