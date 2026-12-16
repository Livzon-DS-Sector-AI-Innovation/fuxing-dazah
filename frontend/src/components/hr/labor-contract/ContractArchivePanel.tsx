'use client'

// 合同扫描件档案区：归档状态 + 历次归档（当前 / 历史）+ 上传 / 替换 + 原件预览下载 + 调阅记录。
// 合同详情抽屉、员工档案「劳动合同」页签共用。
// canManage / canAccessFile 由后端按数据范围下发（HR 全部原件、员工本人仅本人、部门范围
// 只有基本信息），这里只控制入口显隐，把关在后端端点。

import { useEffect, useState } from 'react'
import { App, Button, Table, Tooltip } from 'antd'
import type { ColumnsType } from 'antd/es/table'
import { DeleteOutlined, DownloadOutlined, DownOutlined, EyeOutlined, RightOutlined, UploadOutlined } from '@ant-design/icons'
import { uploadContractArchive } from '@/lib/api/hr'
import {
  deleteContractArchiveVersion,
  downloadContractArchiveFile,
  fetchContractAccessLogs,
  fetchContractArchiveVersions,
} from '@/actions/hr'
import { downloadBase64File } from '@/lib/hr/download'
import { formatDateTime } from '@/lib/hr/format'
import { formatSize } from '@/lib/hr/contractImport'
import type { ContractAccessLog, ContractArchiveStatus, ContractArchiveVersion, LaborContract } from '@/types/hr'
import ContractArchiveUploadModal from './ContractArchiveUploadModal'
import ContractFilePreview, { type PreviewTarget } from './ContractFilePreview'
import { ArchiveStatusTag, ToneTag } from './ContractCells'
import { confirmAsync } from './confirm'
import styles from './laborContract.module.css'

const SOURCE_LABELS: Record<ContractArchiveVersion['source'], string> = {
  single: '单个上传',
  batch: '批量导入',
}

/** 后端返回的是带 +00:00 的 UTC 时间串：必须按本地时区格式化，不能直接截取 */
function fmtTime(iso?: string | null): string {
  return iso ? formatDateTime(iso) : '—'
}

interface Props {
  contractId: string
  /** 合同行上的归档快照（决定「上传扫描件」还是「替换扫描件」与状态标签） */
  archiveStatus?: ContractArchiveStatus | null
  /** 上传 / 删除归档：仅 HR（后端最终把关） */
  canManage: boolean
  /** 原件预览 / 下载：HR 与员工本人 */
  canAccessFile: boolean
  /** 上传 / 删除后回调（父级刷新合同数据） */
  onChanged?: (contract: LaborContract) => void
}

