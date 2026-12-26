import { EventEmitter } from 'node:events'
import { expect, it, vi } from 'vite-plus/test'
import { previewSurface } from './localPreviewSurface'

const { create, layout } = vi.hoisted(() => ({
  create: vi.fn(() => 99n),
  layout: vi.fn(),
}))
vi.mock('./previewChild', () => ({ loadPreviewChild: () => ({ create, layout }) }))

it('uses client coordinates, hides stale video and respects overlapping dialogs', () => {
  let minimized = false
  let destroyed = false
  let bounds = { x: -400, y: 60, width: 700, height: 480 }
  const owner = Object.assign(new EventEmitter(), {
    getContentBounds: () => bounds,
    getNativeWindowHandle: () => {
      const buffer = Buffer.alloc(8)
      buffer.writeBigUInt64LE(42n)
      return buffer
    },
    isVisible: () => true,
    isMinimized: () => minimized,
    isDestroyed: () => destroyed,
  })
  const view = previewSurface(owner as unknown as Electron.BrowserWindow)
  expect(create).toHaveBeenCalledWith(42n)
  expect(view.handle).toBe(99n)
  const viewport = { x: 12, y: 52, width: 676, height: 416, clientWidth: 700, clientHeight: 480 }
  expect(view.setViewport({ ...viewport, x: -1 })).toBe(false)
  expect(view.setViewport({ ...viewport, width: 701 })).toBe(false)
  expect(view.setViewport(viewport)).toBe(true)
  expect(layout).toHaveBeenLastCalledWith(42n, 99n)
  view.show()
  expect(layout).toHaveBeenLastCalledWith(42n, 99n, 12, 52, 676, 416, 700, 480)
  bounds = { ...bounds, x: 1900 }
  owner.emit('move')
  expect(layout).toHaveBeenLastCalledWith(42n, 99n, 12, 52, 676, 416, 700, 480)
  const finishPrompt = view.park()
  const finishPicker = view.park()
  finishPicker()
  finishPicker()
  expect(layout).toHaveBeenLastCalledWith(42n, 99n)
  bounds = { x: 1900, y: 0, width: 1080, height: 940 }
  owner.emit('resize')
  finishPrompt()
  expect(layout).toHaveBeenLastCalledWith(42n, 99n)
  view.setViewport({ x: 12, y: 74, width: 1056, height: 854, clientWidth: 1080, clientHeight: 940 })
  expect(layout).toHaveBeenLastCalledWith(42n, 99n, 12, 74, 1056, 854, 1080, 940)
  minimized = true
  owner.emit('minimize')
  expect(layout).toHaveBeenLastCalledWith(42n, 99n)
  minimized = false
  owner.emit('restore')
  expect(layout).toHaveBeenLastCalledWith(42n, 99n, 12, 74, 1056, 854, 1080, 940)
  const finish = view.park()
  destroyed = true
  layout.mockClear()
  finish()
  expect(layout).not.toHaveBeenCalled()
})
