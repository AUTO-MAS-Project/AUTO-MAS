import { appendFile, lstat, mkdir, rename } from 'node:fs/promises'
import { dirname, join } from 'node:path'

const QUEUE_LIMIT = 128
const MAX_ROW_BYTES = 2048
const MAX_FILE_BYTES = 2 * 1024 * 1024

type LifecycleFacts = Record<string, string | number | boolean | null | undefined>

/**
 * Receipt validation and shutdown must not wait for diagnostic I/O.
 * Use a separate bounded log so no asynchronous writer races with electron-log's rotation.
 */
export class RuntimeLifecycleLog {
  private readonly filename: string
  private readonly pending: string[] = []
  private writing = false

  constructor(appRoot: string) {
    this.filename = join(appRoot, 'debug', 'frontend-lifecycle.log')
  }

  record(event: string, facts: LifecycleFacts): void {
    try {
      const row = JSON.stringify({ event, observedAtMs: Date.now(), ...facts }) + '\n'
      if (Buffer.byteLength(row) > MAX_ROW_BYTES) return
      if (this.pending.length >= QUEUE_LIMIT) this.pending.shift()
      this.pending.push(row)
      if (!this.writing) {
        this.writing = true
        void this.flush()
      }
    } catch {
      // Best effort only. This queue never stores control receipts or raw Runtime events.
    }
  }

  private async flush(): Promise<void> {
    try {
      await mkdir(dirname(this.filename), { recursive: true })
      const info = await lstat(this.filename).catch((error: unknown) => {
        if ((error as NodeJS.ErrnoException)?.code !== 'ENOENT') throw error
        return undefined
      })
      if (info && !info.isFile()) {
        this.pending.length = 0
        return
      }
      let size = info?.size ?? 0
      while (this.pending.length > 0) {
        const batch = this.pending.splice(0).join('')
        const bytes = Buffer.byteLength(batch)
        if (size > 0 && size + bytes > MAX_FILE_BYTES) {
          await rename(this.filename, this.filename + '.1')
          size = 0
        }
        await appendFile(this.filename, batch, 'utf8')
        size += bytes
      }
    } catch {
      this.pending.length = 0
    } finally {
      this.writing = false
    }
  }
}
