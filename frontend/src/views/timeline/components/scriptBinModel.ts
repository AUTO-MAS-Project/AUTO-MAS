import type { TimelineFile } from '../context'
import { isScheduled } from '../model/edit'
import type { TimelinePlan, TimelineScript, TimelineUser } from '../model/types'

export type BinFilter = 'all' | 'emulator' | 'desktop' | 'file' | 'unplanned'
export const BIN_FILTERS: readonly BinFilter[] = ['all', 'emulator', 'desktop', 'file', 'unplanned']

/** 左上的一条：托管，或者单独的脚本文件。 */
export interface BinRow {
  key: string
  script: TimelineScript | null
  file: string | null
  name: string
  users: TimelineUser[]
  /** 默认放哪一行；没选模拟器为 null */
  lane: string | null
  estimate: number | null
  planned: boolean
}

/** 能直接跑的文件，和后端的执行器一致。 */
export const SCRIPT_FILE_TYPES = ['bat', 'cmd', 'ps1', 'py', 'exe', 'js', 'sh']

export const fileType = (path: string): string =>
  /\.([^.\\/]+)$/.exec(path)?.[1].toLowerCase() ?? ''
export const canRunFile = (path: string): boolean => SCRIPT_FILE_TYPES.includes(fileType(path))

export function binRows(
  scripts: readonly TimelineScript[],
  files: readonly TimelineFile[],
  plan: TimelinePlan
): BinRow[] {
  const planned = new Set(
    plan.queues
      .filter(isScheduled)
      .flatMap(queue => queue.items.map(item => item.file ?? item.scriptId))
  )
  return [
    ...scripts.map(script => ({
      key: script.id,
      script,
      file: null,
      name: script.name,
      users: script.users,
      lane: script.lane,
      estimate: script.estimate,
      planned: planned.has(script.id),
    })),
    ...files.map(file => ({
      key: file.path,
      script: null,
      file: file.path,
      name: file.name,
      users: [],
      lane: file.lane,
      estimate: file.estimate,
      planned: planned.has(file.path),
    })),
  ]
}

const TESTS: Record<BinFilter, (row: BinRow) => boolean> = {
  all: () => true,
  // 还没选是哪台的，也是要模拟器的
  emulator: row => !row.file && (row.lane?.startsWith('emu:') ?? true),
  desktop: row => !row.file && row.lane !== null && !/^(emu|bg):/.test(row.lane),
  file: row => row.file !== null,
  unplanned: row => !row.planned,
}

export const matchFilter = (row: BinRow, filter: BinFilter): boolean => TESTS[filter](row)

/** 按名字、类型、账号、文件名搜。 */
export function matchKeyword(row: BinRow, keyword: string, typeLabel: string): boolean {
  const words = [row.name, typeLabel, row.file ?? '', ...row.users.map(user => user.name)]
  return words.join('\n').toLowerCase().includes(keyword.trim().toLowerCase())
}
