import { dialog, type BrowserWindow } from 'electron'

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

export class PreviewReleased extends Error {}

/** Time only host I/O, never time spent reading a confirmation. Neither branch
 * resends the operation (especially sign-out). Abort the native dialog when
 * an acknowledgement or an independently verified owner exit wins the race. */
export function waitForPreviewHost<T>(
  window: BrowserWindow,
  request: Promise<T>,
  ask: (signal: AbortSignal) => Promise<boolean>,
  release: () => void
): Promise<T> {
  return new Promise<T>((resolve, reject) => {
    let done = false
    let timer: ReturnType<typeof setTimeout>
    let prompt: AbortController | undefined
    let disconnected: Error | undefined
    function finish(callback: () => void) {
      if (done) return
      done = true
      clearTimeout(timer)
      window.removeListener('closed', closed)
      prompt?.abort()
      callback()
    }
    function closed() {
      finish(() => reject(new PreviewReleased()))
    }
    function arm() {
      timer = setTimeout(async () => {
        if (done) return
        prompt = new AbortController()
        try {
          const force = await ask(prompt.signal)
          if (done) return
          if (force) {
            finish(() => {
              release()
              reject(new PreviewReleased())
            })
          } else if (disconnected) {
            finish(() => reject(disconnected))
          } else arm()
        } catch (error) {
          finish(() => reject(error))
        }
      }, 5000)
    }
    window.once('closed', closed)
    arm()
    request.then(
      value => finish(() => resolve(value)),
      error => {
        // A refused/reset connection is not evidence of a dead owner. Keep
        // the window and offer the same escape as for a silent host.
        if (
          error instanceof TypeError ||
          ['TimeoutError', 'AbortError'].includes(error?.name) ||
          [
            'host_unavailable',
            'local_preview_view_unconfirmed',
            'local_preview_disconnected',
            'session_unverified',
          ].includes(error?.message)
        ) {
          disconnected = error
        } else finish(() => reject(error))
      }
    )
    if (window.isDestroyed()) closed()
  })
}

export interface PreviewRecoveryLabels {
  unavailable: string
  forceDetail: string
  wait: string
  force: string
}

export function previewHostRequest<T>(
  owner: BrowserWindow,
  work: Promise<T>,
  labels: PreviewRecoveryLabels,
  release: () => void,
  dialogOwner = owner
): Promise<T> {
  return waitForPreviewHost(
    owner,
    work,
    async signal => {
      const { response } = await dialog.showMessageBox(dialogOwner, {
        type: 'warning',
        title: labels.unavailable,
        message: labels.unavailable,
        detail: labels.forceDetail,
        buttons: [labels.wait, labels.force],
        defaultId: 0,
        cancelId: 0,
        noLink: true,
        signal,
      })
      return response === 1
    },
    release
  )
}

/** An embedded RDP HWND can carry a running task as well as its picture. Hide
 * immediately, but don't destroy its parent before the exact attachment is
 * detached. One request at a time, cancelled by independent proof of exit. */
export function retirePreviewWindow(
  owner: BrowserWindow,
  detach: () => Promise<void>,
  release: () => void
) {
  owner.hide()
  let stopped = false
  let running = false
  let timer: ReturnType<typeof setTimeout> | undefined
  let attempts = 0
  owner.once('closed', () => {
    stopped = true
    clearTimeout(timer)
  })
  async function attempt() {
    if (stopped || running || owner.isDestroyed()) return
    running = true
    try {
      await detach()
      if (!stopped && !owner.isDestroyed()) {
        stopped = true
        release()
      }
    } catch {
      if (!stopped && !owner.isDestroyed() && ++attempts < 4) {
        timer = setTimeout(() => void attempt(), 1000 * 2 ** (attempts - 1))
        timer.unref()
      }
    } finally {
      running = false
    }
  }
  void attempt()
  // A new, explicit reopen request can retry after the bounded automatic
  // attempts. Never accumulate background requests or windows.
  return () => {
    clearTimeout(timer)
    attempts = 0
    void attempt()
  }
}
