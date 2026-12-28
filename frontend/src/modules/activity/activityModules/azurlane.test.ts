import { expect, it, vi } from 'vite-plus/test'
import { buildAzurlaneActivityPresentation } from './azurlane'
import { buildSraActivityPresentation } from './sra'
import type { SraPresentationContext } from './types'
import type { SraActivityItem } from '@/core/config/home'
import { GameCalendarActivityCompletionIn } from '@/api'

// 只验证纯展示函数；数据源 Hook 在模块导入时会读取 Electron 日志接口。
vi.mock('../useAzurlaneActivitySource', () => ({ useAzurlaneActivitySource: vi.fn() }))
vi.mock('../useSraActivitySource', () => ({ useSraActivitySource: vi.fn() }))

it('keeps a verified current cover on its own activity, without borrowing it for other activities', () => {
  const now = Date.now()
  const startTime = new Date(now - 60_000).toISOString()
  const endTime = new Date(now + 60_000).toISOString()
  const main: SraActivityItem = {
    name: 'main',
    cover: 'verified-cover.jpg',
    startTime,
    endTime,
    description: '',
    kind: '',
  }
  const child: SraActivityItem = { ...main, name: 'child', cover: '' }
  const context = {
    game: GameCalendarActivityCompletionIn.game.AZURLANE,
    overview: {
      Available: true,
      Stale: false,
      Message: '',
      version: '',
      versionName: main.name,
      cover: main.cover,
      startTime,
      endTime,
      activities: [main, child],
    },
    loading: false,
    now,
    t: ((key: string) => key) as SraPresentationContext['t'],
  } satisfies SraPresentationContext

  const mainPresentation = buildAzurlaneActivityPresentation(context)
  expect(mainPresentation.cover).toEqual(main.cover)
  expect(
    mainPresentation.activities.items.map(item => [item.name, item.image, item.fallbackImage])
  ).toEqual([
    ['main', main.cover, ''],
    ['child', '', ''],
  ])

  const childContext = {
    ...context,
    overview: { ...context.overview, cover: child.cover, versionName: child.name },
  }
  const childPresentation = buildAzurlaneActivityPresentation(childContext)
  expect(childPresentation.subtitle).toEqual(child.name)
  expect(childPresentation.cover).toEqual('')
  expect(buildSraActivityPresentation(childContext).cover).toEqual(main.cover)
})
