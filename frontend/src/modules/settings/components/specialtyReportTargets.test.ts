import { expect, it } from 'vite-plus/test'
import { specialtyReportTargets } from './specialtyReportTargets'

it('同项目同名托管按完整托管列表的位置区分，保留各自的导出 ID 和唯一标签原文', () => {
  const script = { type: 'FrameworkConfig', project: '北区', name: '日常' }
  const targets = specialtyReportTargets(
    [
      { uid: 'other', type: 'OtherConfig' },
      { uid: 'original', ...script },
      { uid: 'unique', ...script, name: '周常' },
      { uid: 'copy', ...script },
    ],
    { FrameworkConfig: { displayName: 'MFW', scope: 'project', segmented: false } }
  )

  expect(targets.map(({ uid, projectLabel }) => [uid, projectLabel])).toEqual([
    ['original', 'MFW · 北区 · 日常 #2'],
    ['unique', 'MFW · 北区 · 周常'],
    ['copy', 'MFW · 北区 · 日常 #4'],
  ])
})
