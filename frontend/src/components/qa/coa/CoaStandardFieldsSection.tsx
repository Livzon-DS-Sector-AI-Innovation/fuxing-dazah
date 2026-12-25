'use client'

import { useState } from 'react'
import { App, Button } from 'antd'
import { DownOutlined, EditOutlined, PlusOutlined } from '@ant-design/icons'
import { actionError } from '@/components/qa/deviation/shared'
import { replaceCoaStandardFields, restoreCoaStandardFields } from '@/actions/qa'
import type { CoaProductField } from '@/types/qa'
import { confirmAsync, DANGER_OK_PROPS } from './CoaShared'
import styles from './CoaStandardFieldsSection.module.css'
import {
  CoaBatchFieldsEditor,
  rowsToFieldPayload,
  stripBuiltinFields,
  toFieldRow,
  validateFieldRows,
  type CoaBatchFieldRow,
  type CoaFieldMark,
} from './CoaBatchFieldsEditor'

/** 生效集 vs 产品默认的行级差异：标记（新增/已修改）+ 被移除的默认字段。
 * 内置 3 字段（品名/批号/流水号）恒定存在，不参与差异比对。 */
function diffFields(effective: CoaProductField[], defaults: CoaProductField[]) {
  const eff = stripBuiltinFields(effective)
  const def = stripBuiltinFields(defaults)
  const defMap = new Map(def.map((f) => [f.key, f]))
  const effKeys = new Set(eff.map((f) => f.key))
  const marks: Record<string, CoaFieldMark> = {}
  for (const f of eff) {
    const d = defMap.get(f.key)
    if (!d) {
      marks[f.key] = { text: '新增', color: 'green' }
    } else if (
      d.label_cn !== f.label_cn ||
      (d.label_en ?? '') !== (f.label_en ?? '') ||
      d.field_type !== f.field_type
    ) {
      marks[f.key] = { text: '已修改', color: 'orange' }
    }
  }
  const removed = def.filter((f) => !effKeys.has(f.key))
  return { marks, removed }
}

/**
 * 标准单页的批次信息字段区块：直接展示生效字段集（标准覆盖 ?? 产品默认），
 * 自定义时行级标注与产品默认的差异（新增/已修改/已移除）。
 */
