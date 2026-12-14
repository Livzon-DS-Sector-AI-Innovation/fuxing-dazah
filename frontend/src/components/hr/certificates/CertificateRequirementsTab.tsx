'use client'

// 应交配置：决定「缺件清单」把谁列进来。六类证件每类选一种适用范围——
// 「全员必交」：每位在职员工都要交；「仅重点岗位」：只要求重点岗位员工交；「不要求」：不计入缺件。
// 后端按「类别 + 适用范围」各存一条，这里在两种范围之间切换时把另一种删掉，存的数据和界面上选的保持一致。
// 右边的「目前未交」取自缺件清单，按当前配置算，改之前就能看到这项影响多少人。

import { useCallback, useEffect, useState } from 'react'
import { App, Button, Empty, Radio, Table, Tooltip } from 'antd'
import type { ColumnsType } from 'antd/es/table'
import { ReloadOutlined } from '@ant-design/icons'
import {
  addCertificateRequirement,
  deleteCertificateRequirement,
  fetchCertificateRequirements,
} from '@/actions/hr'
import {
  CERTIFICATE_CATEGORY_LABELS,
  type CertificateCategory,
  type CertificateRequirement,
  type MissingCertificateItem,
} from '@/types/hr'
import { confirmAsync } from '../labor-contract/confirm'
import { STICKY_HEADER } from '../labor-contract/stickyHeader'
import { countMissingByCategory, groupMissingCertificates } from './missingGroups'
import styles from './certificates.module.css'

/** 一类证件的适用范围。「全员必交」已经包含重点岗位，所以两类都配了时按全员算 */
type Scope = CertificateRequirement['applies_to'] | 'none'

const SCOPE_OPTIONS: { value: Scope; label: string }[] = [
  { value: 'all', label: '全员必交' },
  { value: 'key_position', label: '仅重点岗位' },
  { value: 'none', label: '不要求' },
]

const CATEGORIES = Object.keys(CERTIFICATE_CATEGORY_LABELS) as CertificateCategory[]

interface Props {
  /** 全量缺件清单，用来算「目前未交」 */
  missing: MissingCertificateItem[] | null
  /** 改了配置：缺件清单随之变化，外层重拉 */
  onChanged: () => void
}

