import { describe, expect, it, vi } from 'vite-plus/test'
import { buildConfigMaskView } from './configMaskView'

describe('buildConfigMaskView', () => {
  it('does not translate when there is no active configuration mask', () => {
    const t = vi.fn((key: string) => key)
    expect(buildConfigMaskView(null, t, () => false, 'ja-JP')).toBeNull()
    expect(t).not.toHaveBeenCalled()
  })

  it('preserves the plugin title and tip from fallback locales independently of the description', () => {
    const phrases = new Map([
      [
        'plugins.okww_adapter.scripts.mask.okwwTitle',
        { locale: 'en-US', text: 'Configuring Okww' },
      ],
      ['plugins.okww_adapter.scripts.mask.okwwUnlockTip', { locale: 'zh-CN', text: 'Plugin tip' }],
      ['core.scripts.mask.saveSettings', { locale: 'en-US', text: 'Save and close' }],
    ])
    const t = (key: string) => phrases.get(key)?.text ?? key
    const te = (key: string, locale: string) => phrases.get(key)?.locale === locale
    expect(buildConfigMaskView('Okww', t, te, 'ja-JP')).toEqual({
      iconColor: 'var(--ant-color-primary)',
      title: 'Configuring Okww',
      description: '',
      tip: 'Plugin tip',
      button: 'Save and close',
    })
  })
})
