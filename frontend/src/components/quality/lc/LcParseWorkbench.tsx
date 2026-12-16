'use client'

import { Suspense, useState } from 'react'
import { useRouter, useSearchParams } from 'next/navigation'
import Link from 'next/link'
import { Button, Divider, Empty, Skeleton, Space, Table, Tabs, Tag, Typography } from 'antd'
import { FileTextOutlined, HistoryOutlined } from '@ant-design/icons'
import { useHasPermission } from '@/hooks/quality'
import type { UploadLcResponse } from '@/types/quality'
import LcUploader from './LcUploader'
import LcReportView from './LcReportView'
import LcHistoryList from './LcHistoryList'
import { PeakResultsPanel } from './PeakResultsPanel'
import { LcConfirmModal } from './LcConfirmModal'

/** 液相解析工作台：「液相解析」上传计算表并确认归入任务，「峰结果汇总」把 Empower PDF 的峰表汇成 RRT / % 面积表，「检验历史」查看解析留痕。 */
export function LcParseWorkbench() {
  const canUpload = useHasPermission('quality:lc:upload')
  const [result, setResult] = useState<UploadLcResponse | null>(null)
  const [confirmOpen, setConfirmOpen] = useState(false)
  // Tab 以 URL ?tab= 为准（任务详情「液相解析记录」深链直达检验历史）
  const searchParams = useSearchParams()
  const tab = searchParams.get('tab')
  const activeTab = tab === 'history' || tab === 'peaks' ? tab : 'parse'
  const router = useRouter()

  const switchTab = (key: string) => {
    router.replace(key === 'parse' ? '/quality' : `/quality?tab=${key}`)
  }

  const onUploadResult = (r: UploadLcResponse) => {
    setResult(r)
    // 解析到了同批号任务的项目才会弹确认框
    setConfirmOpen(!!(r.task_link?.task_id && r.task_link.items?.length))
  }

  const taskId = result?.task_link?.task_id
  const taskLink = taskId ? `/quality/task/${taskId}` : '/quality/task'
  const closeConfirm = () => {
    setConfirmOpen(false)
    router.push(taskLink)
  }

  return (
    <div>
      <LcConfirmModal
        key={result?.record_id ?? 'none'}
        open={confirmOpen}
        taskId={taskId ?? ''}
        initialItems={(result?.task_link?.items ?? []).map((it) => ({
          result_id: it.result_id, item_name: it.item_name,
          result_value: it.result_value, is_pass: it.is_pass,
          draft: it.result_value, edited: false, done: false,
        }))}
        onClose={closeConfirm}
        onDone={closeConfirm}
      />
      <Tabs
        activeKey={activeTab}
        onChange={switchTab}
        items={[
          {
            key: 'parse',
            label: '液相解析',
            children: (
              <>
                {canUpload ? (
                  <LcUploader onResult={onUploadResult} />
                ) : (
                  <Typography.Paragraph type="secondary">没有上传液相计算表的权限</Typography.Paragraph>
                )}

                {result && result.record_id && (
                  <Space style={{ marginTop: 12 }}>
                    {taskId ? (
                      <Link href={taskLink}>
                        <Button type="primary" icon={<FileTextOutlined />}>
                          去任务确认归入（已自动填入待确认）
                        </Button>
                      </Link>
                    ) : (
                      <Link href={taskLink}>
                        <Button type="primary" icon={<FileTextOutlined />}>
                          去检验填报建任务归入
                        </Button>
                      </Link>
                    )}
                    <Button icon={<HistoryOutlined />} onClick={() => switchTab('history')}>历史记录</Button>
                  </Space>
                )}
                {result && result.record_id && !taskId && (
                  <Typography.Paragraph type="secondary" style={{ marginTop: 8 }}>
                    未找到同批号任务：建任务后重新上传计算表（或在任务详情上传）即可自动归入；报告单在任务填报完成并复核通过后生成。
                  </Typography.Paragraph>
                )}

                {result && (
                  <>
                    <Divider />
                    {result.components ? (
                      <div>
                        <Typography.Paragraph strong>解析组分结果（模板配置驱动）</Typography.Paragraph>
                        <Table
                          rowKey="name"
                          size="small"
                          pagination={false}
                          dataSource={result.components}
                          columns={[
                            { title: '组分', dataIndex: 'name', key: 'name' },
                            {
                              title: '报告值', dataIndex: 'report_value', key: 'report_value',
                              render: (v: number | null) => v != null ? `${v}%` : <Tag color="orange">未检出/未填</Tag>,
                            },
                          ]}
                        />
                      </div>
                    ) : (
                      <LcReportView report={result.report} />
                    )}
                  </>
                )}

                {!result && (
                  <div style={{ marginTop: 48, textAlign: 'center' }}>
                    <Empty description="请上传液相计算表 Excel 文件开始解析" />
                  </div>
                )}
              </>
            ),
          },
          {
            key: 'peaks',
            label: '峰结果汇总',
            children: <PeakResultsPanel />,
          },
          {
            key: 'history',
            label: '检验历史',
            children: (
              <Suspense fallback={<Skeleton active paragraph={{ rows: 6 }} />}>
                <LcHistoryList />
              </Suspense>
            ),
          },
        ]}
      />
    </div>
  )
}

