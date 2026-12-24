import { reactive } from 'vue'
import type { DragSource, DropResult } from '../model/edit'
import type { Lane, Minute, TimelinePlan, TimelineRun, TimelineScript } from '../model/types'
import type { Dragged } from './dragPlan'

export interface Note {
  text: string
  icon?: 'lock' | 'power'
}

/** 拖动时画面要的那些，行头、行、影子共用。 */
export const createState = () => ({
  active: false,
  /** 拖的是块，不是右边缘 */
  moving: false,
  over: false,
  refused: false,
  x: 0,
  y: 0,
  label: '',
  notes: [] as Note[],
  /** 落在哪一行；'new' = 最下面还没有的那一行 */
  lane: null as string | null,
  guide: null as Minute | null,
  held: new Set<string>(),
  allowed: new Set<string>(),
  /** 挑地方的才把能放的行抬起来，哪行都能放的不用提示 */
  picky: false,
  only: null as string | null,
  picture: null as { scriptId: string | null; power: string | null } | null,
})

export type DragState = ReturnType<typeof createState>

export const createDragState = () => reactive(createState())

/** 从拖起来到松手，这一次拖动要记住的。 */
export interface Session {
  dragged: Dragged
  script: TimelineScript | null
  /** 拖的是文件：从资源管理器来的松手前还不知道是哪个 */
  isFile: boolean
  /** 每一项各能放哪几行：整条一起拖时，要都放得下才行 */
  places: (readonly string[] | null)[]
  source: DragSource
  /** 时间轴上的一块拖起来之前画在哪；带着整条走的，从整条的开头算 */
  origin?: { lane: string; at: Minute }
  home: string | null
  /** 本来在哪一行 */
  from: string | null
  plan: TimelinePlan
  runs: { moved: TimelineRun[]; full: TimelineRun[] }
  allowed: string[]
  ids: string[]
  unfolded: boolean
  drop: {
    result: Exclude<DropResult, { kind: 'still' | 'refused' }>
    lane: string
    newLane: Lane | null
    copy: boolean
  } | null
}
