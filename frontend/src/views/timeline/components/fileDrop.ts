import { message } from 'ant-design-vue'
import type { TimelineContext } from '../context'
import { pointOf } from './pressDrag'
import type { Point } from './pressDrag'
import { checkScriptFile } from './useScriptFile'
import type { RunText } from './useRunText'

/** 从资源管理器拖脚本文件进来，和拖托管走同一套落点。 */
export interface FileDropTarget {
  /** 正拖着文件；松手前不知道是哪个 */
  active(): boolean
  /** 拖的是别的，或者已经在拖 */
  busy(): boolean
  begin(): void
  move(point: Point): void
  /** 现在松手放得下 */
  canDrop(): boolean
  drop(path: string): void
  cancel(): void
}

export function createFileDrop(ctx: TimelineContext, { t }: RunText, target: FileDropTarget) {
  const fromOutside = (event: DragEvent) => !!event.dataTransfer?.types.includes('Files')

  function onFileOver(event: DragEvent) {
    if (!fromOutside(event)) return
    // 不拦的话，松手会把整个窗口换成那个文件
    event.preventDefault()
    if (target.busy()) return
    if (!target.active()) target.begin()
    target.move(pointOf(event))
    if (event.dataTransfer) event.dataTransfer.dropEffect = target.canDrop() ? 'copy' : 'none'
  }

  function onFileLeave(event: DragEvent) {
    // 从一个元素挪到另一个也会来，只有出了窗口的才没有 relatedTarget
    if (target.active() && fromOutside(event) && !event.relatedTarget) target.cancel()
  }

  function onFileDrop(event: DragEvent) {
    if (!fromOutside(event)) return
    event.preventDefault()
    const files = [...(event.dataTransfer?.files ?? [])]
    const paths = files.flatMap(file => runnablePath(file) ?? [])
    const [first, ...rest] = paths
    if (!target.canDrop() || first === undefined) return target.cancel()
    target.drop(first)
    // 落点只给第一个，其余的只加进左上
    for (const path of rest) ctx.addFile(path)
  }

  function runnablePath(file: File): string | null {
    if (!checkScriptFile(file.name, t)) return null
    const path = window.electronAPI.getPathForFile?.(file)
    if (path) return path
    void message.warning(t('core.timeline.toast.noFilePath'))
    return null
  }

  function listenFiles(on: boolean) {
    const change = on ? window.addEventListener : window.removeEventListener
    change.call(window, 'dragenter', onFileOver as EventListener)
    change.call(window, 'dragover', onFileOver as EventListener)
    change.call(window, 'dragleave', onFileLeave as EventListener)
    change.call(window, 'drop', onFileDrop as EventListener)
  }

  return { listen: listenFiles }
}
