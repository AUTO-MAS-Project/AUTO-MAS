import { contextBridge, ipcRenderer } from 'electron'
import type {
  LocalRdpPreviewBridge,
  LocalRdpPreviewViewport,
  PreviewPromptEvent,
} from './services/localRdpPreviewProtocol'
// No generic MAS bridge, channel identifier, endpoint or credential is exposed.
contextBridge.exposeInMainWorld('rdpToolbar', {
  onPrompt: callback => {
    const listener = (_event: Electron.IpcRendererEvent, prompt: PreviewPromptEvent) =>
      callback(prompt)
    ipcRenderer.on('local-rdp:prompt', listener)
    return () => ipcRenderer.removeListener('local-rdp:prompt', listener)
  },
  answer: (id, choice) => ipcRenderer.invoke('local-rdp:toolbar', 'answer', { id, choice }),
  state: () => ipcRenderer.invoke('local-rdp:toolbar', 'state'),
  bounds: (viewport: LocalRdpPreviewViewport) =>
    ipcRenderer.invoke('local-rdp:toolbar', 'bounds', viewport),
  control: (mode: 'manual' | 'mas') => ipcRenderer.invoke('local-rdp:toolbar', 'control', mode),
  tasks: () => ipcRenderer.invoke('local-rdp:toolbar', 'tasks'),
  cancel: () => ipcRenderer.invoke('local-rdp:toolbar', 'cancel'),
  run: (target: string) => ipcRenderer.invoke('local-rdp:toolbar', 'run', target),
  detach: () => ipcRenderer.invoke('local-rdp:toolbar', 'detach'),
} satisfies LocalRdpPreviewBridge)
