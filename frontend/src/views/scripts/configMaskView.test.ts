import { describe, expect, it } from 'vite-plus/test'
import { buildConfigMaskView, maaEndConfigNotice } from './configMaskView'

describe('buildConfigMaskView', () => {
  it('preserves the plugin title and tip from fallback locales independently of the description', () => {
    const phrases = new Map([
      [
        'plugins.okww_adapter.scripts.mask.okwwTitle',
        { locale: 'en-US', text: 'Configuring Okww' },
      ],
      ['plugins.okww_adapter.scripts.mask.okwwUnlockTip', { locale: 'zh-CN', text: 'Plugin tip' }],
      ['core.scripts.mask.saveSettings', { locale: 'en-US', text: 'Save and close' }],
      ['core.comp.configuring', { locale: 'en-US', text: 'Configuring' }],
      ['core.scripts.mask.unlockTip', { locale: 'en-US', text: 'Unlock tip' }],
    ])
    const t = (key: string) => phrases.get(key)?.text ?? key
    const te = (key: string, locale: string) => phrases.get(key)?.locale === locale
    expect(buildConfigMaskView('Okww', t, te, 'ja-JP')).toMatchObject({
      title: 'Configuring Okww',
      description: '',
      tip: 'Plugin tip',
      button: 'Save and close',
    })
    expect(buildConfigMaskView('Whimbox', t, te, 'ja-JP')).toMatchObject({
      title: 'Configuring',
      description: '',
      tip: 'Unlock tip',
    })
  })
})

describe('maaEndConfigNotice', () => {
  const t = (key: string, params: Record<string, string>) =>
    `${key}: ${Object.values(params).join('/')}`

  it('uses host messages with the script name and label when plugin messages are missing', () => {
    expect(maaEndConfigNotice(t, () => false, 'en-US')).toBe(
      'core.scripts.toast.startFailedRaw: MaaEnd'
    )
    expect(maaEndConfigNotice(t, () => false, 'en-US', 'Test script')).toBe(
      'core.scripts.toast.configStarted: Test script/MaaEnd'
    )
  })

  it('uses the plugin message when present in a fallback locale', () => {
    const key = 'plugins.maaend_adapter.scripts.toast.maaEndScriptStarted'
    expect(
      maaEndConfigNotice(
        t,
        (candidate, loc) => candidate === key && loc === 'en-US',
        'ja-JP',
        'Test script'
      )
    ).toBe(`${key}: Test script`)
  })
})
