/** 上半最矮多少：再矮账号和日志就没法看了。 */
export const TOP_MIN = 180
/** 时间轴最矮多少：工具栏、刻度、底下那条，加三行多一点。 */
export const BOARD_MIN = 284
/** 收起来剩的那一条 */
export const FOLDED_HEIGHT = 54
/** 一行最矮多少，两行字刚好不挤 */
export const ROW_MIN = 56

/** 时间轴里除了行以外的高度：工具栏、刻度、底下那条、边框 */
const BOARD_EXTRA = 102
/** 最下面「添加时间轴」那一行 */
export const ADD_ROW = 34

export const topMax = (room: number) => Math.max(TOP_MIN, room - BOARD_MIN)

export const clampTop = (room: number, height: number) =>
  Math.min(topMax(room), Math.max(TOP_MIN, height))

/**
 * 上半给多高。没拖过分隔线时先保证每一行和「添加时间轴」都露得出来，剩下的给上半。
 *
 * @param room 上半和时间轴一共能用多高
 */
export function topHeight(room: number, rows: number, wanted: number | null): number {
  if (wanted !== null) return clampTop(room, wanted)
  const half = Math.round((room + 26) * 0.46)
  return clampTop(
    room,
    Math.max(230, Math.min(half, room - BOARD_EXTRA - ADD_ROW - rows * ROW_MIN))
  )
}