export default function CertificateRequirementsTab({ missing, onChanged }: Props) {
  const { message, modal } = App.useApp()
  // null = 还没加载（或加载失败，见 failed）
  const [reqs, setReqs] = useState<CertificateRequirement[] | null>(null)
  const [failed, setFailed] = useState(false)
  // 正在保存的那一类（一次只改一类，保存期间所有单选不可再点）
  const [pending, setPending] = useState(false)
  const [refreshTick, setRefreshTick] = useState(0)

  const fetchReqs = useCallback(async () => {
    const r = await fetchCertificateRequirements()
    return r.data || []
  }, [])

  // 首次进入页签、点刷新 / 重试时加载。setState 全部在 await 之后，不在 effect 里同步触发级联渲染
  useEffect(() => {
    let cancelled = false
    ;(async () => {
      try {
        const rows = await fetchReqs()
        if (cancelled) return
        setReqs(rows)
        setFailed(false)
      } catch {
        if (cancelled) return
        setReqs(null)
        setFailed(true)
      }
    })()
    return () => { cancelled = true }
  }, [fetchReqs, refreshTick])

  /** 事件驱动的刷新（改完配置之后） */
  const load = async () => {
    try {
      setReqs(await fetchReqs())
      setFailed(false)
    } catch {
      setReqs(null)
      setFailed(true)
    }
  }

  const ready = reqs !== null
  const missingCounts = missing ? countMissingByCategory(groupMissingCertificates(missing)) : {}

  const scopeOf = (category: CertificateCategory, rows: CertificateRequirement[]): Scope => {
    if (rows.some((r) => r.category === category && r.applies_to === 'all')) return 'all'
    if (rows.some((r) => r.category === category && r.applies_to === 'key_position')) return 'key_position'
    return 'none'
  }

  /** 改之前确认：单选用鼠标误点、或焦点在这行时按方向键都会直接触发，而这类改动会让缺件清单一下子变很多人 */
  const requestChange = async (category: CertificateCategory, next: Scope) => {
    const current = ready ? scopeOf(category, reqs) : 'none'
    if (!ready || next === current) return
    const label = CERTIFICATE_CATEGORY_LABELS[category]
    const notSubmitted = missingCounts[category] ?? 0
    confirmAsync(modal, {
      title: `把「${label}」改成「${SCOPE_OPTIONS.find((o) => o.value === next)?.label}」？`,
      content: current === 'none'
        ? `改后「${label}」计入应交证件，还没交的人会出现在缺件清单里。`
        : next === 'none'
          ? `按现在的配置，${label}还有 ${notSubmitted} 人没交。改成「不要求」后，这些人不再出现在缺件清单里。`
          : `按现在的配置，${label}还有 ${notSubmitted} 人没交。改后缺件清单按新范围重新计算。`,
      okText: '修改',
      onOk: () => changeScope(category, next),
    })
  }

  /** 改一类的适用范围：先补上要的、再删掉另一种范围，数据与界面始终一致 */
  const changeScope = async (category: CertificateCategory, next: Scope) => {
    setPending(true)
    const rows = reqs ?? []
    try {
      if (next !== 'none' && !rows.some((r) => r.category === category && r.applies_to === next)) {
        await addCertificateRequirement(category, next)
      }
      // 新范围生效之后再去掉别的范围：万一中途失败，只会多要求、不会漏要求
      // （失败即中止：删除已结构化返回，继续删剩下行的意义不大，重试会跳过已删的）
      for (const row of rows) {
        if (row.category === category && row.applies_to !== next) {
          const r = await deleteCertificateRequirement(row.id)
          if (!r.ok) throw new Error(r.error)
        }
      }
      const label = SCOPE_OPTIONS.find((o) => o.value === next)?.label
      message.success(`${CERTIFICATE_CATEGORY_LABELS[category]}已设为${label}`)
      await load()
      onChanged()
    } catch (e) {
      message.error(e instanceof Error ? e.message : '保存失败')
      // 失败后以服务端为准重拉
      void load()
    } finally {
      setPending(false)
    }
  }

  const columns: ColumnsType<CertificateCategory> = [
    {
      title: '证件类别',
      key: 'category',
      width: 180,
      render: (_, category) => <span className={styles.cellMain}>{CERTIFICATE_CATEGORY_LABELS[category]}</span>,
    },
    {
      title: '谁要交',
      key: 'scope',
      render: (_, category) => (
        <Radio.Group
          className={styles.scopeGroup}
          options={SCOPE_OPTIONS}
          value={ready ? scopeOf(category, reqs) : 'none'}
          disabled={!ready || pending}
          onChange={(e) => { void requestChange(category, e.target.value as Scope) }}
          aria-label={`${CERTIFICATE_CATEGORY_LABELS[category]}谁要交`}
        />
      ),
    },
    {
      title: '目前未交',
      key: 'missing',
      width: 140,
      // 按当前配置算；「不要求」的证件不计入缺件
      render: (_, category) => {
        if (!ready || missing === null) return <span className={styles.cellMuted}>—</span>
        if (scopeOf(category, reqs) === 'none') return <span className={styles.cellMuted}>不要求</span>
        const n = missingCounts[category] ?? 0
        return n > 0
          ? <span className={styles.requireCount}>{n} 人</span>
          : <span className={styles.requireDone}>已交齐</span>
      },
    },
  ]

  return (
    <div className="flex flex-col gap-4">
      <div className={styles.toolbar}>
        <p className={styles.toolbarNote}>
          这里决定「缺件清单」把谁列进来：选「全员必交」的证件，每位在职员工都要交；
          选「仅重点岗位」的，只要求重点岗位员工交。右边是按当前配置还差多少人。
        </p>
        <Tooltip title="刷新">
          <Button aria-label="刷新应交配置" icon={<ReloadOutlined />} onClick={() => setRefreshTick((n) => n + 1)} />
        </Tooltip>
      </div>

      <div className={styles.table}>
        <Table<CertificateCategory>
          rowKey={(c) => c}
          size="middle"
          sticky={STICKY_HEADER}
          loading={!ready && !failed}
          columns={columns}
          dataSource={ready ? CATEGORIES : []}
          pagination={false}
          locale={{
            emptyText: ready || failed ? (
              <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="应交配置没有加载出来。">
                <Button onClick={() => setRefreshTick((n) => n + 1)}>重新加载</Button>
              </Empty>
            ) : null,
          }}
        />
      </div>

      <p className={styles.note}>
        重点岗位在员工档案里标记；已离职的人员不计入缺件。改了这里的配置，「缺件清单」马上按新配置算。
      </p>
    </div>
  )
}
