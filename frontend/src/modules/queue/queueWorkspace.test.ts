import { describe, expect, it } from 'vite-plus/test'
import { applyQueueOrder } from './queueOrder'
import {
  WEEKDAY_ORDER,
  WEEKDAYS_ONLY,
  WEEKEND_ONLY,
  formatCycleDuration,
  formatQueueTimingSummary,
  formatWeekdaySummary,
  normalizeClockInput,
  sortWeekdays,
} from './queueFormat'
import { normalizeQueueItems, normalizeQueueTimeSets } from './queueNormalize'
import { resolveScriptIcon } from './useQueueScripts'
import { SCRIPT_METADATA } from '@/core/scripts/scriptMetadata'
import { maafwUsesProjectIcon } from '@/core/scripts/maafwFamily'

const t = (key: string, params?: Record<string, unknown>) => {
  const dict: Record<string, string> = {
    'core.queue.flow.noDays': '未选择',
    'core.queue.flow.everyDay': '每天',
    'core.queue.flow.weekdays': '工作日',
    'core.queue.flow.weekend': '周末',
    'core.queue.flow.listSeparator': '、',
    'core.queue.flow.durationHours': '{hours} 小时',
    'core.queue.flow.durationMinutes': '{minutes} 分钟',
    'core.queue.flow.durationHoursMinutes': '{hours} 小时 {minutes} 分钟',
    'core.queue.flow.everyInterval': '每 {duration}',
    'core.queue.flow.noActiveTime': '尚无有效定时',
    'core.queue.flow.onStartAlways': '每次启动时',
    'core.queue.flow.onStartDailyFirst': '每日首次启动时',
    'core.queue.flow.manualTrigger': '手动启动',
    'core.queue.time.Monday': '周一',
    'core.queue.time.Tuesday': '周二',
    'core.queue.time.Wednesday': '周三',
    'core.queue.time.Thursday': '周四',
    'core.queue.time.Friday': '周五',
    'core.queue.time.Saturday': '周六',
    'core.queue.time.Sunday': '周日',
  }
  let text = dict[key] ?? key
  if (params) {
    for (const [k, v] of Object.entries(params)) {
      text = text.split(`{${k}}`).join(String(v))
    }
  }
  return text
}

describe('queueOrder', () => {
  it('按本地保存顺序重排队列，新增队列保持后端相对顺序接在末尾', () => {
    const input = [{ id: 'a' }, { id: 'b' }, { id: 'c' }, { id: 'd' }]
    expect(applyQueueOrder(input, ['c', 'a', 'removed']).map(x => x.id)).toEqual([
      'c',
      'a',
      'b',
      'd',
    ])
  })

  it('无本地顺序时保持原顺序', () => {
    const input = [{ id: 'x' }, { id: 'y' }]
    expect(applyQueueOrder(input, []).map(x => x.id)).toEqual(['x', 'y'])
  })
})

describe('queueFormat', () => {
  it('星期排序与去重，并正确生成简洁摘要', () => {
    expect(sortWeekdays(['Wednesday', 'Monday', 'Monday', 'Invalid'])).toEqual([
      'Monday',
      'Wednesday',
    ])
    expect(formatWeekdaySummary([], t)).toBe('未选择')
    expect(formatWeekdaySummary(WEEKDAY_ORDER, t)).toBe('每天')
    expect(formatWeekdaySummary(WEEKDAYS_ONLY, t)).toBe('工作日')
    expect(formatWeekdaySummary(WEEKEND_ONLY, t)).toBe('周末')
    expect(formatWeekdaySummary(['Wednesday', 'Monday'], t)).toBe('周一、周三')
  })

  it('格式化循环间隔时长', () => {
    expect(formatCycleDuration(480, t)).toBe('8 小时')
    expect(formatCycleDuration(90, t)).toBe('1 小时 30 分钟')
    expect(formatCycleDuration(45, t)).toBe('45 分钟')
  })

  it('汇总队列触发方式摘要', () => {
    const times = [
      { time: '04:01:00', enabled: true, days: WEEKDAY_ORDER },
      { time: '12:30:00', enabled: false, days: WEEKDAYS_ONLY },
    ]
    expect(
      formatQueueTimingSummary(
        { TimeEnabled: true, CycleEnabled: true, StartUpMode: 'DailyFirst' },
        480,
        times,
        raw => raw.slice(0, 5),
        t
      )
    ).toBe('每天 04:01 · 每 8 小时 · 每日首次启动时')

    expect(
      formatQueueTimingSummary(
        { TimeEnabled: false, CycleEnabled: false, StartUpMode: 'Never' },
        60,
        [],
        raw => raw,
        t
      )
    ).toBe('手动启动')

    expect(
      formatQueueTimingSummary(
        { TimeEnabled: true, CycleEnabled: false, StartUpMode: 'Never' },
        60,
        [],
        raw => raw,
        t
      )
    ).toBe('尚无有效定时')
  })

  it('规范化 24 小时时刻输入并拒绝非法时间', () => {
    expect(normalizeClockInput('0425')).toBe('04:25')
    expect(normalizeClockInput(' 09:05 ')).toBe('09:05')
    expect(normalizeClockInput('2500')).toBeNull()
    expect(normalizeClockInput('12:60')).toBeNull()
    expect(normalizeClockInput('abc')).toBeNull()
  })
})

