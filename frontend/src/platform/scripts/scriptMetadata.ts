import type { BuiltinScriptType, PluginEditorScriptType } from '@/platform/scripts/script'
import generalIcon from '@/shared/assets/AUTO-MAS.ico'
import hsrIcon from '@/shared/assets/hsr.png'
import m9aIcon from '@/shared/assets/M9A.ico'
import maafwIcon from '@/shared/assets/maafw.png'
import mssIcon from '@/shared/assets/mss.png'

export interface ScriptMetadata {
  logo: string
  /** 图片 alt 与页头展示名；列表中的专项文案仍由所属模块决定。 */
  label: string
  typeTagColor: string
  routeSuffix: string
  routeTitles: Record<'script' | 'userAdd' | 'userEdit', string>
  createOrder?: number
  create?: {
    titleKey: string
    descriptionKey: string
    /** 保留中文搜索别名，不能随界面语言翻译。 */
    keywords: string[]
    group: 'general' | 'specialized'
  }
}

// 这里只放静态资料，不引入页面，供页面与列表共同读取而不形成依赖环。
// 已插件化专项不在这里登记新建卡片资料；剩余 create 仅用于宿主和待迁移类型。
export const SCRIPT_METADATA = {
  General: {
    logo: generalIcon,
    label: 'AUTO-MAS',
    typeTagColor: 'green',
    routeSuffix: 'general',
    routeTitles: {
      script: '编辑通用脚本',
      userAdd: '添加通用用户',
      userEdit: '编辑通用用户',
    },
    createOrder: 0,
    create: {
      titleKey: 'core.scripts.type.General',
      descriptionKey: 'core.scripts.create.typeDesc.General',
      keywords: ['general', '通用', '自定义'],
      group: 'general',
    },
  },
  HSR: {
    logo: hsrIcon,
    label: 'HSR',
    typeTagColor: 'purple',
    routeSuffix: 'hsr',
    createOrder: 8,
    create: {
      titleKey: 'plugins.hsr_adapter.scripts.type.HSR',
      descriptionKey: 'plugins.hsr_adapter.scripts.create.typeDesc.HSR',
      keywords: ['hsr', '三月七', 'sra'],
      group: 'specialized',
    },
  },
  M9A: {
    logo: m9aIcon,
    label: 'M9A',
    typeTagColor: 'cyan',
    routeSuffix: 'm9a',
    createOrder: 5,
    create: {
      titleKey: 'plugins.m9a_adapter.scripts.type.M9A',
      descriptionKey: 'plugins.m9a_adapter.scripts.create.typeDesc.M9A',
      keywords: ['m9a', '1999', '重返未来'],
      group: 'specialized',
    },
  },
  MaaFW: {
    logo: maafwIcon,
    label: 'MFW',
    typeTagColor: 'geekblue',
    routeSuffix: 'maafw',
    createOrder: 1,
    create: {
      // MaaFW 是通用引擎，不是专项：任何带 interface.json 的项目都由它运行，和「通用脚本」并列。
      titleKey: 'plugins.maafw_adapter.scripts.type.MaaFW',
      descriptionKey: 'plugins.maafw_adapter.scripts.create.typeDesc.MaaFW',
      keywords: ['maafw', 'maaframework', 'framework', 'mfw', 'interface.json', '通用'],
      group: 'general',
    },
  },
  MSS: {
    logo: mssIcon,
    label: 'MSS',
    typeTagColor: 'orange',
    routeSuffix: 'mss',
    createOrder: 13,
    create: {
      titleKey: 'plugins.mss_adapter.scripts.type.MSS',
      descriptionKey: 'plugins.mss_adapter.scripts.create.typeDesc.MSS',
      keywords: ['mss', 'maastellasora', '星塔旅人', 'stella', 'maaframework'],
      group: 'specialized',
    },
  },
} satisfies Record<Exclude<BuiltinScriptType, PluginEditorScriptType>, ScriptMetadata> &
  Partial<Record<PluginEditorScriptType, Omit<ScriptMetadata, 'routeTitles'>>>

export const isBuiltinScriptType = (type: string): type is keyof typeof SCRIPT_METADATA =>
  Object.prototype.hasOwnProperty.call(SCRIPT_METADATA, type)
