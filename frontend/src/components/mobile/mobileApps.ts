/** 入口卡片上的一行说明：这个页面给谁用、做什么 */
export interface MobileAppRole {
  who: string
  does: string
  tone: 'mint' | 'peach'
}

export interface MobileAppEntry {
  key: string
  title: string
  href: string
  /** 单据卡的分类抬头 */
  kicker: string
  /** 大号字标与并排短标签，合起来就是入口名称（如 COA + 填报） */
  mark: string
  label: string
  /** 卡片底部 CTA 的动作文案 */
  action: string
  roles: MobileAppRole[]
}

/**
 * 移动端导航页的入口表。
 * 加一个移动端页面：这里加一条，再到 mobile-gateway 的 nginx.conf.template 放行页面地址和它用到的接口。
 */
export const mobileApps: MobileAppEntry[] = [
  {
    key: 'coa',
    title: 'COA 填报',
    href: '/mobile/coa',
    kicker: '质量控制',
    mark: 'COA',
    label: '填报',
    action: '开始填报',
    roles: [
      { who: '检验员', does: '填检测结果', tone: 'mint' },
      { who: '接单员', does: '登记执行标准', tone: 'peach' },
    ],
  },
]
