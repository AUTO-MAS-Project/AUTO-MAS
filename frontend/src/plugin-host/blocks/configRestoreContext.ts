import type { ComputedRef, InjectionKey } from 'vue'
import type { BackupTargetHint } from '@/api'
import type { ConfigRestoreProps } from '@/platform/ui/configRestore'

export interface ConfigRestoreContext {
  targets: ComputedRef<BackupTargetHint[]>
  api: ConfigRestoreProps['api']
  open: { value: boolean }
  onNativeView: ComputedRef<((owner: 'script' | 'user') => Promise<boolean>) | undefined>
  dirty: ComputedRef<boolean>
  disabled: ComputedRef<boolean>
  scriptName: ComputedRef<string>
  scriptId: ComputedRef<string>
  userId: ComputedRef<string | null>
}

export const configRestoreContextKey: InjectionKey<ConfigRestoreContext> =
  Symbol('configRestoreContext')
