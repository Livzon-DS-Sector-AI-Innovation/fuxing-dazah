'use client'

// 转正资料原件预览抽屉：取回文件后用 blob URL 展示（PDF 走浏览器内置阅读器，图片直接显示）。
// 员工档案「转正资料」页签的「查看」用；文件经后端代理取回（带数据范围校验与审计留痕）。
// 父级按文件 id 用 key 重建本组件：每次只服务一份文件，切换即卸载，blob URL 随之释放。

import { useEffect, useRef, useState } from 'react'
import { App, Button, Drawer, Empty, Spin } from 'antd'
import { DownloadOutlined } from '@ant-design/icons'
import { fetchRegularizationFileContent } from '@/lib/api/hr'
import { downloadBlob } from '@/lib/hr'
import styles from './employee.module.css'

interface Loaded {
  kind: 'pdf' | 'image' | 'other'
  url: string
}

interface Props {
  employeeId: string
  fileId: string
  fileName: string
  contentType: string
  onClose: () => void
}

export default function RegularizationFilePreview({ employeeId, fileId, fileName, contentType, onClose }: Props) {
  const { message } = App.useApp()
  const [loaded, setLoaded] = useState<Loaded | null>(null)
  const [failed, setFailed] = useState(false)
  const blobRef = useRef<Blob | null>(null)
  const urlRef = useRef<string | null>(null)

  // 取回文件并生成 blob URL：setState 全部在 await 之后，不在 effect 里同步触发级联渲染
  useEffect(() => {
    let cancelled = false
    ;(async () => {
      try {
        const blob = await fetchRegularizationFileContent(employeeId, fileId)
        // 响应头没带类型时按行上登记的类型补：iframe / img 靠 MIME 决定怎么渲染
        const typed = blob.type ? blob : new Blob([blob], { type: contentType || 'application/octet-stream' })
        const mime = typed.type || 'application/octet-stream'
        if (cancelled) return
        blobRef.current = typed
        const url = window.URL.createObjectURL(typed)
        urlRef.current = url
        setLoaded({
          kind: mime === 'application/pdf' ? 'pdf' : mime.startsWith('image/') ? 'image' : 'other',
          url,
        })
      } catch (e) {
        if (cancelled) return
        setFailed(true)
        message.error(e instanceof Error ? e.message : '获取原件失败')
      }
    })()
    return () => { cancelled = true }
    // message 刻意不进依赖：App.useApp() 的实例进 effect 依赖会引发重复触发
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [employeeId, fileId, contentType])

  // 卸载时释放 blob URL
  useEffect(() => () => {
    if (urlRef.current) window.URL.revokeObjectURL(urlRef.current)
  }, [])

  const saveAs = () => {
    if (blobRef.current) downloadBlob(blobRef.current, fileName)
  }

  return (
    <Drawer
      open
      onClose={onClose}
      // v6 起 width 已弃用，像素宽度直接走 size
      size={760}
      title={fileName}
      destroyOnHidden
      extra={loaded && <Button icon={<DownloadOutlined />} onClick={saveAs}>另存为</Button>}
    >
      {!loaded && !failed && <div className="py-16 text-center"><Spin /></div>}
      {failed && <Empty description="原件加载失败，请关闭后重试" className="py-16" />}
      {loaded?.kind === 'pdf' && (
        <iframe src={loaded.url} title={`${fileName} 预览`} className={`w-full border-0 ${styles.previewBody}`} />
      )}
      {loaded?.kind === 'image' && (
        // blob URL 预览图，不适用 next/image（无固定尺寸、运行时生成）
        // eslint-disable-next-line @next/next/no-img-element
        <img src={loaded.url} alt={fileName} className="w-full" />
      )}
      {loaded?.kind === 'other' && (
        <Empty description="该文件类型不支持在线预览，请「另存为」后查看" className="py-16" />
      )}
    </Drawer>
  )
}
