'use client'

import { useState } from 'react'
import { Button, Spin } from 'antd'
import { Document, Page, pdfjs } from 'react-pdf'

// pdf worker 放 public/（本地构建产物，不走外网 CDN）；
// 源文件来自 node_modules 内的 pdfjs-dist（pnpm 严格模式解析不到顶层，升级 react-pdf 时同步拷贝）
pdfjs.GlobalWorkerOptions.workerSrc = '/pdf.worker.min.mjs'

interface Props {
  src: string
  onPageChange: (page: number, totalPages: number) => void
  footerExtra?: React.ReactNode
  footerReadyWhenLastPage?: boolean
}

/** 教材阅读器（react-pdf）：一次渲染当前页、宽度撑满；页码与进度。 */
export function PdfReader({ src, onPageChange, footerExtra, footerReadyWhenLastPage = false }: Props) {
  const [pageNo, setPageNo] = useState(1)
  const [totalPages, setTotalPages] = useState<number | null>(null)

  return (
    <div style={{ background: '#fff', borderRadius: 12, padding: 12 }}>
      <div style={{ minHeight: 320, display: 'flex', justifyContent: 'center', alignItems: 'center' }}>
        <Document
          file={src}
          loading={<Spin />}
          onLoadSuccess={(pdf) => {
            setTotalPages(pdf.numPages)
            onPageChange(1, pdf.numPages)
          }}
          error={<AlertStub />}
        >
          <Page
            pageNumber={pageNo}
            width={Math.min(typeof window === 'undefined' ? 360 : window.innerWidth - 56, 720)}
          />
        </Document>
      </div>
      <div
        style={{
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'space-between',
          gap: 8,
          marginTop: 12,
        }}
      >
        <Button
          style={{ height: 44, minWidth: 88 }}
          disabled={pageNo <= 1}
          onClick={() => {
            const next = pageNo - 1
            setPageNo(next)
            onPageChange(next, totalPages ?? 0)
          }}
        >
          上一页
        </Button>
        <span style={{ color: '#5d5b54', fontSize: 14 }}>
          {pageNo}/{totalPages ?? '…'} 页
          {totalPages !== null && totalPages > 0
            ? ` · 已读 ${Math.round((pageNo / totalPages) * 100)}%`
            : ''}
        </span>
        <Button
          type="primary"
          style={{ height: 44, minWidth: 88 }}
          disabled={totalPages === null || pageNo >= totalPages}
          onClick={() => {
            const next = pageNo + 1
            setPageNo(next)
            onPageChange(next, totalPages ?? 0)
          }}
        >
          下一页
        </Button>
      </div>
      {footerExtra !== undefined && (
        <div style={{ marginTop: 12 }}>
          {footerReadyWhenLastPage && pageNo < (totalPages ?? Infinity) && (
            <div style={{ color: '#787671', fontSize: 12, marginBottom: 4 }}>
              翻到最后一页后才能点「我已读完」
            </div>
          )}
          {footerExtra}
        </div>
      )}
    </div>
  )
}

function AlertStub() {
  return <div style={{ color: '#e03131', padding: 16 }}>教材打不开（文件可能还在处理中）</div>
}
