'use client'

import { useEffect, useRef, useState } from 'react'
import { App, Button, Card, Col, Row, Select, Spin } from 'antd'
import { DownloadOutlined, PrinterOutlined, SolutionOutlined, IdcardOutlined } from '@ant-design/icons'
import { downloadRoster, downloadTrainingRegistration, downloadTrainingRegistrationOfPerson } from '@/actions/hr'
import { downloadBase64File } from '@/lib/hr'
import { useDebouncedCallback } from '@/hooks/hr'
import { Department } from '@/types/hr'
import PageHeader from './PageHeader'
import { PageGuideButton } from './shared/PageGuideButton'

interface PrintingClientProps {
  initialDepartments: Department[]
}

interface PrintableDocument {
  key: string
  title: string
  desc: string
  icon: React.ReactNode
  download: (department?: string) => Promise<void>
  /** 传了就在卡片上多一行「搜一个人下载」：按工号只下载这个人 */
  downloadPerson?: (employeeNumber: string) => Promise<void>
}

/** 搜人下拉一次最多带的人数；匹配的人更多时下拉底部提示输入更完整的姓名或工号 */
const PERSON_SEARCH_LIMIT = 20

interface PersonOption {
  value: string
  label: React.ReactNode
}

/** 搜人状态：keyword 是当前搜索词（没结果时据此区分「还没搜」和「没搜到」）；
 *  overflow 在匹配人数超出下拉一次能放的条数时带出来，下拉底部据此提示 */
interface PersonSearch {
  keyword: string
  options: PersonOption[]
  searching: boolean
  overflow: { matched: number } | null
}

const EMPTY_PERSON_SEARCH: PersonSearch = { keyword: '', options: [], searching: false, overflow: null }

const documents: PrintableDocument[] = [
  {
    key: 'roster',
    title: '员工花名册',
    desc: '人员与体现部门取自培训人员名单，按部门下载（Word），不选部门时下载全部',
    icon: <SolutionOutlined className="text-2xl text-[var(--color-primary)]" />,
    download: async (department?: string) => {
      const r = await downloadRoster(department)
      downloadBase64File(r.base64, r.filename)
    },
  },
  {
    key: 'training-registration',
    title: '个人培训登记表',
    desc: '人员与体现部门取自培训人员名单：可以按部门整包下载（每人一页），也可以搜姓名 / 工号只下载一个人',
    icon: <IdcardOutlined className="text-2xl text-[var(--color-primary)]" />,
    download: async (department?: string) => {
      const r = await downloadTrainingRegistration(department)
      downloadBase64File(r.base64, r.filename)
    },
    downloadPerson: async (employeeNumber: string) => {
      const r = await downloadTrainingRegistrationOfPerson(employeeNumber)
      downloadBase64File(r.base64, r.filename)
    },
  },
  {
    key: 'exam-paper',
    title: '笔试试卷',
    desc: '已保存的AI生成/手工组卷考卷，选择后下载Word打印',
    icon: <PrinterOutlined className="text-2xl text-[var(--color-primary)]" />,
    download: async (paperId?: string) => {
      if (!paperId) return
      const { downloadExamPaper } = await import('@/actions/hr')
      const r = await downloadExamPaper(paperId)
      downloadBase64File(r.base64, r.filename)
    },
  },
]

