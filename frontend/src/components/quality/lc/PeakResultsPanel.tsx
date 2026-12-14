'use client'

import { useMemo, useRef, useState } from 'react'
import { Alert, App, Button, Card, Empty, Input, InputNumber, Space, Table, Tag, Tooltip, Typography, Upload } from 'antd'
import type { TableColumnsType, UploadFile } from 'antd'
import { DownloadOutlined, FilePdfOutlined, QuestionCircleOutlined, ReloadOutlined } from '@ant-design/icons'
import dayjs from 'dayjs'
import { exportPeakResults, parsePeakResults } from '@/lib/api/quality'
import { useHasPermission } from '@/hooks/quality'
import type { PeakResultPeak, PeakResultSample, PeakResultsResponse, PeakResultsSettings, PeakSummaryRow } from '@/types/quality'
import { unwrap, getErrMsg, downloadBlob } from '@/lib/quality'

const { Dragger } = Upload
const { Text } = Typography

const DEFAULT_SETTINGS: PeakResultsSettings = { mainName: '万古霉素B, Vancomycin B', rrtDigits: 2, rrtTolerance: 0.03 }
// 与后端 _peak_results.py 的上限保持一致
const MAX_FILES = 50
const MAX_FILE_BYTES = 20 * 1024 * 1024
const MAX_RRT_TOLERANCE = 0.5
const CATEGORY_COLOR: Record<PeakResultPeak['category'], string> = {
  '主峰': 'purple',
  '已命名峰': 'blue',
  '未命名峰': 'default',
}

function fileKey(f: File): string {
  return `${f.name}:${f.size}:${f.lastModified}`
}

function buildForm(files: File[], settings: PeakResultsSettings): FormData {
  const form = new FormData()
  for (const f of files) form.append('files', f)
  form.append('main_name', settings.mainName.trim())
  form.append('rrt_digits', String(settings.rrtDigits))
  form.append('rrt_tolerance', String(settings.rrtTolerance))
  return form
}

/** 两个设置对象是否等价：用来判断结果是不是按当前设置算的（主峰名称前后空格不算差异）。 */
function sameSettings(a: PeakResultsSettings, b: PeakResultsSettings): boolean {
  return a.mainName.trim() === b.mainName.trim() && a.rrtDigits === b.rrtDigits && a.rrtTolerance === b.rrtTolerance
}

/** 按报告里的位数显示；报告里为空的格子显示成「—」，不补 0。 */
function fixed(v: number | null | undefined, digits: number): string {
  return v == null ? '—' : v.toFixed(digits)
}

function amount(v: number | null): string {
  return v == null ? '—' : v.toLocaleString('en-US')
}

function collectedText(s: PeakResultSample): string {
  return s.collected_at ? s.collected_at.replace('T', ' ') : (s.collected_raw ?? '—')
}

function sampleKey(s: PeakResultSample): string {
  return `${s.filename}|${s.label}|${s.pages.join('-')}`
}

/** 汇总表的一个格子：% 面积按位数显示；没有值显示「/」；一批里有两个峰落在同一行时，后端给的是用「、」连起来的文本。 */
function SummaryCell({ value, digits }: { value: PeakSummaryRow['cells'][number]; digits: number }) {
  if (value == null) return <Text type="secondary">/</Text>
  if (typeof value === 'string') {
    return (
      <Tooltip title="这一批有两个峰落在同一行（RRT 小数位太少、取整后相同），几个值用「、」隔开">
        <Text type="warning">{value}</Text>
      </Tooltip>
    )
  }
  return <>{value.toFixed(digits)}</>
}

/**
 * 「峰结果汇总」页签：Empower 导出的 PDF 峰表 → RRT / % 面积，多份文件汇成一张「峰 × 批号」的汇总表并导出 Excel。
 * 只解析、不落库；加文件即解析，改了主峰、小数位或 RRT 容差后要点「重新解析」，导出永远和表里显示的一致。
 */
