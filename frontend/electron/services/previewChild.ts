// Loaded only on demand in the Windows x64 main process. No HWND crosses the renderer bridge.
interface PreviewChild {
  create(parent: bigint): bigint
  layout(parent: bigint, child: bigint): bigint
  layout(
    parent: bigint,
    child: bigint,
    x: number,
    y: number,
    width: number,
    height: number,
    clientWidth: number,
    clientHeight: number
  ): bigint
}

export function loadPreviewChild(): PreviewChild {
  return require('../preview-child.node') as PreviewChild
}
