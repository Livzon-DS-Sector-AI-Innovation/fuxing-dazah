// 表头吸顶配置（劳动合同各表格共用）。
// 页面的滚动容器是布局外壳的 <main>（AppShell，自带 16px 内边距）：sticky 的偏移从内容区边缘算起，
// 要抵消这段内边距表头才贴得住顶栏；把滚动容器告诉表格，横向滚动条才会跟着这块区域显隐。

/** 与 AppShell 里 main 的 p-4 对应；那边的内边距改了这里要跟着改 */
const PAGE_PADDING_TOP = 16

function getScrollContainer(): Window | HTMLElement {
  // 服务端渲染时没有 document，返回空值即可：rc-table 对取不到容器有自己的兜底
  if (typeof document === 'undefined') return undefined as unknown as HTMLElement
  return document.querySelector('main') ?? window
}

export const STICKY_HEADER = { offsetHeader: -PAGE_PADDING_TOP, getContainer: getScrollContainer }
