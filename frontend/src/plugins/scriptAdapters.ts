import type { PluginAdapterBinding } from '@/views/pluginCenter/pluginCenterModel'
import hsrIcon from '@/assets/hsr.png'
import m9aIcon from '@/assets/M9A.png'
import maafwIcon from '@/assets/maafw.png'
import mssIcon from '@/assets/mss.png'
import okwwIcon from '@/assets/ok-ww.ico'
import baahIcon from '@/assets/baah.png'
import bettergiIcon from '@/assets/bettergi.ico'
import maaIcon from '@/assets/MAA.png'
import oknteIcon from '@/assets/ok-nte.ico'
import maaEndIcon from '@/assets/MaaEnd.png'
import srcIcon from '@/assets/SRC.png'
import whimboxIcon from '@/assets/whimbox.png'
import zzzOdIcon from '@/assets/zzz-od.ico'

/** 插件中心按所属插件对上托管类型、计划表类型与专项图标。 */
export const SCRIPT_PLUGIN_BINDINGS: PluginAdapterBinding[] = [
  { pluginId: 'maafw_adapter', scriptType: 'MaaFW', logo: maafwIcon },
  { pluginId: 'm9a_adapter', scriptType: 'M9A', logo: m9aIcon },
  { pluginId: 'mss_adapter', scriptType: 'MSS', logo: mssIcon, planConfigType: 'MSSPlanConfig' },
  { pluginId: 'bettergi_adapter', scriptType: 'BetterGI', logo: bettergiIcon },
  { pluginId: 'maa_adapter', scriptType: 'MAA', logo: maaIcon, planConfigType: 'MaaPlanConfig' },
  {
    pluginId: 'oknte_adapter',
    scriptType: 'OkNte',
    logo: oknteIcon,
    planConfigType: 'OkNtePlanConfig',
  },
  {
    pluginId: 'okww_adapter',
    scriptType: 'Okww',
    logo: okwwIcon,
    planConfigType: 'OkwwPlanConfig',
  },
  { pluginId: 'hsr_adapter', scriptType: 'HSR', logo: hsrIcon },
  { pluginId: 'baah_adapter', scriptType: 'BAAH', logo: baahIcon },
  { pluginId: 'src_adapter', scriptType: 'SRC', logo: srcIcon },
  { pluginId: 'whimbox_adapter', scriptType: 'Whimbox', logo: whimboxIcon },
  {
    pluginId: 'maaend_adapter',
    scriptType: 'MaaEnd',
    logo: maaEndIcon,
    planConfigType: 'MaaEndPlanConfig',
  },
  { pluginId: 'zzzod_adapter', scriptType: 'ZzzOd', logo: zzzOdIcon },
]
