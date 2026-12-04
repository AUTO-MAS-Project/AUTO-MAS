import { describe, expect, it, vi } from 'vite-plus/test'
import { buildMaaFWScriptIconUrl } from './maafwProjectIcon'

vi.mock('@/api', () => ({ OpenAPI: { BASE: 'http://localhost:36164' } }))

describe('buildMaaFWScriptIconUrl', () => {
  it('通过通用入口请求指定脚本的图标', () => {
    const url = new URL(buildMaaFWScriptIconUrl('target & copy'))

    expect(url.origin).toBe('http://localhost:36164')
    expect(url.pathname).toBe('/api/scripts/project-icon')
    expect(url.searchParams.get('scriptId')).toBe('target & copy')
    expect(url.searchParams.has('rev')).toBe(false)
  })

  it('带上图标缓存版本', () => {
    expect(buildMaaFWScriptIconUrl('target', 42)).toBe(
      'http://localhost:36164/api/scripts/project-icon?scriptId=target&rev=42'
    )
  })
})