export function CoaStandardFieldsSection({
  standardId,
  fields,
  defaults,
  custom,
  canManage,
  onSaved,
}: {
  standardId: string
  fields: CoaProductField[]
  defaults: CoaProductField[]
  custom: boolean
  canManage: boolean
  onSaved: () => void
}) {
  const { message, modal } = App.useApp()
  const [editing, setEditing] = useState(false)
  // 摘要行（chips）已经说清有哪些字段，明细表默认收起：
  // 展开是看字段键/英文/类型的细节，编辑是另一条路
  const [showTable, setShowTable] = useState(false)
  const [saving, setSaving] = useState(false)

  const handleSave = async (rows: CoaBatchFieldRow[]) => {
    const problem = validateFieldRows(rows)
    if (problem) {
      message.warning(problem)
      return
    }
    setSaving(true)
    try {
      const result = await replaceCoaStandardFields(standardId, rowsToFieldPayload(rows))
      if (!result.success) {
        message.error(actionError(result))
        return
      }
      message.success(`已保存 ${rows.length} 个批次字段（自定义）`)
      setEditing(false)
      onSaved()
    } finally {
      setSaving(false)
    }
  }

  const handleRestore = () => {
    confirmAsync(modal, {
      title: '恢复产品默认？',
      content: '该模板的自定义批次字段将被删除，改用产品默认字段集。',
      okButtonProps: DANGER_OK_PROPS,
      onOk: async () => {
        setSaving(true)
        try {
          const result = await restoreCoaStandardFields(standardId)
          if (!result.success) {
            message.error(actionError(result))
            return
          }
          message.success('已恢复产品默认字段集')
          onSaved()
        } finally {
          setSaving(false)
        }
      },
    })
  }

  const { marks, removed } = diffFields(fields, defaults)
  const added = Object.values(marks).filter((m) => m.text === '新增').length
  const changed = Object.keys(marks).length - added

  return (
    <div>
      {editing ? (
        <FieldsEditBlock
          key={`edit-${fields.length}-${String(custom)}`}
          initialFields={fields}
          saving={saving}
          onCancel={() => setEditing(false)}
          onSave={handleSave}
        />
      ) : (
        <>
          {/* 摘要一行：字段清单用 chips 表达，表格是展开后才看的细节（低频的批次字段
              不该占掉首屏三分之一） */}
          <div className={styles.strip}>
            <div className={styles.chips}>
              <span className={custom ? styles.badgeCustom : styles.badgeDefault}>
                {custom ? '自定义' : '产品默认'}
              </span>
              {fields.map((f) => {
                const mark = custom ? marks[f.key.trim()] : undefined
                return (
                  <span
                    key={f.key}
                    className={styles.chip}
                    title={`${f.label_cn}${f.label_en ? ` · ${f.label_en}` : ''}`}
                  >
                    {f.label_cn}
                    {mark && (
                      // 差异只用一个点表达：颜色之外还有无障碍名，读屏能听到「新增/已修改」
                      <i
                        role="img"
                        className={mark.text === '新增' ? styles.dotAdd : styles.dotEdit}
                        aria-label={mark.text}
                      />
                    )}
                  </span>
                )
              })}
              {custom && (
                <span className={styles.diffNote}>
                  较默认 新增 {added} / 修改 {changed} / 移除 {removed.length}
                </span>
              )}
            </div>
            <div className={styles.stripActions}>
              <Button
                size="small"
                type="text"
                aria-expanded={showTable}
                icon={<DownOutlined className={showTable ? styles.chevronOpen : styles.chevron} />}
                onClick={() => setShowTable((v) => !v)}
              >
                {showTable ? '收起' : '展开'}
              </Button>
              {canManage && (
                <Button size="small" icon={<EditOutlined />} onClick={() => setEditing(true)}>
                  编辑字段
                </Button>
              )}
            </div>
          </div>
          <div
            className={`${styles.collapse} ${showTable ? '' : styles.collapsed}`}
            inert={!showTable}
          >
            <CoaBatchFieldsEditor
              rows={stripBuiltinFields(fields).map(toFieldRow)}
              onChange={() => {}}
              editable={false}
              marks={custom ? marks : undefined}
            />
            {custom && removed.length > 0 && (
              <p className={styles.removed}>
                产品默认还有、该模板未用的字段：
                {removed.map((f) => `${f.label_cn}（${f.key}）`).join('、')}
              </p>
            )}
            {custom && canManage && (
              <div className={styles.restore}>
                <Button size="small" type="text" danger loading={saving} onClick={handleRestore}>
                  恢复产品默认
                </Button>
              </div>
            )}
          </div>
        </>
      )}
    </div>
  )
}



/** 编辑块：条件挂载初始化行集（详情数据变了重开编辑即重置）。 */
function FieldsEditBlock({
  initialFields,
  saving,
  onCancel,
  onSave,
}: {
  initialFields: CoaProductField[]
  saving: boolean
  onCancel: () => void
  onSave: (rows: CoaBatchFieldRow[]) => Promise<void>
}) {
  const [rows, setRows] = useState<CoaBatchFieldRow[]>(() =>
    stripBuiltinFields(initialFields).map(toFieldRow)
  )

  return (
    <>
      <div className={styles.editBar}>
        <Button
          size="small"
          icon={<PlusOutlined />}
          onClick={() => setRows([...rows, toFieldRow({ key: '', label_cn: '', field_type: 'text' })])}
        >
          新增字段
        </Button>
      </div>
      <CoaBatchFieldsEditor rows={rows} onChange={setRows} editable />
      <div className={styles.editActions}>
        <Button onClick={onCancel}>取消</Button>
        <Button type="primary" loading={saving} onClick={() => void onSave(rows)}>
          保存（写自定义）
        </Button>
      </div>
    </>
  )
}
