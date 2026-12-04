import { expect, it } from 'vite-plus/test'
import { i18n } from '@/i18n'
import type { ScriptListUser } from './scriptListModel'
import { getZzzOdRegionLabel } from './scriptListPresentation'

it('preserves a fallback-locale region translation and uses the saved region code if missing', () => {
  const { locale, getLocaleMessage, setLocaleMessage } = i18n.global
  const previousLocale = locale.value
  const previousEnglish = getLocaleMessage('en-US')
  const english = {
    ...previousEnglish,
    plugins: { zzzod_adapter: { edit: { zzzodRegionUs: 'America server' } } },
  }
  const user = (GameRegion: string) => ({ Game: { GameRegion } }) as ScriptListUser
  try {
    locale.value = 'ja-JP'
    setLocaleMessage('en-US', english)
    expect(getZzzOdRegionLabel(user('us'))).toBe('America server')
    expect(getZzzOdRegionLabel(user('eu'))).toBe('eu')
  } finally {
    setLocaleMessage('en-US', previousEnglish)
    locale.value = previousLocale
  }
})
