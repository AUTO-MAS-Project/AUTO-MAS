import { describe, expect, it } from 'vite-plus/test'
import type { ScriptListItem } from './scriptListModel'
import { filterScriptsByKeyword } from './scriptSearch'

const sampleScripts = (): ScriptListItem[] => [
  {
    id: 'maa-1',
    scriptConfigType: 'MaaConfig',
    type: 'MaaFW',
    name: 'MAA',
    projectLabel: 'MAA',
    users: [
      {
        id: 'u1',
        scriptId: 'maa-1',
        showAccount: true,
        name: '主号',
        info: {
          name: '主号',
          enabled: true,
          server: 'Official',
          tags: [
            { text: '已代理 2 次', color: 'green' },
            { text: 'UR-8', color: 'orange' },
          ],
        },
      },
      {
        id: 'u2',
        scriptId: 'maa-1',
        showAccount: true,
        name: '小号',
        info: {
          name: '小号',
          enabled: false,
          server: 'Bilibili',
          tags: [{ text: '未开始', color: 'default' }],
        },
      },
    ],
    usersLoadError: null,
  },
]

describe('filterScriptsByKeyword', () => {
  it('按状态标签文案过滤匹配账号', () => {
    const result = filterScriptsByKeyword(sampleScripts(), 'ur-8')
    expect(result).toHaveLength(1)
    expect(result[0]?.users.map(user => user.id)).toEqual(['u1'])
  })

  it('按服务器字段过滤匹配账号', () => {
    const result = filterScriptsByKeyword(sampleScripts(), 'bilibili')
    expect(result).toHaveLength(1)
    expect(result[0]?.users.map(user => user.id)).toEqual(['u2'])
  })
})
