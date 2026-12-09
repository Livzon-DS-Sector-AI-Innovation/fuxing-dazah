'use client'

// 合同电子档案区：归档状态 + 扫描件版本（当前版 / 历史版）+ 上传换版 + 原件预览下载 + 调阅记录。
// 合同详情抽屉、员工档案「劳动合同」页签共用。
// canManage / canAccessFile 由后端按数据范围下发（HR 全部原件、员工本人仅本人、部门范围
// 只有基本信息），这里只控制入口显隐，把关在后端端点。

import { useEffect, useImperativeHandle, useState, type Ref } from 'react'
import { App, Button, Table, Tooltip } from 'antd'
import type { ColumnsType } from 'antd/es/table'
import { DeleteOutlined, DownloadOutlined, DownOutlined, EyeOutlined, RightOutlined, UploadOutlined } from '@ant-design/icons'
import {
  deleteContractArchiveVersion,
  downloadContractArchiveFile,
  fetchContractAccessLogs,
  fetchContractArchiveVersions,
  uploadContractArchive,
} from '@/actions/hr'
import { downloadBase64File } from '@/lib/hr/download'
import { formatDateTime } from '@/lib/hr/format'
import type { ContractAccessLog, ContractArchiveStatus, ContractArchiveVersion, LaborContract } from '@/types/hr'
import ContractArchiveUploadModal from './ContractArchiveUploadModal'
import ContractFilePreview, { type PreviewTarget } from './ContractFilePreview'
import { ArchiveStatusTag, ToneTag } from './ContractCells'
import styles from './laborContract.module.css'

const SOURCE_LABELS: Record<ContractArchiveVersion['source'], string> = {
  single: '单个上传',
  batch: '批量挂接',
}

/** 后端返回的是带 +00:00 的 UTC 时间串：必须按本地时区格式化，不能直接截取 */
function fmtTime(iso?: string | null): string {
  return iso ? formatDateTime(iso) : '—'
}

function fmtSize(size: number): string {
  if (size > 1024 * 1024) return `${(size / 1024 / 1024).toFixed(1)}MB`
  return `${Math.max(1, Math.round(size / 1024))}KB`
}

export interface ContractArchivePanelHandle {
  /** 打开上传弹窗：详情抽屉「下一步」面板里的按钮直接调，不用滚到这里再点 */
  openUpload: () => void
}

interface Props {
  ref?: Ref<ContractArchivePanelHandle>
  contractId: string
  /** 合同行上的归档快照（决定「上传」还是「换传新版本」与状态标签） */
  archiveStatus?: ContractArchiveStatus
  /** 上传 / 删除版本：仅 HR（后端最终把关） */
  canManage: boolean
  /** 原件预览 / 下载：HR 与员工本人 */
  canAccessFile: boolean
  /** 上传 / 删除后回调（父级刷新合同数据） */
  onChanged?: (contract: LaborContract) => void
}

export default function ContractArchivePanel({
  ref, contractId, archiveStatus, canManage, canAccessFile, onChanged,
}: Props) {
  const { message, modal } = App.useApp()
  const [versions, setVersions] = useState<ContractArchiveVersion[]>([])
  const [loading, setLoading] = useState(true)
  const [logsOpen, setLogsOpen] = useState(false)
  const [uploadOpen, setUploadOpen] = useState(false)
  const [preview, setPreview] = useState<PreviewTarget | null>(null)

  useImperativeHandle(ref, () => ({ openUpload: () => setUploadOpen(true) }), [])

  const archived = archiveStatus === 'archived'
  const current = versions.find((v) => v.is_current)
  // 换传必须写原因（作废 / 重签的保留原版并注明）；首次上传的备注选填
  const replacing = archived && versions.length > 0

  // 版本列表加载（挂载 / 切换合同）：setState 全部在 await 之后，不在 effect 里同步触发级联渲染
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
    modal.confirm({
      title: `删除扫描件 v${v.version_no}？`,
      content: v.is_current
        ? '删除当前版后，最新历史版本自动顶替；没有剩余版本时合同回到「未归档」。'
        : '历史版本删除后不可在页面恢复。',
      okText: '删除',
      okButtonProps: { danger: true },
      onOk: async () => {
        try {
          const r = await deleteContractArchiveVersion(contractId, v.id)
          message.success(r.message || '已删除')
          setVersions(r.data.versions)
          onChanged?.(r.data.contract)
        } catch (e) {
          message.error(e instanceof Error ? e.message : '删除失败')
        }
      },
    })
  }

  // 抽屉宽度有限：文件名一行（自动生成的「工号_姓名_第N次_起止」很长），原因 / 来源 / 时间并到第二行
  const columns: ColumnsType<ContractArchiveVersion> = [
    {
      title: '版本', width: 108,
      render: (_, v) => (
        <span className={styles.cellLine}>
          <span className={styles.cellNum}>v{v.version_no}</span>
          {v.is_current && <ToneTag tone="progress">当前版</ToneTag>}
        </span>
      ),
    },
    {
      title: '文件',
      render: (_, v) => (
        <div className={styles.cellStack}>
          <span className={styles.cellLine}>
            <span className={styles.fileName} title={v.file_name}>{v.file_name}</span>
            <span className={styles.cellCode}>{fmtSize(v.size)}</span>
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
            <Tooltip title="删除当前版后，最新历史版本自动顶替">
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
    <section className={styles.section} aria-label="电子档案">
      <div className={styles.sectionHead}>
        <h3 className={`${styles.sectionTitle} m-0`}>电子档案</h3>
        <ArchiveStatusTag status={archiveStatus} />
        {current && versions.length > 1 && (
          <span className={styles.sectionMeta}>当前 v{current.version_no}，另有 {versions.length - 1} 个历史版本</span>
        )}
        {canManage && (
          <div className={styles.sectionActions}>
            <Button size="small" icon={<UploadOutlined />} onClick={() => setUploadOpen(true)}>
              {archived ? '换传新版本' : '上传扫描件'}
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
        title={replacing ? '换传新版本' : '上传合同扫描件'}
        replacing={replacing}
        onCancel={() => setUploadOpen(false)}
        onSubmit={async (file, remark) => {
          const r = await uploadContractArchive(contractId, file, remark, replacing ? remark : undefined)
          message.success(r.message || '已归档')
          setVersions(r.data.versions)
          setUploadOpen(false)
          onChanged?.(r.data.contract)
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
    { title: '版本', width: 90, render: (_, r) => (r.version_no ? `v${r.version_no}` : '—') },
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
