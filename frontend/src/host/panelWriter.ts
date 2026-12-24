import { ref, type Ref } from 'vue'
import { useSaveQueue } from '@/shared/composables/useSaveQueue'
import type { PluginPanelContext, PluginUiSaveResult } from './usePluginUiRuntime'

type SaveConfig = PluginPanelContext['saveConfig']
export type EnqueuePanelWrite = (
  run: () => Promise<PluginUiSaveResult>
) => Promise<PluginUiSaveResult>

interface PanelWriter {
  write: SaveConfig
  savePage?: SaveConfig
  enqueue: EnqueuePanelWrite
  expectedReadbackRevision?: number
  unconfirmedReadbacks: Ref<number>
}

const panelWriters = new WeakMap<SaveConfig, PanelWriter>()

export function registerPanelWriter(
  panel: PluginPanelContext,
  writeConfig: SaveConfig,
  enqueue: EnqueuePanelWrite = useSaveQueue().enqueue,
  savePage?: SaveConfig
): PanelWriter {
  const writer: PanelWriter = {
    enqueue,
    savePage,
    unconfirmedReadbacks: ref(0),
    async write(changes, phase = 'commit') {
      // 先让同一面板的同步监听暂缓作废，等当前队列项确认回读归属。
      const expectedRevision = phase === 'commit' ? panel.configRevision.value + 1 : undefined
      writer.expectedReadbackRevision = expectedRevision
      let result: PluginUiSaveResult | undefined
      try {
        result = await writeConfig(changes, phase)
        return result
      } finally {
        writer.expectedReadbackRevision = undefined
        // 其他版本变化已经由控件即时处理。暂缓的版本未经确认时，再一并通知控件。
        if (
          expectedRevision !== undefined &&
          panel.configRevision.value === expectedRevision &&
          !(result?.ok && result.readbackRevision === expectedRevision)
        ) {
          writer.unconfirmedReadbacks.value++
        }
      }
    },
  }
  panelWriters.set(panel.saveConfig, writer)
  if (savePage) panelWriters.set(savePage, writer)
  return writer
}

// 自定义控件的校验、写入和回读必须在同一队列项中完成，避免在队列中再次入队。
export function getPanelWriter(panel: PluginPanelContext): PanelWriter | undefined {
  return panelWriters.get(panel.saveConfig)
}
