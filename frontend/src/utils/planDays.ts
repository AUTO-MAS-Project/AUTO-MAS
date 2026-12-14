// 计划表「按天」的公共约定：周计划是周一~周日，多天轮换是第 1~N 天。两者在接口里都是
// 配置分组名：星期名保持原样，轮换天为 Day1~Day31，与后端 config/plan.py 一致。

export type PlanMode = 'ALL' | 'Weekly' | 'Rotate'

export const PLAN_WEEKDAY_KEYS = [
  'Monday',
  'Tuesday',
  'Wednesday',
  'Thursday',
  'Friday',
  'Saturday',
  'Sunday',
] as const

export const PLAN_ROTATE_DAYS_DEFAULT = 7
export const PLAN_ROTATE_DAYS_MIN = 1
export const PLAN_ROTATE_DAYS_MAX = 31

const isWeekdayKey = (day: string): boolean =>
  (PLAN_WEEKDAY_KEYS as readonly string[]).includes(day)

/** 轮换天数夹到合法区间，读不出数字就用默认值 */
export const clampRotateDays = (raw: unknown): number => {
  const parsed = typeof raw === 'string' ? Number(raw) : raw
  if (typeof parsed !== 'number' || !Number.isInteger(parsed)) return PLAN_ROTATE_DAYS_DEFAULT
  return Math.min(Math.max(parsed, PLAN_ROTATE_DAYS_MIN), PLAN_ROTATE_DAYS_MAX)
}

/** 该用哪些天键：周计划七天，多天轮换是 "1"~"N" */
export const planDayKeys = (mode: string | undefined, rotateDays: unknown): string[] => {
  if (mode !== 'Rotate') return [...PLAN_WEEKDAY_KEYS]
  return Array.from({ length: clampRotateDays(rotateDays) }, (_, index) => String(index + 1))
}

/** 天键的词表 key 与插值参数：星期名走 plan.week.*，轮换天走 plan.rotateDay（带 {n}） */
export const planDayLabel = (day: string): { key: string; params: Record<string, unknown> } =>
  isWeekdayKey(day)
    ? { key: `core.plan.week.${day}`, params: {} }
    : { key: 'core.plan.rotateDay', params: { n: day } }

/** 计划列对应的配置分组。 */
export const planColumnGroup = (key: string): string =>
  key === 'ALL' || isWeekdayKey(key) ? key : `Day${key}`
