// Runtime package-index catalog keys. This is a preferred source, not an exclusive source.
export const packageIndexSources = [
  'pypi',
  'aliyun',
  'tsinghua',
  'tencent',
  'ustc',
  'huawei',
] as const
export type PackageIndexSource = (typeof packageIndexSources)[number]

export function isPackageIndexSource(value: unknown): value is PackageIndexSource {
  return typeof value === 'string' && packageIndexSources.some(source => source === value)
}
