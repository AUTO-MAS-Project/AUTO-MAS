import * as Vue from 'vue'
import * as Antd from 'ant-design-vue'
import * as AntdIcons from '@ant-design/icons-vue'
import draggable from 'vuedraggable'
import dayjs from 'dayjs'
import * as HostUi from '@/components/ui'
import * as PluginControls from './pluginControls'

const vuedraggableCompat = Object.assign({}, draggable, { default: draggable })
const dayjsCompat = Object.assign((...args: Parameters<typeof dayjs>) => dayjs(...args), dayjs, {
  default: dayjs,
})

export interface AutoMasPluginHost {
  vue: typeof Vue
  antd: typeof Antd
  icons: typeof AntdIcons
  ui: typeof HostUi
  controls: typeof PluginControls
  vuedraggable: typeof vuedraggableCompat
  dayjs: typeof dayjsCompat
}

declare global {
  var __AUTO_MAS_HOST__: AutoMasPluginHost | undefined
}

export function installPluginHostRuntime() {
  globalThis.__AUTO_MAS_HOST__ = {
    vue: Vue,
    antd: Antd,
    icons: AntdIcons,
    ui: HostUi,
    controls: PluginControls,
    vuedraggable: vuedraggableCompat,
    dayjs: dayjsCompat,
  }
}
