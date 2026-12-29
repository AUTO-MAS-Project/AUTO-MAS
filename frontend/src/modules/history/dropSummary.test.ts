import { describe, expect, it } from 'vite-plus/test'
import { dropSummaryEntries, dropSummaryScripts } from './dropSummary'
import type { HistoryDropSummary } from '@/api'

const summary: HistoryDropSummary[] = [
  { item: '龙门币', count: 2700, by_stage: { '1-7': 700, 'CE-6': 800 }, by_script: { 'MAA-1': 1500, bgi: 1200 } },
  { item: '固源岩', count: 3, by_stage: { '1-7': 3 }, by_script: { 'MAA-1': 3 } },
  { item: '基础作战记录', count: 2, by_script: { bgi: 2 } },
]

describe('掉落汇总', () => {
  it('按数量降序展示物品，保留关卡分项', () => {
    expect(dropSummaryEntries(summary).map(e => [e.item, e.count])).toEqual([
      ['龙门币', 2700],
      ['固源岩', 3],
      ['基础作战记录', 2],
    ])
    expect(dropSummaryEntries(summary)[0].byStage).toEqual({ '1-7': 700, 'CE-6': 800 })
  })

  it('按托管筛选后只保留该托管的数量并重新排序', () => {
    expect(dropSummaryEntries(summary, 'bgi').map(e => [e.item, e.count])).toEqual([
      ['龙门币', 1200],
      ['基础作战记录', 2],
    ])
    expect(dropSummaryEntries(summary, 'MAA-1').map(e => [e.item, e.count])).toEqual([
      ['龙门币', 1500],
      ['固源岩', 3],
    ])
  })

  it('列出出现过的托管', () => {
    expect(dropSummaryScripts(summary)).toEqual(['bgi', 'MAA-1'])
  })
})
