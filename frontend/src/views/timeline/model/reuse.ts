function same(a: unknown, b: unknown): boolean {
  if (Object.is(a, b)) return true
  if (typeof a !== 'object' || typeof b !== 'object' || !a || !b) return false
  if (Array.isArray(a) !== Array.isArray(b)) return false
  const keys = Object.keys(a)
  return (
    keys.length === Object.keys(b).length &&
    keys.every(key => same(a[key as keyof typeof a], b[key as keyof typeof b]))
  )
}

/** 内容没变就交回原来那一份，靠它的就不用跟着重算、重画。只比普通对象和数组。 */
export const reuse = <T>(next: T, old: T | undefined): T =>
  old !== undefined && same(next, old) ? old : next
