import type { ThemeConfig } from 'antd'

const primary = '#126e61'

export const theme: ThemeConfig = {
  token: {
    colorPrimary: primary,
    colorInfo: primary,
    colorText: '#1d3035',
    colorTextSecondary: '#60727a',
    colorBorder: '#d8e1e3',
    borderRadius: 9,
    fontSize: 14,
    fontFamily: 'Inter, -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif',
  },
  components: {
    Button: { primaryShadow: 'none', controlHeightLG: 44, paddingInlineLG: 22 },
    Segmented: { trackBg: '#eaf0f1', trackPadding: 4, itemSelectedColor: '#0e675a' },
    Tabs: { horizontalMargin: '0', horizontalItemGutter: 26 },
  },
}