export function PeakResultsPanel() {
  const canUpload = useHasPermission('quality:lc:upload')
  const { message } = App.useApp()
  // 真正送去解析的文件，和给上传控件显示的列表分开存：UploadFile 要求的 originFileObj 类型比 File 多一个 uid
  const [files, setFiles] = useState<File[]>([])
  const [fileList, setFileList] = useState<UploadFile[]>([])
  const [settings, setSettings] = useState<PeakResultsSettings>(DEFAULT_SETTINGS)
  const [result, setResult] = useState<PeakResultsResponse | null>(null)
  // 当前结果是按哪套设置算的——设置改了但还没重新解析时，结果算过期，不给导出
  const [parsedSettings, setParsedSettings] = useState<PeakResultsSettings>(DEFAULT_SETTINGS)
  const [busy, setBusy] = useState<'parse' | 'export' | null>(null)
  const [selectedIndex, setSelectedIndex] = useState(0)
  const [parseError, setParseError] = useState<string | null>(null)

  const samples = useMemo(() => result?.samples ?? [], [result])
  const selected = samples[Math.min(selectedIndex, samples.length - 1)] ?? null
  const stale = result !== null && !sameSettings(settings, parsedSettings)
  const canExport = result !== null && samples.length > 0 && !stale && busy === null
  const settingsReady = settings.mainName.trim().length > 0

  // 样品靠批号识别；来源文件名不过是把一批样品名连起来念一遍，这里不再展示（只有解析失败的文件才点名文件）
  const sampleColumns: TableColumnsType<PeakResultSample> = [
    { title: '样品名称', dataIndex: 'label', width: 240 },
    { title: '采集时间', key: 'collected', width: 170, render: (_, s) => collectedText(s) },
    { title: '页码', key: 'pages', width: 80, render: (_, s) => s.pages.join('、') },
    { title: '峰数', dataIndex: 'peak_count', width: 70, align: 'right' },
    { title: '主峰', key: 'main', width: 170, render: (_, s) => `${s.main_name} ${fixed(s.main_rt, s.rt_decimals)}` },
    {
      title: '状态', dataIndex: 'status', width: 90,
      render: (v: PeakResultSample['status']) => (v === 'OK' ? <Tag color="success">OK</Tag> : <Tag color="warning">警告</Tag>),
    },
  ]

  // 汇总表：行是峰、列是批号（每个样品一列），和导出的 Excel 是同一张表
  const summaryColumns = useMemo<TableColumnsType<PeakSummaryRow>>(() => {
    if (!result) return []
    const digits = result.pct_decimals
    return [
      {
        title: 'RRT（名称）',
        dataIndex: 'label',
        key: 'label',
        fixed: 'left',
        width: 220,
        // 同一个峰在报告里有几种写法（impurity L / Impurity L）时并成了一行，行名用的是出现最多的那种，其余的放在提示里
        render: (label: string, row: PeakSummaryRow) =>
          row.aliases.length > 0 ? (
            <Tooltip title={`报告里的其它写法（已并到这一行）：${row.aliases.join('、')}`}>
              <span className="cursor-help border-b border-dotted border-gray-400">{label}</span>
            </Tooltip>
          ) : (
            label
          ),
      },
      ...samples.map((s, i) => ({
        title: s.column,
        key: String(i),
        align: 'right' as const,
        width: 150,
        render: (_: unknown, row: PeakSummaryRow) => <SummaryCell value={row.cells[i]} digits={digits} />,
      })),
    ]
  }, [result, samples])

  // 行的 key 按顺序号给：行名可能重复（容差下分行时两行的行名有机会算成一样），不能拿行名当 key
  const summaryRows = useMemo(() => (result?.summary ?? []).map((row, index) => ({ ...row, key: String(index) })), [result])

  // 解析序号：移除文件会立刻用剩余文件重算，旧一轮的响应晚归时丢弃，
  // 防止汇总表里出现已被移除文件的数据
  const parseSeqRef = useRef(0)
  const runParse = async (batch: File[], next: PeakResultsSettings) => {
    const seq = ++parseSeqRef.current
    setBusy('parse')
    setParseError(null)
    try {
      const data = await unwrap(parsePeakResults(buildForm(batch, next)))
      if (seq !== parseSeqRef.current) return
      setResult(data)
      setParsedSettings({ ...next, mainName: next.mainName.trim() })
      setSelectedIndex(0)
      if (data.samples.length) {
        const missed = data.failures.length ? `，${data.failures.length} 份没解析出来` : ''
        message.success(`解析出 ${data.samples.length} 个样品${missed}`)
      } else {
        message.warning('没有解析出任何样品，原因见下方')
      }
    } catch (err: unknown) {
      if (seq !== parseSeqRef.current) return
      // 解析失败就不留旧结果，免得拿过期数据导出
      setResult(null)
      setParseError(getErrMsg(err) || '解析失败')
    } finally {
      if (seq === parseSeqRef.current) setBusy(null)
    }
  }

  // antd 对同一批文件逐个调 beforeUpload，这里只在第一个文件那次处理整批，
  // 并一律返回 LIST_IGNORE：列表完全由下面的 setFileList 管
  const acceptFiles = (batch: File[]) => {
    const known = new Set(files.map(fileKey))
    const fresh: File[] = []
    for (const f of batch) {
      if (!f.name.toLowerCase().endsWith('.pdf')) {
        message.error(`「${f.name}」不是 PDF，已跳过`)
        continue
      }
      if (f.size > MAX_FILE_BYTES) {
        message.error(`「${f.name}」超过 20MB，已跳过`)
        continue
      }
      const key = fileKey(f)
      if (known.has(key)) continue // 同一份文件重复选择只留一份
      known.add(key)
      fresh.push(f)
    }
    if (!fresh.length) return
    if (files.length + fresh.length > MAX_FILES) {
      message.error(`一次最多处理 ${MAX_FILES} 份 PDF`)
      return
    }
    setFiles([...files, ...fresh])
    setFileList([...fileList, ...fresh.map<UploadFile>((f) => ({ uid: fileKey(f), name: f.name, size: f.size }))])
    runParse([...files, ...fresh], settings)
  }

  const removeFile = (uid: string) => {
    const next = files.filter((f) => fileKey(f) !== uid)
    setFiles(next)
    setFileList(fileList.filter((f) => f.uid !== uid))
    // 结果始终对应「现在列表里的文件」：移除后要么重算，要么清空
    if (next.length) runParse(next, settings)
    else {
      setResult(null)
      setParseError(null)
    }
  }

  const onExport = async () => {
    setBusy('export')
    try {
      const blob = await unwrap(exportPeakResults(buildForm(files, parsedSettings)))
      downloadBlob(blob, `液相峰结果汇总_${dayjs().format('YYYYMMDD_HHmmss')}.xlsx`)
    } catch (err: unknown) {
      message.error(getErrMsg(err) || '导出失败')
    } finally {
      setBusy(null)
    }
  }

  const peakColumns = useMemo<TableColumnsType<PeakResultPeak>>(() => {
    if (!selected) return []
    return [
      { title: '峰号', dataIndex: 'no', width: 70, align: 'right' },
      {
        title: '名称', dataIndex: 'name', width: 150,
        render: (v: string) => v || <Text type="secondary">—</Text>,
      },
      {
        title: '类别', dataIndex: 'category', width: 110,
        render: (v: PeakResultPeak['category']) => <Tag color={CATEGORY_COLOR[v]}>{v}</Tag>,
      },
      { title: '保留时间(分钟)', dataIndex: 'rt', align: 'right', width: 130, render: (v: number) => fixed(v, selected.rt_decimals) },
      { title: 'RRT', dataIndex: 'rrt', align: 'right', width: 100, render: (v: number | null) => fixed(v, selected.rrt_digits) },
      { title: '%面积', dataIndex: 'pct_area', align: 'right', width: 100, render: (v: number | null) => fixed(v, selected.pct_decimals) },
      { title: '面积', dataIndex: 'area', align: 'right', width: 120, render: (v: number | null) => amount(v) },
    ]
  }, [selected])

  if (!canUpload) {
    return <Typography.Paragraph type="secondary">没有上传权限，无法使用峰结果汇总（需要「上传液相计算表」权限）</Typography.Paragraph>
  }

  return (
    <div className="space-y-4">
      <Card size="small">
        <Dragger
          multiple
          accept=".pdf"
          disabled={busy !== null}
          fileList={fileList}
          beforeUpload={(file, batch) => {
            if (file === batch[0]) acceptFiles(batch)
            return Upload.LIST_IGNORE
          }}
          onRemove={(f) => {
            removeFile(f.uid)
            return true
          }}
        >
          <p className="ant-upload-drag-icon">
            <FilePdfOutlined />
          </p>
          <p className="ant-upload-text">
            {busy === 'parse' ? '正在解析…' : fileList.length ? '继续添加 PDF，或在下方列表里移除' : '点击或拖拽 Empower 导出的 PDF 到此区域（可多选）'}
          </p>
          <p className="ant-upload-hint">
            读的是 PDF 里带框线的「峰结果」表；截图、扫描件没有文字层，读不了。单份不超过 20MB，一次最多 50 份。
          </p>
        </Dragger>
        <div className="mt-3 flex flex-wrap items-center gap-3">
          <Space size={6}>
            <Text type="secondary">主峰名称</Text>
            <Input
              value={settings.mainName}
              placeholder="万古霉素B, Vancomycin B"
              status={settingsReady ? undefined : 'error'}
              style={{ width: 260 }}
              onChange={(e) => setSettings((s) => ({ ...s, mainName: e.target.value }))}
            />
            <Tooltip title="可以填多个，用逗号隔开；报告里的峰名和其中任何一个一致就算主峰">
              <Text type="secondary">
                <QuestionCircleOutlined />
              </Text>
            </Tooltip>
          </Space>
          <Space size={6}>
            <Text type="secondary">RRT 小数位</Text>
            <InputNumber
              min={0}
              max={6}
              precision={0}
              value={settings.rrtDigits}
              onChange={(v) => setSettings((s) => ({ ...s, rrtDigits: typeof v === 'number' ? v : s.rrtDigits }))}
            />
            <Tooltip title="RRT 保留几位小数；汇总表的行名按这个位数显示">
              <Text type="secondary">
                <QuestionCircleOutlined />
              </Text>
            </Tooltip>
          </Space>
          <Space size={6}>
            <Text type="secondary">RRT 容差</Text>
            <InputNumber
              min={0}
              max={MAX_RRT_TOLERANCE}
              step={0.01}
              precision={2}
              value={settings.rrtTolerance}
              onChange={(v) => setSettings((s) => ({ ...s, rrtTolerance: typeof v === 'number' ? v : s.rrtTolerance }))}
            />
            <Tooltip title="未命名峰的 RRT 相差不超过这个数就算同一个峰、并在汇总表同一行；同一批里挨得再近的两个峰也分行。调大并得更粗，调小分得更细，填 0 表示 RRT 完全相同才并行">
              <Text type="secondary">
                <QuestionCircleOutlined />
              </Text>
            </Tooltip>
          </Space>
          <div className="ml-auto flex flex-wrap items-center gap-2">
            {stale && (
              <>
                <Text type="warning">设置已修改，结果还没更新</Text>
                <Button
                  icon={<ReloadOutlined />}
                  disabled={!settingsReady}
                  loading={busy === 'parse'}
                  onClick={() => runParse(files, settings)}
                >
                  重新解析
                </Button>
              </>
            )}
            <Button type="primary" icon={<DownloadOutlined />} disabled={!canExport} loading={busy === 'export'} onClick={onExport}>
              导出 Excel
            </Button>
          </div>
        </div>
      </Card>

      {parseError && <Alert type="error" showIcon title="解析失败" description={parseError} />}
      {result && result.failures.length > 0 && (
        <Alert
          type="warning"
          showIcon
          title={`${result.failures.length} 份文件没能解析，其余结果不受影响`}
          description={
            <ul className="m-0 list-disc pl-5">
              {result.failures.map((f, i) => (
                <li key={i}>
                  <Text strong>{f.filename}</Text>：{f.reason}
                </li>
              ))}
            </ul>
          }
        />
      )}
      {result && samples.length === 0 && !parseError && <Empty description="没有解析出任何样品，原因见上方提示" />}
      {!result && !parseError && <Empty style={{ marginTop: 32 }} description="添加 PDF 后自动解析，不需要点按钮" />}

      {result && samples.length > 0 && (
        <Card
          size="small"
          styles={{ body: { padding: 0 } }}
          title={
            <Space wrap size={[12, 4]}>
              <Text strong>汇总表（% 面积）</Text>
              <Text type="secondary">
                行 = 峰（按 RRT 排），列 = 批号；没有值显示「/」，主峰行高亮。未命名峰 RRT 相差不超过容差的并到一行，行名括号里是并进来的范围。
                导出的 Excel 就是这张表。
              </Text>
            </Space>
          }
        >
          <Table<PeakSummaryRow>
            size="small"
            rowKey="key"
            pagination={false}
            dataSource={summaryRows}
            columns={summaryColumns}
            scroll={{ x: 'max-content', y: 400 }}
            rowClassName={(row) => (row.is_main ? 'ant-table-row-selected' : '')}
          />
        </Card>
      )}

      {selected && result && (
        <>
          <Card
            size="small"
            styles={{ body: { padding: 0 } }}
            title={
              <Space wrap size={[12, 4]}>
                <Text strong>各批明细</Text>
                <Text type="secondary">点一行查看该批逐峰的保留时间、面积和校验说明；这些只在页面上看，不导出。</Text>
              </Space>
            }
          >
            <Table<PeakResultSample>
              size="small"
              rowKey={sampleKey}
              pagination={false}
              dataSource={samples}
              columns={sampleColumns}
              scroll={{ x: 'max-content' }}
              rowClassName={(_, index) => (index === Math.min(selectedIndex, samples.length - 1) ? 'ant-table-row-selected' : '')}
              onRow={(_, index) => ({ onClick: () => setSelectedIndex(index ?? 0), className: 'cursor-pointer' })}
            />
          </Card>
          <Card
            size="small"
            title={
              <Space wrap size={[12, 4]}>
                <Text strong>{selected.column}</Text>
                <Text type="secondary">第 {selected.pages.join('、')} 页 · 采集时间 {collectedText(selected)}</Text>
                <Text type="secondary">
                  RRT = 保留时间 / {selected.main_name}（{fixed(selected.main_rt, selected.rt_decimals)}）
                </Text>
              </Space>
            }
          >
            <Table<PeakResultPeak>
              size="small"
              rowKey={(p) => String(p.no)}
              pagination={false}
              dataSource={selected.peaks}
              columns={peakColumns}
              scroll={{ y: 360 }}
              rowClassName={(p) => (p.category === '主峰' ? 'ant-table-row-selected' : '')}
            />
            {selected.notes.length > 0 && (
              <div className="mt-3 space-y-1">
                {selected.notes.map((n, i) =>
                  n.level === 'warn' ? (
                    <Alert key={i} type="warning" showIcon title={n.text} />
                  ) : (
                    <div key={i}>
                      <Text type="secondary">提示：{n.text}</Text>
                    </div>
                  ),
                )}
              </div>
            )}
          </Card>
        </>
      )}
    </div>
  )
}
