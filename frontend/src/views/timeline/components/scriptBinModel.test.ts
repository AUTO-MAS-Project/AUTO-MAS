import { expect, it } from 'vite-plus/test'
import type { TimelineFile } from '../context'
import { file, item, queue, slot } from '../model/editFixtures'
import type { TimelinePlan, TimelineScript } from '../model/types'
import { BIN_FILTERS, binRows, canRunFile, matchFilter, matchKeyword } from './scriptBinModel'

const script = (id: string, lane: string | null): TimelineScript => ({
  id,
  name: `托管 ${id}`,
  type: 'MAA',
  users: [{ id: `${id}-u`, name: `账号${id}`, enabled: true }],
  lane,
  lanes: lane ? [lane] : [],
  takesTurns: false,
  estimate: null,
})
const files: TimelineFile[] = [
  { path: 'D:\\tools\\sign.py', name: 'sign', lane: 'bg:1', estimate: null },
  { path: 'D:\\tools\\new.bat', name: 'new', lane: 'bg:1', estimate: null },
]
const own = (id: string, path: string) => ({ ...file(id, 'before'), file: path })
const plan: TimelinePlan = {
  lanes: [],
  queues: [
    queue('q', [item('emu', 'emu:1'), own('q', files[0].path)], { slots: [slot(600)] }),
    queue('loose', [own('loose', files[1].path)]),
  ],
}
const rows = binRows(
  [script('emu', 'emu:1'), script('unset', null), script('main', 'main'), script('user', 'user:a')],
  files,
  plan
)

it('按在哪跑、是不是脚本文件、排没排来筛', () => {
  const shown = Object.fromEntries(
    BIN_FILTERS.map(filter => [
      filter,
      rows.filter(row => matchFilter(row, filter)).map(row => row.script?.id ?? row.name),
    ])
  )
  expect(shown).toEqual({
    all: ['emu', 'unset', 'main', 'user', 'sign', 'new'],
    emulator: ['emu', 'unset'],
    desktop: ['main', 'user'],
    file: ['sign', 'new'],
    unplanned: ['unset', 'main', 'user', 'new'],
  })
})

it('能按账号、类型、文件名搜', () => {
  const find = (keyword: string) =>
    rows.filter(row => matchKeyword(row, keyword, row.script ? 'MAA' : '自定义')).length
  expect(find('账号MAIN')).toBe(1)
  expect(find(' maa ')).toBe(4)
  expect(find('sign.py')).toBe(1)
  expect(find('没有这个')).toBe(0)
})

it('只收能直接跑的文件', () => {
  expect(canRunFile('C:/a/清理截图.PS1')).toBe(true)
  expect(canRunFile('C:/a.bat/说明')).toBe(false)
})