export default function PrintingClient({ initialDepartments }: PrintingClientProps) {
  const { message } = App.useApp()
  const [selectedDepts, setSelectedDepts] = useState<Record<string, string | undefined>>({})
  // 各卡片「搜一个人」选中的工号（key 与 documents 的 key 对应）
  const [selectedPeople, setSelectedPeople] = useState<Record<string, string | undefined>>({})
  const [downloading, setDownloading] = useState<string | null>(null)
  const [examPapers, setExamPapers] = useState<{ value: string; label: string }[]>([])
  const [papersLoading, setPapersLoading] = useState(false)
  const [personSearch, setPersonSearch] = useState<PersonSearch>(EMPTY_PERSON_SEARCH)
  const peopleSearchSeq = useRef(0)

  // 部门选项 = 培训人员名单上的体现部门：花名册 / 个人培训登记表都按名单的体现部门取人
  const [departments, setDepartments] = useState<string[]>(initialDepartments.map((d) => d.name))
  useEffect(() => {
    if (initialDepartments.length === 0) {
      import('@/actions/hr').then(({ fetchTrainingRosterDepartments }) => {
        fetchTrainingRosterDepartments()
          .then(res => setDepartments((res.data || []).map((d) => d.department)))
          .catch(() => {})
      })
    }
  }, [])

  const deptOptions = departments.map((name) => ({ value: name, label: name }))

  const loadExamPapers = async () => {
    if (examPapers.length > 0) return
    setPapersLoading(true)
    try {
      const { fetchExamPapers } = await import('@/actions/hr')
      const res = await fetchExamPapers({ page_size: 200 })
      setExamPapers((res.data || []).map((p: any) => ({
        value: p.id,
        label: `${p.subject}（${p.training_date || '无日期'} · ${p.choice_count + p.true_false_count + p.multi_choice_count + p.fill_blank_count}题）`,
      })))
    } catch (err) {
      // 报错时提示出来，别让下拉静默空着让人以为试卷没保存
      message.error(err instanceof Error ? err.message : '获取考卷列表失败')
    } finally { setPapersLoading(false) }
  }

  // 搜人读培训人员名单：按姓名 / 工号模糊匹配，数据范围由后端收敛；离职的人不出登记表，下拉里不列。
  // 防抖 + 请求序号守卫：慢响应晚归不覆盖新结果，清空搜索词后晚归的响应也丢弃
  const fetchPeople = async (keyword: string, seq: number) => {
    try {
      const { fetchTrainingRoster } = await import('@/actions/hr')
      const res = await fetchTrainingRoster({ keyword, page_size: PERSON_SEARCH_LIMIT })
      if (seq !== peopleSearchSeq.current) return
      const rows = res.data || []
      const matched = res.meta?.total ?? rows.length
      const options: PersonOption[] = rows
        .filter((p) => p.status !== '离职')
        .map((p) => ({
          value: p.employee_number,
          label: (
            // 姓名和工号不截断（选中后靠它们确认是谁），放不下的只截部门
            <span className="flex items-baseline gap-2">
              <span className="shrink-0">{p.name}</span>
              <span className="shrink-0 text-xs text-[var(--color-steel)]">{p.employee_number}</span>
              <span className="min-w-0 truncate text-xs text-[var(--color-steel)]">{p.department}</span>
            </span>
          ),
        }))
      setPersonSearch({
        keyword,
        options,
        searching: false,
        // 下拉一次只放得下 PERSON_SEARCH_LIMIT 个人：匹配的更多时在底部提示
        overflow: matched > rows.length ? { matched } : null,
      })
    } catch {
      if (seq === peopleSearchSeq.current) {
        setPersonSearch({ keyword, options: [], searching: false, overflow: null })
      }
    }
  }
  const { run: debouncedFetchPeople } = useDebouncedCallback(fetchPeople, 300)

  const handlePeopleSearch = (value: string) => {
    const keyword = value.trim()
    const seq = ++peopleSearchSeq.current
    if (!keyword) {
      setPersonSearch(EMPTY_PERSON_SEARCH)
      return
    }
    // 新搜索一开始就清掉上一次的结果：不然新结果回来之前，下拉里挂着的是旧关键字的匹配
    setPersonSearch({ keyword, options: [], searching: true, overflow: null })
    debouncedFetchPeople(keyword, seq)
  }

  // buttonKey 区分同一张卡片上的几个下载按钮，各自转圈；并发下载时只清掉自己那个的加载态
  const handleDownload = async (doc: PrintableDocument, buttonKey: string, run: () => Promise<void>) => {
    setDownloading(buttonKey)
    try {
      await run()
      message.success(`${doc.title}下载成功`)
    } catch (err: any) {
      message.error(err.message || `${doc.title}下载失败`)
    } finally {
      setDownloading((current) => (current === buttonKey ? null : current))
    }
  }

  const handleDownloadPerson = (doc: PrintableDocument) => {
    const employeeNumber = selectedPeople[doc.key]
    const downloadPerson = doc.downloadPerson
    if (!employeeNumber || !downloadPerson) return
    void handleDownload(doc, `${doc.key}:person`, () => downloadPerson(employeeNumber))
  }

  return (
    <div className="space-y-6">
      <PageHeader title="资料下载" description="按部门或按个人生成并下载培训资料文档" actions={<PageGuideButton />} />

      <Row gutter={[16, 16]}>
        {documents.map((doc) => (
          <Col xs={24} sm={12} lg={8} key={doc.key}>
            <Card className="h-full">
              <div className="flex items-start gap-4">
                <div className="mt-1">{doc.icon}</div>
                <div className="flex-1">
                  <h3 className="text-[16px] font-semibold text-[var(--color-charcoal)] mb-1">
                    {doc.title}
                  </h3>
                  <p className="text-[14px] text-[var(--color-steel)] leading-relaxed mb-4">
                    {doc.desc}
                  </p>
                  <div className="space-y-2">
                    {doc.key === 'exam-paper' ? (
                      <div className="flex items-center gap-2">
                        <Select
                          placeholder="选择考卷"
                          allowClear
                          style={{ flex: 1, minWidth: 0 }}
                          options={examPapers}
                          loading={papersLoading}
                          value={selectedDepts[doc.key]}
                          onChange={(v) => setSelectedDepts((prev) => ({ ...prev, [doc.key]: v }))}
                          onOpenChange={(open) => { if (open) loadExamPapers() }}
                        />
                        <Button
                          type="primary"
                          icon={<DownloadOutlined />}
                          loading={downloading === `${doc.key}:paper`}
                          disabled={!selectedDepts[doc.key]}
                          onClick={() => handleDownload(doc, `${doc.key}:paper`, () => doc.download(selectedDepts[doc.key]))}
                        >
                          下载
                        </Button>
                      </div>
                    ) : (
                      <>
                        <div className="flex items-center gap-2">
                          <Select
                            placeholder="选择部门"
                            allowClear
                            style={{ flex: 1, minWidth: 0 }}
                            options={deptOptions}
                            value={selectedDepts[doc.key]}
                            onChange={(v) => setSelectedDepts((prev) => ({ ...prev, [doc.key]: v }))}
                          />
                          <Button
                            type="primary"
                            icon={<DownloadOutlined />}
                            loading={downloading === `${doc.key}:dept`}
                            onClick={() => handleDownload(doc, `${doc.key}:dept`, () => doc.download(selectedDepts[doc.key]))}
                          >
                            下载
                          </Button>
                        </div>
                        {doc.downloadPerson && (
                          <div className="flex items-center gap-2">
                            <Select
                              showSearch
                              allowClear
                              placeholder="搜索姓名 / 工号"
                              filterOption={false}
                              onSearch={handlePeopleSearch}
                              style={{ flex: 1, minWidth: 0 }}
                              options={personSearch.options}
                              value={selectedPeople[doc.key]}
                              onChange={(v) => setSelectedPeople((prev) => ({ ...prev, [doc.key]: v }))}
                              notFoundContent={
                                personSearch.searching ? <Spin size="small" /> : (
                                  personSearch.keyword ? '没有找到匹配的在职人员' : '输入姓名或工号搜索'
                                )
                              }
                              popupRender={(menu) => (
                                <>
                                  {menu}
                                  {personSearch.overflow && (
                                    <div className="border-t border-[var(--color-hairline)] px-3 py-1.5 text-xs leading-5 text-[var(--color-steel)]">
                                      <div>匹配到 {personSearch.overflow.matched} 人，只列出了一部分</div>
                                      <div>请输入更完整的姓名或工号</div>
                                    </div>
                                  )}
                                </>
                              )}
                            />
                            <Button
                              type="primary"
                              icon={<DownloadOutlined />}
                              loading={downloading === `${doc.key}:person`}
                              disabled={!selectedPeople[doc.key]}
                              onClick={() => handleDownloadPerson(doc)}
                            >
                              下载
                            </Button>
                          </div>
                        )}
                      </>
                    )}
                  </div>
                </div>
              </div>
            </Card>
          </Col>
        ))}
      </Row>
    </div>
  )
}
