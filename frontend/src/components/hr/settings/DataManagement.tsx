'use client'

// 系统配置 →「数据管理」：人事各数据表的记录数，清空测试数据 / 选择性清空 / 一键清空。
// 清空是物理删除、不可恢复，生产环境同样生效——所以整块放进红描边的危险操作区，
// 一键清空还要求输入确认词（Popconfirm 点两下就清空全部 HR 数据，误触代价过大）。

import { useEffect, useState } from 'react'
import { DeleteOutlined, ExclamationCircleOutlined, ReloadOutlined } from '@ant-design/icons'
import { Alert, App, Button, Input, Modal, Popconfirm, Table } from 'antd'
import type { TableColumnsType } from 'antd'
import { clearDataTables, clearTestData, fetchDataTables, fetchTestData } from '@/actions/hr'
import SettingsSection from './SettingsSection'
import styles from './settings.module.css'

/** 一键清空的输入确认词 */
const CLEAR_CONFIRM_WORD = '清空'

interface DataTable { table: string; label: string; count: number | string }
interface TestDataTable { table: string; label: string; count: number | string }

const toCount = (value: number | string | undefined) => Number(value) || 0

export default function DataManagement() {
  const { message } = App.useApp()

  const [tables, setTables] = useState<DataTable[]>([])
  const [tablesLoading, setTablesLoading] = useState(true)
  const [testLoading, setTestLoading] = useState(false)
  const [selected, setSelected] = useState<string[]>([])
  const [testData, setTestData] = useState<{ total: number; tables: TestDataTable[] }>({ total: 0, tables: [] })

  const [clearAllOpen, setClearAllOpen] = useState(false)
  const [confirmText, setConfirmText] = useState('')
  const [clearing, setClearing] = useState(false)
  const [clearingSelected, setClearingSelected] = useState(false)
  const [clearingTest, setClearingTest] = useState(false)

  const loadTables = () => {
    setTablesLoading(true)
    fetchDataTables()
      .then(d => setTables((d?.data || []) as DataTable[]))
      .catch((err: Error) => { message.error('加载数据管理列表失败: ' + (err.message || '未知错误')) })
      .finally(() => setTablesLoading(false))
  }

  const loadTestData = () => {
    setTestLoading(true)
    fetchTestData()
      .then(d => setTestData(d?.data || { total: 0, tables: [] }))
      .catch((err: Error) => { message.error('加载测试数据分类失败: ' + (err.message || '未知错误')) })
      .finally(() => setTestLoading(false))
  }

  useEffect(() => {
    // 两个加载函数入口处会同步置 loading（沿用原「数据管理」的写法）
    // eslint-disable-next-line react-hooks/set-state-in-effect
    loadTables()
    loadTestData()
    // 两个函数只依赖 message；进依赖会在 message 实例变化时重复请求
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  const handleClearSelected = async () => {
    if (!selected.length) { message.warning('请选择要清空的表'); return }
    setClearingSelected(true)
    try {
      const d = await clearDataTables(selected)
      message.success(d.message || '已清空')
      setSelected([])
      loadTables()
    } catch (err: unknown) { message.error(err instanceof Error ? err.message : '操作失败') }
    finally { setClearingSelected(false) }
  }
  const handleClearAll = async () => {
    setClearing(true)
    try {
      const d = await clearDataTables(tables.map(t => t.table))
      message.success(d.message || '已清空')
      setClearAllOpen(false)
      setConfirmText('')
      loadTables()
    } catch (err: unknown) { message.error(err instanceof Error ? err.message : '操作失败') }
    finally { setClearing(false) }
  }
  const handleClearTestData = async () => {
    setClearingTest(true)
    try {
      const d = await clearTestData()
      message.success(d.message || '已清空测试数据')
      loadTestData()
      loadTables()
    } catch (err: unknown) { message.error(err instanceof Error ? err.message : '操作失败') }
    finally { setClearingTest(false) }
  }

  const refreshAll = () => { loadTables(); loadTestData() }

  // 一键清空影响面：表数与总行数在确认弹窗里写明
  const totalRows = tables.reduce((s, t) => s + toCount(t.count), 0)

  const columns: TableColumnsType<DataTable> = [
    {
      title: '数据表',
      dataIndex: 'label',
      key: 'label',
      ellipsis: true,
      render: (label: string, record) => (
        <>
          {label}
          <span className={`${styles.tableName} ml-2`}>{record.table}</span>
        </>
      ),
    },
    {
      title: '记录数',
      dataIndex: 'count',
      key: 'count',
      width: 120,
      align: 'right',
      render: (count: number | string) => <span className={styles.countCell}>{toCount(count).toLocaleString('zh-CN')}</span>,
    },
  ]

  return (
    <SettingsSection
      title="数据管理"
      description="查看人事各数据表的记录数，清空测试数据或指定数据表。清空是物理删除，不可恢复，生产环境同样生效。"
      actions={<Button icon={<ReloadOutlined />} onClick={refreshAll} loading={tablesLoading || testLoading}>刷新</Button>}
    >
      <div className={styles.panel}>
        <div className={styles.panelHead}>
          <div className={styles.panelHeadText}>
            <h3 className={styles.panelTitle}>测试数据</h3>
            <p className={styles.panelMeta}>测试过程中实际产生的数据收纳于此（识别规则在后端登记），共 {testData.total} 条。</p>
          </div>
          <Popconfirm
            title="确认清空全部测试数据？"
            okText="清空"
            okButtonProps={{ danger: true }}
            onConfirm={handleClearTestData}
          >
            <Button danger icon={<DeleteOutlined />} loading={clearingTest} disabled={!testData.total}>
              清空测试数据（{testData.total} 条）
            </Button>
          </Popconfirm>
        </div>
        {testData.tables.length > 0 ? (
          <div className={`${styles.tiles} mb-0`}>
            {testData.tables.map(t => (
              <div key={t.table} className={styles.tile}>
                <div className={styles.tileLabel} title={t.label}>{t.label}</div>
                <div className={styles.tileCount}>{toCount(t.count)}</div>
                <div className={styles.tileUnit}>条测试数据</div>
              </div>
            ))}
          </div>
        ) : (
          <div className={`${styles.emptyHint} pt-0`}>当前没有测试数据。</div>
        )}
      </div>

      <div className={`${styles.panel} ${styles.dangerPanel}`}>
        <div className={styles.panelHead}>
          <div className={styles.panelHeadText}>
            <h3 className={`${styles.panelTitle} ${styles.dangerPanelTitle}`}>
              <ExclamationCircleOutlined aria-hidden="true" />
              人事数据表
            </h3>
            <p className={styles.panelMeta}>
              共 {tables.length} 张表、{totalRows.toLocaleString('zh-CN')} 条记录（岗位管理除外）。勾选后可只清空选中的表。
            </p>
          </div>
        </div>

        <div className={styles.dangerToolbar}>
          <span className={styles.dangerSelected}>{selected.length ? `已选 ${selected.length} 张表` : '未勾选'}</span>
          <div className={styles.panelActions}>
            <Button size="small" onClick={() => setSelected(tables.map(t => t.table))} disabled={!tables.length}>全选</Button>
            <Button size="small" onClick={() => setSelected([])} disabled={!selected.length}>取消全选</Button>
          </div>
        </div>

        <Table
          rowKey="table"
          size="small"
          loading={tablesLoading}
          columns={columns}
          dataSource={tables}
          pagination={{ pageSize: 10, hideOnSinglePage: true, size: 'small', showSizeChanger: false }}
          rowSelection={{
            selectedRowKeys: selected,
            onChange: (keys) => setSelected(keys.map(String)),
          }}
          locale={{ emptyText: '没有可管理的数据表' }}
        />

        <div className={styles.dangerActions}>
          <Popconfirm
            title={`确认清空选中的 ${selected.length} 张表？`}
            description="不可恢复！"
            okText="清空"
            okButtonProps={{ danger: true }}
            onConfirm={handleClearSelected}
          >
            <Button danger icon={<DeleteOutlined />} loading={clearingSelected} disabled={!selected.length}>
              清空选中的 {selected.length} 张表
            </Button>
          </Popconfirm>
          <Button danger type="primary" onClick={() => { setConfirmText(''); setClearAllOpen(true) }}>
            一键清空全部
          </Button>
        </div>
      </div>

      <Modal
        title="一键清空全部 HR 数据表"
        open={clearAllOpen}
        onOk={handleClearAll}
        okText="确认清空"
        okButtonProps={{ danger: true, disabled: confirmText !== CLEAR_CONFIRM_WORD }}
        confirmLoading={clearing}
        onCancel={() => { setClearAllOpen(false); setConfirmText('') }}
        destroyOnHidden
      >
        <Alert
          type="error" showIcon style={{ marginBottom: 16 }}
          title="此操作完全不可恢复"
          description={`将清空 ${tables.length} 张表的全部数据（共 ${totalRows} 条记录），生产环境同样生效。`}
        />
        <div className="mb-2 text-[14px]">
          请输入 <b>{CLEAR_CONFIRM_WORD}</b> 以确认：
        </div>
        <Input
          value={confirmText}
          onChange={(e) => setConfirmText(e.target.value)}
          placeholder={`请输入「${CLEAR_CONFIRM_WORD}」`}
          aria-label="输入确认词"
          autoComplete="off"
          onPressEnter={() => { if (confirmText === CLEAR_CONFIRM_WORD && !clearing) void handleClearAll() }}
        />
      </Modal>
    </SettingsSection>
  )
}
