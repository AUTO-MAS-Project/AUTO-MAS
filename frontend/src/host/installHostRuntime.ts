import * as Vue from 'vue'
import * as VueI18n from 'vue-i18n'
import * as Antd from 'ant-design-vue'
import * as AntdIcons from '@ant-design/icons-vue'
import draggable from 'vuedraggable'
import dayjs from 'dayjs'
import * as HostUi from '@/components/ui'
import * as HostBlocks from '@/components/blocks'
import * as PluginControls from './pluginControls'
import { usePanel } from './panelRuntime'
import * as ScriptTools from './scriptTools'

const vuedraggableCompat = Object.assign({}, draggable, { default: draggable })
const dayjsCompat = Object.assign((...args: Parameters<typeof dayjs>) => dayjs(...args), dayjs, {
  default: dayjs,
})

export interface AutoMasPluginHost {
  vue: typeof Vue
  vueI18n: typeof VueI18n
  antd: typeof Antd
  icons: typeof AntdIcons
  ui: typeof HostUi
  blocks: typeof HostBlocks
  controls: typeof PluginControls
  host: { usePanel: typeof usePanel } & typeof ScriptTools
  vuedraggable: typeof vuedraggableCompat
  dayjs: typeof dayjsCompat
}

declare global {
  var __AUTO_MAS_HOST__: AutoMasPluginHost | undefined
}

export function installPluginHostRuntime() {
  globalThis.__AUTO_MAS_HOST__ = {
    vue: Vue,
    vueI18n: VueI18n,
    antd: Antd,
    icons: AntdIcons,
    ui: HostUi,
    blocks: HostBlocks,
    controls: PluginControls,
    host: { usePanel, ...ScriptTools },
    vuedraggable: vuedraggableCompat,
    dayjs: dayjsCompat,
  }
}