export default function ContractArchivePanel({
  contractId, archiveStatus, canManage, canAccessFile, onChanged,
}: Props) {
  const { message, modal } = App.useApp()
  const [versions, setVersions] = useState<ContractArchiveVersion[]>([])
  const [loading, setLoading] = useState(true)
  const [logsOpen, setLogsOpen] = useState(false)
  const [uploadOpen, setUploadOpen] = useState(false)
  const [preview, setPreview] = useState<PreviewTarget | null>(null)

  const archived = archiveStatus === 'archived'
  const current = versions.find((v) => v.is_current)
  // 替换必须写原因（作废 / 重签的保留原归档并注明）；首次上传的备注选填
  const replacing = archived && versions.length > 0

  // 归档记录加载（挂载 / 切换合同）：setState 全部在 await 之后，不在 effect 里同步触发级联渲染
  useEffect(() => {
    let cancelled = false
    ;(async () => {
      try {
        const r = await fetchContractArchiveVersions(contractId)
        if (!cancelled) setVersions(r.data || [])
      } catch (e) {
        if (!cancelled) message.error(e instanceof Error ? e.message : '加载扫描件失败')
      } finally {
        if (!cancelled) setLoading(false)
      }
    })()
    return () => { cancelled = true }
    // message 刻意不进依赖：App.useApp() 的实例进 effect 依赖会引发重复触发
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [contractId])

  const handleDownload = async (v: ContractArchiveVersion) => {
    try {
      const r = await downloadContractArchiveFile(contractId, v.id)
      downloadBase64File(r.base64, r.filename || v.file_name)
    } catch (e) {
      message.error(e instanceof Error ? e.message : '下载失败')
    }
  }

  const handleDelete = (v: ContractArchiveVersion) => {
    confirmAsync(modal, {
      title: `删除第 ${v.version_no} 次归档的扫描件？`,
      content: v.is_current
        ? '删除后由最近一次历史归档顶替为当前扫描件；没有剩余时合同回到「未归档」。'
        : '历史归档删除后不可在页面恢复。',
      okText: '删除',
      okButtonProps: { danger: true },
      onOk: async () => {
        const r = await deleteContractArchiveVersion(contractId, v.id)
        if (!r.ok) {
          message.error(r.error)
          return
        }
        message.success(r.data.message || '已删除')
        setVersions(r.data.data.versions)
        onChanged?.(r.data.data.contract)
      },
    })
  }

  // 抽屉宽度有限：文件名一行（自动生成的「工号_姓名_第N次_起止」很长），原因 / 来源 / 时间并到第二行
  const columns: ColumnsType<ContractArchiveVersion> = [
    {
      title: '归档次数', width: 108,
      render: (_, v) => (
        <span className={styles.cellLine}>
          <span className={styles.cellNum}>{v.version_no}</span>
          {v.is_current && <ToneTag tone="progress">当前</ToneTag>}
        </span>
      ),
    },
    {
      title: '文件',
      render: (_, v) => (
        <div className={styles.cellStack}>
          <span className={styles.cellLine}>
            <span className={styles.fileName} title={v.file_name}>{v.file_name}</span>
            <span className={styles.cellCode}>{formatSize(v.size)}</span>
          </span>
          <span className={styles.cellSub}>
            {[v.reason || v.remark || null, SOURCE_LABELS[v.source] ?? v.source, fmtTime(v.uploaded_at)].filter(Boolean).join('；')}
          </span>
        </div>
      ),
    },
    {
      title: '操作', width: 196,
      render: (_, v) => (
        <span className={styles.cellLine}>
          <Button size="small" type="link" className={styles.rowAction} icon={<EyeOutlined />} disabled={!canAccessFile}
            onClick={() => setPreview({ contractId, versionId: v.id, fileName: v.file_name, contentType: v.content_type })}>
            查看
          </Button>
          <Button size="small" type="link" className={styles.rowAction} icon={<DownloadOutlined />} disabled={!canAccessFile}
            onClick={() => void handleDownload(v)}>
            下载
          </Button>
          {canManage && (
            <Tooltip title="删除当前这次后，最近一次历史归档自动顶替">
              <Button size="small" type="link" className={styles.rowAction} danger icon={<DeleteOutlined />}
                onClick={() => handleDelete(v)}>
                删除
              </Button>
            </Tooltip>
          )}
        </span>
      ),
    },
  ]

  return (
    <section className={styles.section} aria-label="合同扫描件">
      <div className={styles.sectionHead}>
        <h3 className={`${styles.sectionTitle} m-0`}>扫描件</h3>
        <ArchiveStatusTag status={archiveStatus} />
        {current && versions.length > 1 && (
          <span className={styles.sectionMeta}>当前为第 {current.version_no} 次归档，另有 {versions.length - 1} 次历史归档</span>
        )}
        {canManage && (
          <div className={styles.sectionActions}>
            <Button size="small" icon={<UploadOutlined />} onClick={() => setUploadOpen(true)}>
              {archived ? '替换扫描件' : '上传扫描件'}
            </Button>
          </div>
        )}
      </div>

      {!archived && (
        <p className={styles.archiveHint}>
          尚未归档：把逐页扫描合并成的一份文件（图片 / PDF）上传到这里。
        </p>
      )}

      <Table<ContractArchiveVersion>
        rowKey="id"
        size="small"
        loading={loading}
        pagination={false}
        columns={columns}
        dataSource={versions}
        locale={{ emptyText: <div className={`py-4 text-center ${styles.cellMuted}`}>暂无扫描件</div> }}
      />

      <button type="button" className={styles.disclosure} aria-expanded={logsOpen}
        onClick={() => setLogsOpen((o) => !o)}>
        {logsOpen ? <DownOutlined /> : <RightOutlined />} 调阅记录
      </button>
      {logsOpen && <AccessLogsTable contractId={contractId} />}

      <ContractArchiveUploadModal
        open={uploadOpen}
        title={replacing ? '替换扫描件' : '上传合同扫描件'}
        replacing={replacing}
        onCancel={() => setUploadOpen(false)}
        onSubmit={async (file, remark) => {
          // fetchHrUpload 失败只 throw：这里不接住的话弹窗像「点了没反应」，用户会反复重传
          try {
            const r = await uploadContractArchive(contractId, file, remark, replacing ? remark : undefined)
            message.success(r.message || '已归档')
            setVersions(r.data.versions)
            setUploadOpen(false)
            onChanged?.(r.data.contract)
          } catch (err) {
            message.error(err instanceof Error ? err.message : '上传归档失败')
          }
        }}
      />

      <ContractFilePreview target={preview} onClose={() => setPreview(null)} />
    </section>
  )
}

/** 某份合同的调阅 / 下载记录（展开时才加载） */
function AccessLogsTable({ contractId }: { contractId: string }) {
  const { message } = App.useApp()
  const [rows, setRows] = useState<ContractAccessLog[]>([])
  const [loading, setLoading] = useState(true)

  useEffect(() => {
    let cancelled = false
    ;(async () => {
      try {
        const r = await fetchContractAccessLogs(contractId, { page_size: 50 })
        if (!cancelled) setRows(r.data || [])
      } catch (e) {
        if (!cancelled) message.error(e instanceof Error ? e.message : '加载调阅记录失败')
      } finally {
        if (!cancelled) setLoading(false)
      }
    })()
    return () => { cancelled = true }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [contractId])

  const columns: ColumnsType<ContractAccessLog> = [
    { title: '调阅人', dataIndex: 'viewer_name', width: 140 },
    {
      title: '动作', width: 110,
      render: (_, r) => <ToneTag tone={r.action === 'download' ? 'progress' : 'neutral'}>{r.action_label}</ToneTag>,
    },
    { title: '归档次数', width: 90, render: (_, r) => (r.version_no ? r.version_no : '—') },
    { title: '时间', dataIndex: 'created_at', render: fmtTime },
  ]

  return (
    <Table<ContractAccessLog>
      rowKey="id"
      size="small"
      loading={loading}
      pagination={false}
      columns={columns}
      dataSource={rows}
      locale={{ emptyText: <div className={`py-4 text-center ${styles.cellMuted}`}>暂无调阅记录</div> }}
    />
  )
}
