import {
  BasicInfoBlock,
  ConfigRestoreBlock,
  ConfigSourceBlock,
  DeclarativeGroup,
  ExecutionSessionBlock,
  GameBindingBlock,
  NotifyBlock,
  ScriptHooksBlock,
  WebhooksBlock,
} from '../blocks'
import { createHostRegistry } from './registry'

/** 预置宿主全部公开 Block 的默认组件注册表。 */
export const defaultHostRegistry = createHostRegistry({
  'basic-info': BasicInfoBlock,
  'config-restore': ConfigRestoreBlock,
  'config-source': ConfigSourceBlock,
  'declarative-group': DeclarativeGroup,
  'execution-session': ExecutionSessionBlock,
  'game-binding': GameBindingBlock,
  notify: NotifyBlock,
  'script-hooks': ScriptHooksBlock,
  webhooks: WebhooksBlock,
})
