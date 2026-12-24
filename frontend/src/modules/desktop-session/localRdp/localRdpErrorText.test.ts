import { expect, it } from 'vite-plus/test'
import messages from '../../../../electron/services/localRdpMessages.json'
import { localRdpErrorText } from './localRdpErrorText'

for (const [locale, { errors }] of Object.entries(messages)) {
  it(`${locale}: 同一登录失败保留原始错误码，未识别的错误不冒充登录失败`, () => {
    const t = (key: string) =>
      key === 'bootstrap.localRdp.errors.local_preview_logon_failed'
        ? errors.local_preview_logon_failed
        : key
    for (const error of [
      'FreeRDP 0x00020014',
      new Error("Error invoking remote method 'local-rdp': Error: FreeRDP 0x00020014"),
    ]) {
      expect(localRdpErrorText(error, 'generic', t)).toBe(errors.local_preview_logon_failed)
      expect(localRdpErrorText(error, 'generic', t)).toContain('0x00020014')
    }
    expect(localRdpErrorText('FreeRDP 0x00020015', 'generic', t)).toBe('FreeRDP 0x00020015')
    expect(localRdpErrorText('unrecognized_code', 'generic', t)).toBe('generic')
  })
}
