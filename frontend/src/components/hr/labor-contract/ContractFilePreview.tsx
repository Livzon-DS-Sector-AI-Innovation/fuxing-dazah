'use client'

// 合同扫描件原件预览抽屉：按版本取回文件后用 blob URL 展示（PDF 走浏览器内置阅读器，图片直接显示）。
// 合同详情抽屉、员工档案「劳动合同」页签里的归档面板「查看」共用；每取回一次后端记一条调阅留痕。

import { useEffect, useRef, useState } from 'react'
import { App, Button, Drawer, Empty, Spin } from 'antd'
import { DownloadOutlined } from '@ant-design/icons'
import { previewContractArchiveFile } from '@/actions/hr'
import { base64ToObjectUrl } from '@/lib/hr/download'
import styles from './laborContract.module.css'

export interface PreviewTarget {
  contractId: string
  versionId: string
  fileName: string
  contentType: string
}

interface Loaded {
  kind: 'pdf' | 'image' | 'other'
  url: string
  name: string
}

/** 最近一次取回的结果；key = 合同:版本，用来判断是不是当前要看的这份 */
type FetchState = { key: string; ok: true; loaded: Loaded } | { key: string; ok: false } | null

const targetKey = (t: PreviewTarget) => `${t.contractId}:${t.versionId}`

export default function ContractFilePreview({ target, onClose }: {
  target: PreviewTarget | null
  onClose: () => void
}) {
  const { message } = App.useApp()
  const [state, setState] = useState<FetchState>(null)
  const urlRef = useRef<string | null>(null)

  const release = () => {
    if (urlRef.current) window.URL.revokeObjectURL(urlRef.current)
    urlRef.current = null
  }

  // 切换要看的文件时取回新文件；blob URL 在换文件 / 卸载时释放
  useEffect(() => {
    if (!target) return
    const key = targetKey(target)
    let cancelled = false
    ;(async () => {
      try {
        const r = await previewContractArchiveFile(target.contractId, target.versionId)
        const mime = target.contentType || 'application/octet-stream'
        const url = base64ToObjectUrl(r.base64, mime)
        if (cancelled) {
          // 已经切到别的文件：这份没人看了，立刻释放
          window.URL.revokeObjectURL(url)
          return
        }
        release()
        urlRef.current = url
        setState({
          key,
          ok: true,
          loaded: {
            kind: mime === 'application/pdf' ? 'pdf' : mime.startsWith('image/') ? 'image' : 'other',
            url,
            name: r.filename || target.fileName,
          },
        })
      } catch (e) {
        if (cancelled) return
        setState({ key, ok: false })
        message.error(e instanceof Error ? e.message : '获取原件失败')
      }
    })()
    return () => { cancelled = true }
    // message 刻意不进依赖：App.useApp() 的实例进 effect 依赖会引发重复触发
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [target])

  useEffect(() => () => release(), [])

  const key = target ? targetKey(target) : null
  const current = state?.ok && key && state.key === key ? state.loaded : null
  const failed = !!key && !!state && !state.ok && state.key === key
  const loading = !!key && !current && !failed

  const close = () => {
    release()
    onClose()
  }

  return (
    <Drawer
      open={!!target}
      onClose={close}
      // v6 起 width 已弃用，像素宽度直接走 size
      size={760}
      title={current?.name ?? target?.fileName ?? '合同扫描件'}
      destroyOnHidden
      extra={current && (
        <Button
          icon={<DownloadOutlined />}
          onClick={() => {
            const a = document.createElement('a')
            a.href = current.url
            a.download = current.name
            a.click()
          }}
        >
          另存为
        </Button>
      )}
    >
      {loading && <div className="py-16 text-center"><Spin /></div>}
      {failed && <Empty description="原件加载失败，请关闭后重试" className="py-16" />}
      {current?.kind === 'pdf' && (
        // 抽屉内容区不是定高容器，h-full 会塌成 iframe 默认的 150px；按视口高度撑满
        <iframe src={current.url} title="合同扫描件预览" className={`w-full border-0 ${styles.previewBody}`} />
      )}
      {current?.kind === 'image' && (
        // blob URL 预览图，不适用 next/image（无固定尺寸、运行时生成）
        // eslint-disable-next-line @next/next/no-img-element
        <img src={current.url} alt={current.name} className="w-full" />
      )}
      {current?.kind === 'other' && (
        <Empty description="该文件类型不支持在线预览，请「另存为」后查看" className="py-16" />
      )}
    </Drawer>
  )
}
