'use client'

import { useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { App, Button, Spin } from 'antd'
import { PlusOutlined } from '@ant-design/icons'
import { fetchQaVersionStructured, updateQaVersionStructured } from '@/lib/api/qa'
import {
  newSpecRow,
  readOnlySpecRows,
  rowsToSpecItems,
  specInfoOf,
  specStructureOf,
  toSpecRows,
  validateSpecRows,
  type QaSpecInfo,
  type QaSpecItemRow,
} from './QaSpecModel'
import { QaSpecInfoFacts, QaSpecInfoInputs } from './QaSpecInfo'
import { QaSpecItemsTable } from './QaSpecItemsTable'
import workspaceStyles from './QaWorkspace.module.css'
import styles from './QaStructuredData.module.css'

/**
 * 版本详情里的结构化数据（目前只有质量标准）：文件与产品信息 + 检验项目表。
 * 整份数据单独一个接口取（版本列表只带类型），登记 / 现行版本且有权时可在原位编辑。
 */
export function QaStructuredDataPanel({
  versionId,
  canEdit,
  onSaved,
}: {
  versionId: string
  /** 有没有版本维护权限；能不能改还要看服务端给的 editable */
  canEdit: boolean
  onSaved: () => void
}) {
  const { message } = App.useApp()
  const queryClient = useQueryClient()
  const query = useQuery({
    queryKey: ['qa', 'version-structured', versionId],
    queryFn: () => fetchQaVersionStructured(versionId),
  })
  const [rows, setRows] = useState<QaSpecItemRow[]>([])
  // 新增的行：挂载时聚焦它的项目名，浏览器会把这行滚进可视区（表在抽屉里可能很长）
  const [focusRowKey, setFocusRowKey] = useState<string | null>(null)
  // 非空 = 编辑中（连同 rows 一起在点「编辑」时按当前数据初始化）
  const [info, setInfo] = useState<QaSpecInfo | null>(null)
  const [saving, setSaving] = useState(false)

  if (query.isLoading) return <div className={styles.loading}><Spin size="small" /></div>
  if (query.isError || !query.data) {
    return <p className={styles.remark}>结构化数据加载失败，刷新页面重试</p>
  }
  const structure = query.data.data
  if (!structure) return null
  const editable = query.data.editable && canEdit

  const startEdit = () => {
    setRows(toSpecRows(structure.items))
    setInfo(specInfoOf(structure))
  }

  const cancel = () => {
    setInfo(null)
    setFocusRowKey(null)
  }

  const addRow = () => {
    const row = newSpecRow()
    setRows((current) => [...current, row])
    setFocusRowKey(row.key)
  }

  const save = async () => {
    if (!info) return
    const problem = validateSpecRows(rows)
    if (problem) {
      message.warning(problem)
      return
    }
    setSaving(true)
    try {
      await updateQaVersionStructured(
        versionId,
        specStructureOf(
          info,
          {
            document_no: structure.file.document_no ?? '',
            document_no_full: structure.file.document_no_full,
            version_label: structure.file.version ?? '',
            title: structure.file.title ?? '',
          },
          rowsToSpecItems(rows),
          structure.meta,
        ),
      )
      message.success('结构化数据已保存')
      setInfo(null)
      setFocusRowKey(null)
      await queryClient.invalidateQueries({ queryKey: ['qa', 'version-structured', versionId] })
      onSaved()
    } catch (error) {
      message.error(error instanceof Error ? error.message : '保存失败')
    } finally {
      setSaving(false)
    }
  }

  return (
    <section>
      <div className={workspaceStyles.blockHead}>
        <span className={workspaceStyles.blockLabel}>结构化数据 · 质量标准</span>
        <span className={workspaceStyles.blockActions}>
          {info ? (
            <>
              <Button size="small" icon={<PlusOutlined />} disabled={saving} onClick={addRow}>新增项目</Button>
              <Button size="small" disabled={saving} onClick={cancel}>取消</Button>
              <Button size="small" type="primary" loading={saving} onClick={() => { void save() }}>保存</Button>
            </>
          ) : editable ? <Button size="small" onClick={startEdit}>编辑</Button> : null}
        </span>
      </div>

      {info
        ? <QaSpecInfoInputs value={info} onChange={setInfo} disabled={saving} />
        : <QaSpecInfoFacts info={specInfoOf(structure)} />}

      <div className={styles.tableWrap}>
        <QaSpecItemsTable
          rows={info ? rows : readOnlySpecRows(structure.items)}
          onChange={setRows}
          editable={info !== null}
          scrollY={false}
          // 文件详情抽屉只有 720px，编辑态按它的宽度排，不出横向滚动条
          scrollX={640}
          focusRowKey={focusRowKey}
        />
      </div>

      {!info && structure.file.title_en && (
        <p className={styles.remark}>{structure.file.title_en}</p>
      )}
      {!info && structure.file.remark && (
        <p className={styles.remark}>备注：{structure.file.remark}</p>
      )}
    </section>
  )
}