describe('workspace normalizers', () => {
  it('规范化队列项与定时项', () => {
    const items = normalizeQueueItems({
      index: [{ uid: 'i1' }, { uid: 'missing' }],
      data: {
        i1: {
          Info: { ScriptId: 's1', UserIds: ['u1'], ExecutionSession: 'main' },
          Schedule: { Days: ['Friday', 'Monday'] },
        },
      },
    })
    expect(items).toEqual([
      {
        id: 'i1',
        script: 's1',
        userIds: ['u1'],
        session: 'main',
        schedule: { Days: ['Monday', 'Friday'] },
      },
    ])

    const times = normalizeQueueTimeSets({
      index: [{ uid: 't1' }],
      data: {
        t1: {
          Info: { Time: '08:30:00', Enabled: true, Days: ['Sunday', 'Monday'] },
        },
      },
    })
    expect(times).toEqual([
      {
        id: 't1',
        time: '08:30:00',
        enabled: true,
        days: ['Monday', 'Sunday'],
      },
    ])
  })
})

describe('resolveScriptIcon & maafwUsesProjectIcon', () => {
  it('仅通用 MaaFW 启用项目图标，非家族类型不兜底成 MaaFW', () => {
    expect(maafwUsesProjectIcon('MaaFW')).toBe(true)
    expect(maafwUsesProjectIcon('M9A')).toBe(false)
    expect(maafwUsesProjectIcon('MSS')).toBe(false)
    expect(maafwUsesProjectIcon('General')).toBe(false)
    expect(maafwUsesProjectIcon('HSR')).toBe(false)
    expect(maafwUsesProjectIcon(null)).toBe(false)
    expect(maafwUsesProjectIcon(undefined)).toBe(false)

    expect(resolveScriptIcon('s-gen', 'General')).toEqual({
      iconUrl: SCRIPT_METADATA.General.logo,
      fallbackIconUrl: SCRIPT_METADATA.General.logo,
    })
    expect(resolveScriptIcon('s-hsr', 'HSR')).toEqual({
      iconUrl: SCRIPT_METADATA.HSR.logo,
      fallbackIconUrl: SCRIPT_METADATA.General.logo,
    })
    expect(resolveScriptIcon('s-m9a', 'M9A')).toEqual({
      iconUrl: SCRIPT_METADATA.M9A.logo,
      fallbackIconUrl: SCRIPT_METADATA.General.logo,
    })
    expect(resolveScriptIcon('s-mss', 'MSS')).toEqual({
      iconUrl: SCRIPT_METADATA.MSS.logo,
      fallbackIconUrl: SCRIPT_METADATA.General.logo,
    })
    const maafw = resolveScriptIcon('s-mfw', 'MaaFW')
    expect(maafw.iconUrl).toContain('/api/scripts/project-icon?scriptId=s-mfw')
    expect(maafw.fallbackIconUrl).toBe(SCRIPT_METADATA.MaaFW.logo)
    expect(resolveScriptIcon('s-custom', 'CustomPlugin')).toEqual({
      iconUrl: SCRIPT_METADATA.General.logo,
      fallbackIconUrl: SCRIPT_METADATA.General.logo,
    })
  })
})
