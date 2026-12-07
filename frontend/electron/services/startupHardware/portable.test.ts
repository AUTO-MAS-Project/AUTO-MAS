import { describe, expect, it } from 'vite-plus/test'
import { portableGraphics } from './portable'

describe('只有核显或无法查询显卡的设备', () => {
  it('区分软件渲染、空列表和枚举失败', () => {
    expect(portableGraphics({ gpuDevice: [{ vendorId: 0x1414 }] })).toEqual({
      gpu_count: 0,
      graphics_layout: 'software-only',
    })
    expect(portableGraphics({ gpuDevice: [] })).toEqual({
      gpu_count: 0,
      graphics_layout: 'no-adapter',
    })
    expect(portableGraphics(undefined)).toEqual({})
  })
})
