import { describe, expect, it } from 'vite-plus/test'
import {
  diffAccountForm,
  toAccountForm,
  type AccountForm,
  type AccountInstance,
} from './gameSignAccounts'

const baseForm: AccountForm = {
  Name: '主号',
  Enabled: true,
  MiyousheToken: 'miyoushe-cookie',
  CloudGenshinToken: 'combo-token',
  KuroToken: 'kuro-token',
  SklandToken: 'skland-token',
  TaygedoToken: 'taygedo-token',
}

const account: AccountInstance = {
  uid: '8e472fe6',
  ...baseForm,
  MiyousheDeviceId: 'device-id',
  MiyousheDeviceFp: 'device-fp',
}

describe('toAccountForm', () => {
  it('只带出抽屉可编辑的字段，设备标识不进表单', () => {
    const form = toAccountForm(account)

    expect(form).toEqual(baseForm)
    expect(Object.keys(form)).not.toContain('MiyousheDeviceId')
    expect(Object.keys(form)).not.toContain('MiyousheDeviceFp')
  })

})

describe('diffAccountForm', () => {
  it('只返回改动过的凭据，未改动的字段不回写', () => {
    const next: AccountForm = { ...baseForm, KuroToken: 'kuro-token-new' }

    expect(diffAccountForm(baseForm, next)).toEqual({ KuroToken: 'kuro-token-new' })
  })

  it('清空凭据会产生空字符串字段，而不是被当成无改动丢掉', () => {
    const next: AccountForm = { ...baseForm, TaygedoToken: '' }

    expect(diffAccountForm(baseForm, next)).toEqual({ TaygedoToken: '' })
  })

  it('名称与启用状态各自独立提交', () => {
    const next: AccountForm = { ...baseForm, Name: '副号', Enabled: false }

    expect(diffAccountForm(baseForm, next)).toEqual({ Name: '副号', Enabled: false })
  })
})
