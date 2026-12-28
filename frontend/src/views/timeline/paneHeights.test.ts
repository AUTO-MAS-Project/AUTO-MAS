import { describe, expect, it } from 'vite-plus/test'
import { BOARD_MIN, topHeight, TOP_MIN } from './paneHeights'

describe('时间轴页面上下怎么分', () => {
  it('窗口够高时每一行都露得出来，矮了也给时间轴留三行', () => {
    // 1920×1080：六行最低 56，加上工具栏、刻度和「添加时间轴」
    expect(904 - topHeight(904, 6, null)).toBeGreaterThanOrEqual(6 * 56 + 136)
    // 1366×768
    expect(592 - topHeight(592, 6, null)).toBeGreaterThanOrEqual(BOARD_MIN)
  })

  it('自己拖过的高度照用，但上下都不会被压没', () => {
    expect(topHeight(900, 6, 400)).toBe(400)
    expect(topHeight(900, 6, 20)).toBe(TOP_MIN)
    expect(topHeight(900, 6, 880)).toBe(900 - BOARD_MIN)
  })
})
