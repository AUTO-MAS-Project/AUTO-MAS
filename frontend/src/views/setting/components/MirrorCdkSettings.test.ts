// @vitest-environment vue-client
import { expect, it, vi } from 'vite-plus/test'
import { h } from 'vue'
import { fire, testView } from '../../../../tests/vueRenderer'
import { UI_MASKED_VALUE } from '@/utils/fieldPatch'
import MirrorCdkSettings from './MirrorCdkSettings.vue'

const queryMirrorCdk = vi.hoisted(() => vi.fn().mockResolvedValue({ status: 'ok' }))
vi.mock('@/composables/useSettingsApi', () => ({ useSettingsApi: () => ({ queryMirrorCdk }) }))
vi.mock('vue-i18n', () => ({ useI18n: () => ({ t: (key: string) => key }) }))

it('保留无法解密的 CDK，输入替换值后才查询并保存', async () => {
  const save = vi.fn().mockResolvedValue(true)
  const view = testView(() =>
    h(MirrorCdkSettings, {
      settings: { Update: { Source: 'MirrorChyan', MirrorChyanCDK: UI_MASKED_VALUE } },
      handleSettingChange: save,
    })
  )
  view.stub({ AInputPassword: 'input', ATypographyText: 'span', AButton: 'button' })
  view.app.component('ATooltip', () => null)
  view.mount()
  try {
    const input = view.find('input')!
    expect(input.props.value).toBe('')
    expect(input.props.placeholder).toBe('core.plugins.maskedPlaceholder')
    await fire(input, 'onBlur')
    expect(queryMirrorCdk).not.toHaveBeenCalled()
    expect(save).not.toHaveBeenCalled()
    await fire(input, 'onUpdate:value', 'replacement-cdk')
    await fire(input, 'onBlur')
    expect(queryMirrorCdk).toHaveBeenCalledExactlyOnceWith('replacement-cdk')
    expect(save).toHaveBeenCalledExactlyOnceWith('Update', 'MirrorChyanCDK', 'replacement-cdk')
  } finally {
    view.app.unmount()
  }
})
