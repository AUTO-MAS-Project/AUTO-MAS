import { h } from 'vue'
import type { FunctionalComponent } from 'vue'
import {
  CaretRightFilled,
  CheckCircleFilled,
  ClockCircleOutlined,
  CloseCircleFilled,
  CodeOutlined,
  BlockOutlined,
  HourglassOutlined,
  LinkOutlined,
  MinusCircleFilled,
  MobileOutlined,
  PushpinOutlined,
  SyncOutlined,
  ThunderboltOutlined,
  UserOutlined,
  WindowsOutlined,
} from '@ant-design/icons-vue'
import type { Lane } from '../model/types'
import type { BlockIcon } from './blockModel'

export const BLOCK_ICONS: Record<BlockIcon, typeof ClockCircleOutlined> = {
  clock: ClockCircleOutlined,
  link: LinkOutlined,
  sync: SyncOutlined,
  startup: ThunderboltOutlined,
  once: PushpinOutlined,
  play: CaretRightFilled,
  wait: HourglassOutlined,
  done: CheckCircleFilled,
  stopped: MinusCircleFilled,
  failed: CloseCircleFilled,
}

export function laneIcon({ id, kind }: Lane) {
  if (kind === 'emulator') return MobileOutlined
  if (kind === 'background') return CodeOutlined
  if (kind === 'desktop') return WindowsOutlined
  return id === 'desktop' ? BlockOutlined : UserOutlined
}

/** antd 里没有的两个，尺寸跟着字号走，和 antd 图标一样。 */
const glyph = (paths: string[], stroke = true): FunctionalComponent => {
  const paint = stroke
    ? {
        fill: 'none',
        stroke: 'currentColor',
        'stroke-width': 1.8,
        'stroke-linecap': 'round',
        'stroke-linejoin': 'round',
      }
    : { fill: 'currentColor' }
  return () =>
    h('span', { class: 'anticon', 'aria-hidden': 'true' }, [
      h(
        'svg',
        { viewBox: '0 0 24 24', width: '1em', height: '1em', ...paint },
        paths.map(d => h('path', { d }))
      ),
    ])
}

export const MagnetIcon = glyph(['M5 3h4v8a3 3 0 0 0 6 0V3h4v8a7 7 0 0 1-14 0z', 'M5 7h4M15 7h4'])
export const StopSquareIcon = glyph(
  [
    'M7.5 5h9A2.5 2.5 0 0 1 19 7.5v9a2.5 2.5 0 0 1-2.5 2.5h-9A2.5 2.5 0 0 1 5 16.5v-9A2.5 2.5 0 0 1 7.5 5z',
  ],
  false
)
