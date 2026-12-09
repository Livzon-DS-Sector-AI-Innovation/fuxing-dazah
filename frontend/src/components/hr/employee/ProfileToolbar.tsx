'use client'

// 名册工具栏：部门范围 / 关键词 / 状态 +「筛选」浮层，右侧是列设置与刷新。
// 字段级筛选在 columnFilters 的浮层里，不占页面版面。
// 搜索框显示值由本地 state 即时回显——若直接受控于防抖后的查询值，防抖窗口内
// 列表响应回来触发重渲染会把 DOM 值弹回旧值（打字 / 删除吃字）。

import { useState, type ReactNode } from 'react'
import { Button, Input, Select, Tooltip } from 'antd'
import { ReloadOutlined, SearchOutlined } from '@ant-design/icons'
import styles from './employee.module.css'

const STATUS_OPTIONS = [
  { value: '在职', label: '在职' },
  { value: '试用期', label: '试用期' },
  { value: '离职', label: '离职' },
  { value: '待审批', label: '待审批' },
  { value: '病假', label: '病假' },
  { value: '产假', label: '产假' },
  { value: '产假复岗', label: '产假复岗' },
]

interface ProfileToolbarProps {
  keyword: string
  /** 输入中：走防抖写入（300ms），避免逐键请求 */
  onKeywordInput: (val: string) => void
  /** 回车：取消防抖立即提交 */
  onKeywordCommit: (val: string) => void
  status: string
  onStatusChange: (val: string) => void
  department: string
  onDepartmentChange: (val: string) => void
  departmentOptions: { value: string; label: string }[]
  /** 「筛选」浮层 */
  filterControl: ReactNode
  /** 右侧的视图操作：列设置 */
  side: ReactNode
  onRefresh: () => void
}

export default function ProfileToolbar({
  keyword,
  onKeywordInput,
  onKeywordCommit,
  status,
  onStatusChange,
  department,
  onDepartmentChange,
  departmentOptions,
  filterControl,
  side,
  onRefresh,
}: ProfileToolbarProps) {
  // 本地即时回显；外部值变化（回车提交 / 跨页恢复 / 清空）时在渲染期回同步
  // （React 官方 adjust-state-during-render 模式，替代 effect 同步派生 state）
  const [text, setText] = useState(keyword)
  const [prevKeyword, setPrevKeyword] = useState(keyword)
  if (keyword !== prevKeyword) {
    setPrevKeyword(keyword)
    setText(keyword)
  }

  return (
    <>
      {/* 筛选控件收进一个 search 地标，读屏软件可以直接跳到这里 */}
      <search className={styles.searchBar}>
        <Select
          size="small"
          showSearch
          optionFilterProp="label"
          value={department}
          onChange={onDepartmentChange}
          options={departmentOptions}
          style={{ width: 180 }}
          aria-label="部门范围"
          popupMatchSelectWidth={false}
        />
        <Input
          size="small"
          prefix={<SearchOutlined className="text-[var(--color-stone)]" />}
          placeholder="搜索姓名或工号"
          aria-label="搜索姓名或工号"
          value={text}
          style={{ width: 240 }}
          allowClear
          autoComplete="off"
          onChange={(e) => {
            setText(e.target.value)
            onKeywordInput(e.target.value)
          }}
          onPressEnter={(e) => {
            const val = (e.target as HTMLInputElement).value
            setText(val)
            onKeywordCommit(val)
          }}
        />
        <Select
          size="small"
          placeholder="状态"
          aria-label="状态筛选"
          value={status || undefined}
          onChange={(value) => onStatusChange(value || '')}
          allowClear
          style={{ width: 108 }}
          options={STATUS_OPTIONS}
        />
        {filterControl}
      </search>
      <div className={styles.tableCardBarSide}>
        {side}
        <Tooltip title="刷新">
          <Button size="small" aria-label="刷新" icon={<ReloadOutlined />} onClick={onRefresh} />
        </Tooltip>
      </div>
    </>
  )
}
