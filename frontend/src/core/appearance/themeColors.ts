export type ThemeColor =
  | 'blue'
  | 'purple'
  | 'cyan'
  | 'green'
  | 'magenta'
  | 'pink'
  | 'red'
  | 'orange'
  | 'yellow'
  | 'volcano'
  | 'geekblue'
  | 'lime'
  | 'gold'

// 预设主题色
export const themeColors: Record<ThemeColor, string> = {
  blue: '#1677ff',
  purple: '#722ed1',
  cyan: '#13c2c2',
  green: '#52c41a',
  magenta: '#eb2f96',
  pink: '#eb2f96',
  red: '#ff4d4f',
  orange: '#fa8c16',
  yellow: '#fadb14',
  volcano: '#fa541c',
  geekblue: '#2f54eb',
  lime: '#a0d911',
  gold: '#faad14',
}

// 白面鸮的选中底色与插画表面单独配对，避免灰紫主色派生出接近背景的灰阶。
export const ptilopsisColors = {
  light: {
    onPrimary: '#ffffff',
    tokens: {
      colorPrimaryBg: '#edeaff',
      colorPrimaryBgHover: '#e5e1ff',
      colorPrimaryBorder: '#7263c5',
      colorPrimaryHover: '#6056bb',
      colorPrimaryActive: '#40348c',
      colorTextPlaceholder: '#686982',
    },
  },
  dark: {
    onPrimary: '#141d42',
    tokens: {
      colorPrimaryBg: '#303e69',
      colorPrimaryBgHover: '#313f6b',
      colorPrimaryBorder: '#899ff0',
      colorPrimaryHover: '#c1cdff',
      colorPrimaryActive: '#99aafe',
      colorTextPlaceholder: '#a2a7c4',
    },
  },
}
