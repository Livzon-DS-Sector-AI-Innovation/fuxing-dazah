'use client'

// 考核选题弹窗：通知页考核矩阵、厂级「生成一级材料」共用的选题入口。
// 五个来源——关联题库 / 从题库选择 / 上传题目 / AI 生成 / 手工录入——选完都进下方的「已选题目」，
// 题干、答案能改；分值固定满分 100、按题数自动平均到每题（12-24 用户定），
// 平均后只能是整数或 x.5（200 能被题数整除），平均不出的题数确认时报错。
// 「关联题库」是上传题库时主题选了这场培训的计划（或主题与这场培训一致）的题库，打开即自动带出；
// 二级转训的受限定模式下题目池（后端算好）里已经含这些题，不单独列。
// 由父组件换 key 重新挂载（与 SopQaGenerateModal 同款约定），打开即初始状态，不用 effect 复位。

import { useEffect, useMemo, useRef, useState, type Key } from 'react'
import {
  Alert,
  App,
  Button,
  Checkbox,
  Input,
  InputNumber,
  Modal,
  Segmented,
  Space,
  Table,
  Tag,
  Typography,
  Upload,
} from 'antd'
import type { ColumnsType } from 'antd/es/table'
import type { UploadFile } from 'antd/es/upload/interface'
import { DeleteOutlined, PlusOutlined, RobotOutlined, SearchOutlined, UploadOutlined } from '@ant-design/icons'
import {
  fetchLinkedQuestionBank,
  generateExamQuestions,
  generateQaQuestions,
  parseQuestionFile,
} from '@/lib/api/hr'
import { fetchQuestionBank, syncQaToBank } from '@/actions/hr'
import { useHasPermission } from '@/hooks/hr'
import { ASSESSMENT_QUESTION_TYPE_LABELS } from '@/types/hr'
import type {
  AssessmentQuestion,
  AssessmentQuestionType,
  LinkedQuestionBank,
  QuestionBankItem,
} from '@/types/hr'

/** 已选题目的一行：统一形态的题目 + 表格用的本行 key */
/** 表格行：题目本身 + 行 key。subject 只在弹窗里标出「是哪份题库里的题」，不随题目存到批次上 */
type Row = Omit<AssessmentQuestion, 'score'> & { score?: number; key: string; subject?: string | null }

type Source = 'linked' | 'bank' | 'upload' | 'ai'

const SOURCE_OPTIONS: { label: string; value: Source }[] = [
  { label: '从题库选择', value: 'bank' },
  { label: '上传题目', value: 'upload' },
  { label: 'AI 生成', value: 'ai' },
]

const SOURCE_TAG_COLORS: Record<AssessmentQuestion['source'], string> = {
  题库: 'blue',
  上传: 'cyan',
  AI生成: 'purple',
  手工录入: 'orange',
}

const BANK_PAGE_SIZE = 50

// 12-24 满分固定 100：按题目数自动平均单题分值，平均后只能是整数或 x.5
const FULL_SCORE = 100

// 题库的题没存题型：题干里选项行的样子（「A. 选项内容」）
const OPTION_LINE = /^[A-H]\s*[.．、:：]\s*\S/

let rowSeq = 0
const newRow = (
  question: Omit<AssessmentQuestion, 'type' | 'score'> & { type?: AssessmentQuestionType; subject?: string | null; score?: number },
): Row => {
  rowSeq += 1
  const { subject, ...rest } = question
  const topic = subject?.trim()
  return {
    ...rest,
    type: question.type ?? inferType(question.question, question.answer),
    key: `picked-${rowSeq}`,
    // 题库题带着所属题库的主题：已选题目表里标得出是哪份关联题库里的题
    ...(topic ? { subject: topic } : {}),
  }
}

/** 按题干和答案的特征认题型（与后端 assessment_questions.infer_question_type 同口径） */
function inferType(question: string, answer: string): AssessmentQuestionType {
  const lines = question.split('\n').map((line) => line.trim()).filter(Boolean)
  const labels = lines.slice(1).filter((line) => OPTION_LINE.test(line)).map((line) => line[0].toUpperCase())
  const letters = answer.toUpperCase().split(/[,，、;；\s]+/).filter(Boolean)
  if (labels.length && letters.length && letters.every((letter) => labels.includes(letter))) {
    return letters.length > 1 ? 'multi_choice' : 'choice'
  }
  const answerText = answer.trim()
  if (answerText === '正确' || answerText === '错误') return 'true_false'
  if (question.includes('____')) return 'fill_blank'
  return 'qa'
}

/** 去掉表格用的行 key，只留题目本身 */
const toRow = (row: Row): AssessmentQuestion => {
  const question: AssessmentQuestion = {
    type: row.type, question: row.question, answer: row.answer, score: row.score ?? 0, source: row.source,
  }
  if (row.options && row.options.length > 0) question.options = row.options
  const fileNo = row.file_no?.trim()
  if (fileNo) question.file_no = fileNo
  if (row.bank_id) question.bank_id = row.bank_id
  return question
}

const errorText = (err: unknown, fallback: string): string =>
  err instanceof Error && err.message ? err.message : fallback

interface QuestionPickerModalProps {
  open: boolean
  /** 培训主题：题库默认按它检索、AI 按它出题、存入题库时按它归类 */
  subject: string
  /** 这场培训关联的年度计划明细 ID（厂级培训有）：上传题库时主题选了这条计划的，打开即自动带出 */
  planItemId?: string | null
  /** 考核方式：决定 AI 出什么题（问答出简短问答，笔试出单选/判断等客观题） */
  assessmentMethod: '问答' | '笔试'
  /** 打开时已选的题目（调用方当前那套） */
  initialQuestions: AssessmentQuestion[]
  /** 培训执行批次上已设置的题目：有就一键带出 */
  presetQuestions?: AssessmentQuestion[]
  /**
   * 受限定模式（二级转训专用）：只允许从这个题目池里勾选——池 = 一级培训生成的题
   * （批次上存的那套 + 题库里按这场培训的主题归档的题）。传入（哪怕空数组）即启用：
   * 不显示题库检索、上传、AI 生成和手工录入，其他题库的题目不出现。
   */
  scopedPool?: AssessmentQuestion[]
  /** 「从题库选择」默认按这个 SOP 编号检索（SOP 二级表条目只从登记记录的编号下选题） */
  initialBankFileNo?: string
  /** SOP 培训登记表记录 ID（12-18）：题库检索严格绑定这条登记——该登记绑定的题 + 没挂登记的存量题 */
  sopRecordId?: string | null
  /** 确认选题：拿到最终的题目（题干为空的行已剔除） */
  onConfirm: (questions: AssessmentQuestion[]) => Promise<void> | void
  onClose: () => void
}

export default function QuestionPickerModal({
  open, subject, planItemId, assessmentMethod, initialQuestions, presetQuestions, scopedPool,
  initialBankFileNo, sopRecordId, onConfirm, onClose,
}: QuestionPickerModalProps) {
  const { message } = App.useApp()
  // 来源页签按权限收口（review 2nd-9）：检索题库要 hr:training:questionbank，
  // AI 生成 / 上传解析 / 存入题库要 hr:training:exam——没权限的页签不显示（点了也是 403）
  const canReadBank = useHasPermission('hr:training:questionbank')
  const canExam = useHasPermission('hr:training:exam')

  // 二级转训的受限定模式：勾选池里的题就是选题，没有其他来源
  const scoped = scopedPool !== undefined
  // 题目对号：按题干 + 选项内容（池里的题和已存的题都是同一来源规整出来的，能对上）
  const poolKeyOf = (q: Pick<AssessmentQuestion, 'question' | 'options'>) =>
    `${q.question}|${(q.options || []).map((o) => `${o.label}.${o.text}`).join(',')}`
  const poolRows: Row[] = (scopedPool || []).map((q, i) => ({
    ...q,
    type: q.type ?? inferType(q.question, q.answer),
    key: `pool-${i}`,
  }))
  // 题目池里来自关联题库的题（后端给题库题带上了所属题库的主题；一级那套题没有）
  const linkedBankCount = poolRows.filter((row) => row.subject).length
  const [poolChecked, setPoolChecked] = useState<Key[]>(() =>
    poolRows.filter((row) => initialQuestions.some((q) => poolKeyOf(q) === poolKeyOf(row))).map((row) => row.key),
  )
  // 题目池的关键词过滤（框内前端过滤，勾选与随机抽题仍用全池）
  const [poolKeyword, setPoolKeyword] = useState('')
  const visiblePoolRows = useMemo(() => {
    const kw = poolKeyword.trim().toLowerCase()
    if (!kw) return poolRows
    return poolRows.filter((row) => row.question.toLowerCase().includes(kw))
  }, [poolRows, poolKeyword])

  // 受限定模式：随机抽题数量——从题目池随机抽 N 题替换当前勾选，抽完可手动增减再确认
  const [randomCount, setRandomCount] = useState(5)

  // 已选题目
  const [rows, setRows] = useState<Row[]>(() => initialQuestions.map(newRow))
  // 12-24 满分固定 100：每题分值 = 100 / 题干非空的题目数，平均后只能是整数或 x.5
  // （即 200 能被题数整除）；确认时按这个数盖到每道题上
  const validCount = rows.filter((row) => row.question.trim()).length
  const perQuestion = validCount > 0 ? FULL_SCORE / validCount : 0
  const scoreValid = validCount > 0 && Number.isInteger((FULL_SCORE * 2) / validCount)
  // 平均出来的分值文本：合法时 12.5 / 10 原样显示，不合法时保留两位小数提示
  const perQuestionText = validCount > 0 ? (scoreValid ? String(perQuestion) : perQuestion.toFixed(2)) : '—'
  const [checkedKeys, setCheckedKeys] = useState<Key[]>([])
  // 无 exam 权限（存题库走 POST /exam/sync-qa-to-bank）默认不存，复选框也不显示（review 2nd-9）
  const [saveToBank, setSaveToBank] = useState(canExam)
  const [saving, setSaving] = useState(false)

  // 来源切换：默认停在第一个有权限的来源（受限角色看不到没权限的页签）
  const [source, setSource] = useState<Source>(
    canReadBank ? 'bank' : canExam ? 'upload' : 'bank',
  )

  // 关联题库：上传题库时主题选了这条计划（或主题与这场培训一致）的题，打开即取；有就默认停在这个来源
  const [linked, setLinked] = useState<LinkedQuestionBank | null>(null)
  const [linkedPickedIds, setLinkedPickedIds] = useState<Key[]>([])
  const hasLinked = (linked?.total ?? 0) > 0
  // 用户自己切过来源后，关联题库晚到不再抢着切回来
  const sourceTouchedRef = useRef(false)
  // 没权限的来源不进页签（review 2nd-9）：题库检索要 questionbank，上传/AI 要 exam。
  // 三个都没有时页签整条不出（弹窗里只剩已选题目与手工录入——这些不走后端）
  const sourceOptions = useMemo(
    () => (hasLinked ? [{ label: '关联题库', value: 'linked' as const }, ...SOURCE_OPTIONS] : SOURCE_OPTIONS)
      .filter((option) => (
        option.value === 'linked' || option.value === 'bank' ? canReadBank : canExam
      )),
    [hasLinked, canReadBank, canExam],
  )
  // 当前展示的来源：「关联题库」没取到时退回「从题库选择」；没权限的来源落到第一个可用的
  const requestedSource: Source = source === 'linked' && !hasLinked ? 'bank' : source
  const activeSource: Source = sourceOptions.some((option) => option.value === requestedSource)
    ? requestedSource
    : (sourceOptions[0]?.value as Source)

  // 题库
  const [bankItems, setBankItems] = useState<QuestionBankItem[]>([])
  const [bankTotal, setBankTotal] = useState(0)
  const [bankPage, setBankPage] = useState(1)
  const [bankLoading, setBankLoading] = useState(false)
  const [bankFileNo, setBankFileNo] = useState(initialBankFileNo ?? '')
  const [bankKeyword, setBankKeyword] = useState(subject)
  const [bankPickedIds, setBankPickedIds] = useState<Key[]>([])
  // 翻页后前面页的题目不在当前页数据里，选题要靠这份累积的缓存
  const bankCacheRef = useRef(new Map<string, QuestionBankItem>())

  // 上传题目
  const [uploadFiles, setUploadFiles] = useState<UploadFile[]>([])
  const [parsing, setParsing] = useState(false)

  // AI 生成
  const [aiFiles, setAiFiles] = useState<UploadFile[]>([])
  const [generating, setGenerating] = useState(false)
  const [aiNotice, setAiNotice] = useState('')
  const [qaCount, setQaCount] = useState(5)
  const [counts, setCounts] = useState({ choice: 5, true_false: 5, multi: 0, fill: 0 })
  // 这次生成的题归到哪个文件编号（SOP / 文件编号）：问答实操记录表的「文件编号」栏写它，存题库也按它归
  const [aiFileNo, setAiFileNo] = useState('')

  const loadBank = async (page = 1) => {
    setBankLoading(true)
    try {
      const res = await fetchQuestionBank({
        file_no: bankFileNo,
        keyword: bankKeyword,
        page,
        page_size: BANK_PAGE_SIZE,
        sop_record_id: sopRecordId || undefined,
      })
      const items = res.data || []
      for (const item of items) bankCacheRef.current.set(item.id, item)
      setBankItems(items)
      setBankTotal(res.meta?.total || 0)
      setBankPage(page)
    } catch (err: unknown) {
      message.error(errorText(err, '题库检索失败'))
    } finally {
      setBankLoading(false)
    }
  }

  // 打开即按培训主题检索题库（默认来源是「从题库选择」）；没检索权限的（questionbank）不发请求
  useEffect(() => {
    if (!canReadBank) return
    let cancelled = false
    fetchQuestionBank({
      file_no: initialBankFileNo || undefined,
      keyword: subject,
      page: 1,
      page_size: BANK_PAGE_SIZE,
      sop_record_id: sopRecordId || undefined,
    })
      .then((res) => {
        if (cancelled) return
        const items = res.data || []
        for (const item of items) bankCacheRef.current.set(item.id, item)
        setBankItems(items)
        setBankTotal(res.meta?.total || 0)
      })
      .catch((err: unknown) => { if (!cancelled) message.error(errorText(err, '题库检索失败')) })
    return () => { cancelled = true }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  // 打开即取和这场培训关联的题库（关联到这条计划明细，或主题与这场培训一致）。
  // 受限定模式（二级转训）不取：题目池里后端已经并进这些题；没题库检索权限的（questionbank）也不取
  useEffect(() => {
    if (scoped || !canReadBank || (!planItemId && !subject.trim())) return
    let cancelled = false
    fetchLinkedQuestionBank({ planItemId, subject, sopRecordId })
      .then((data) => {
        if (cancelled) return
        setLinked(data)
        if (data.total > 0 && !sourceTouchedRef.current) setSource('linked')
      })
      .catch((err: unknown) => { if (!cancelled) message.error(errorText(err, '加载关联题库失败')) })
    return () => { cancelled = true }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  const switchSource = (next: Source) => {
    sourceTouchedRef.current = true
    setSource(next)
  }

  /** 把新题接在已选题目后面；同一道题（同一条题库题、或题干相同）不重复加，返回实际加入的条数 */
  const appendRows = (incoming: Row[]): number => {
    const next = [...rows]
    let added = 0
    for (const row of incoming) {
      const text = row.question.trim()
      const duplicated = next.some((r) =>
        (row.bank_id && r.bank_id === row.bank_id) || r.question.trim() === text,
      )
      if (duplicated || !text) continue
      next.push(row)
      added += 1
    }
    setRows(next)
    return added
  }

  const addBankPicks = () => {
    const picked = bankPickedIds
      .map((id) => bankCacheRef.current.get(String(id)))
      .filter((item): item is QuestionBankItem => !!item)
      .map((item) => newRow({
        question: item.question, answer: item.answer || '',
        // 题库题不带分值：确认时按满分 100 平均盖到每道题上
        source: '题库', file_no: item.file_no, bank_id: item.id, subject: item.subject,
      }))
    const added = appendRows(picked)
    setBankPickedIds([])
    message.success(
      added < picked.length
        ? `已加入 ${added} 题（${picked.length - added} 题已在已选题目里，没有重复加）`
        : `已加入 ${added} 题`,
    )
  }

  /** 关联题库里勾选的题（不传 = 全部）加入已选题目；同一道题不重复加 */
  const addLinkedPicks = (ids?: Key[]) => {
    const wanted = ids ?? linkedPickedIds
    const picked = (linked?.questions ?? [])
      .filter((item) => wanted.includes(item.id))
      .map((item) => newRow({
        question: item.question, answer: item.answer || '',
        source: '题库', file_no: item.file_no, bank_id: item.id, subject: item.subject,
      }))
    const added = appendRows(picked)
    setLinkedPickedIds([])
    message.success(
      added < picked.length
        ? `已加入 ${added} 题（${picked.length - added} 题已在已选题目里，没有重复加）`
        : `已加入 ${added} 题`,
    )
  }

  const handleParse = async () => {
    const raw = uploadFiles[0]?.originFileObj
    if (!raw) {
      message.warning('请先选择题目文件')
      return
    }
    setParsing(true)
    try {
      const fd = new FormData()
      fd.append('file', raw)
      const res = await parseQuestionFile(fd)
      const parsed = res.data?.questions || []
      const added = appendRows(parsed.map((q) => newRow({
        question: q.question || '', answer: q.answer || '', score: q.score, source: '上传',
      })))
      message.success(
        added < parsed.length
          ? `识别出 ${parsed.length} 题，加入 ${added} 题（其余题干为空或已在已选题目里），可在下方修改`
          : `识别出 ${added} 题，可在下方修改`,
      )
    } catch (err: unknown) {
      message.error(errorText(err, '解析题目文件失败'))
    } finally {
      setParsing(false)
    }
  }

  const handleAiGenerate = async () => {
    const raw = aiFiles[0]?.originFileObj
    if (!raw && !subject.trim()) {
      message.warning('请先填写培训主题，或上传培训材料')
      return
    }
    setGenerating(true)
    setAiNotice('')
    // 这一批生成的题都归到填的文件编号下（没填就不设编号）
    const fileNo = aiFileNo.trim()
    try {
      const fd = new FormData()
      if (raw) fd.append('file', raw)
      fd.append('subject', subject)
      if (assessmentMethod === '问答') {
        fd.append('question_count', String(qaCount))
        const res = await generateQaQuestions(fd)
        const generated = res.data?.questions || []
        const added = appendRows(generated.map((q) => newRow({
          type: 'qa', question: q.question || '', answer: q.answer || '', score: q.score, source: 'AI生成',
          file_no: fileNo || undefined,
        })))
        message.success(
          added < generated.length
            ? `生成 ${generated.length} 题，加入 ${added} 题（其余与已选题目重复）`
            : `生成 ${added} 道问答题，可在下方修改`,
        )
      } else {
        fd.append('save_to_bank', 'false')
        fd.append('choice_count', String(counts.choice))
        fd.append('true_false_count', String(counts.true_false))
        fd.append('multi_choice_count', String(counts.multi))
        fd.append('fill_blank_count', String(counts.fill))
        const res = await generateExamQuestions(fd)
        const data = res.data as (typeof res.data & { degraded?: boolean })
        const groups: [AssessmentQuestionType, { question: string; answer?: string; score?: number; options?: { label: string; text: string }[] }[]][] = [
          ['choice', data.choice_questions || []],
          ['true_false', data.true_false_questions || []],
          ['multi_choice', data.multi_choice_questions || []],
          ['fill_blank', data.fill_blank_questions || []],
        ]
        const generated = groups.flatMap(([type, list]) => list.map((q) => newRow({
          type, question: q.question || '', answer: q.answer || '', ...(q.score ? { score: q.score } : {}),
          options: q.options, source: 'AI生成', file_no: fileNo || undefined,
        })))
        const added = appendRows(generated)
        message.success(`生成 ${generated.length} 题，加入 ${added} 题，可在下方修改`)
        if (data.degraded) {
          setAiNotice('AI 出题没有成功，这份题是按本地规则从材料里挖空生成的，质量有限，请逐题核对')
        }
      }
    } catch (err: unknown) {
      message.error(errorText(err, 'AI 生成失败'))
    } finally {
      setGenerating(false)
    }
  }

  const updateRow = (key: string, patch: Partial<Row>) => {
    setRows((prev) => prev.map((row) => (row.key === key ? { ...row, ...patch } : row)))
  }

  const removeRows = (keys: Key[]) => {
    const dead = new Set(keys.map(String))
    setRows((prev) => prev.filter((row) => !dead.has(row.key)))
    setCheckedKeys((prev) => prev.filter((key) => !dead.has(String(key))))
  }

  /** 受限定模式：从题目池随机抽 N 题替换当前勾选（Fisher-Yates 洗牌，不重复抽）；抽完还能手动增减再确认 */
  const handleRandomPick = () => {
    if (poolRows.length === 0) return
    const n = Math.min(randomCount || 1, poolRows.length)
    const shuffled = [...poolRows]
    for (let i = shuffled.length - 1; i > 0; i -= 1) {
      const j = Math.floor(Math.random() * (i + 1))
      ;[shuffled[i], shuffled[j]] = [shuffled[j], shuffled[i]]
    }
    setPoolChecked(shuffled.slice(0, n).map((row) => row.key))
    message.success(
      n < (randomCount || 1)
        ? `题目池只有 ${poolRows.length} 题，已全部抽入，可再手动增减后确认`
        : `已随机抽 ${n} 题（替换已勾选），可再手动增减后确认`,
    )
  }

  const handleConfirm = async () => {
    if (scoped) {
      // 受限定模式：勾选的池内题就是这场二级转训要考的题（全部取消=清空，回到用批次那套的口径由调用方定）
      const picked = poolRows.filter((row) => poolChecked.includes(row.key)).map(toRow)
      const poolUnscored = picked.filter((row) => !(row.score && row.score > 0))
      if (poolUnscored.length > 0) {
        message.error(`有 ${poolUnscored.length} 道题还没有分值：请先在「生成一级材料」弹窗的选题里给题目赋分`)
        return
      }
      setSaving(true)
      try {
        await onConfirm(picked)
        onClose()
      } catch (err: unknown) {
        message.error(errorText(err, '保存题目失败'))
      } finally {
        setSaving(false)
      }
      return
    }
    const valid = rows.filter((row) => row.question.trim())
    if (valid.length === 0) {
      message.warning('请先选题：从题库选、上传题目、AI 生成或手工录入')
      return
    }
    // 12-24 满分固定 100、按题数自动平均：平均后只能是整数或 x.5（=200 能被题数整除），
    // 平均不出的题数报错拦住，不静默取整
    if (!Number.isInteger((FULL_SCORE * 2) / valid.length)) {
      message.error(
        `满分 ${FULL_SCORE} 分平均到 ${valid.length} 道题，每题 ${perQuestionText} 分不是整数或 x.5：请增减题目数量后再确认`,
      )
      return
    }
    const perQuestionScore = Math.round(perQuestion * 10) / 10
    const scored = valid.map((row) => ({ ...row, score: perQuestionScore }))
    const bankable = scored.filter((row) => row.source !== '题库')
    setSaving(true)
    try {
      if (saveToBank && bankable.length > 0) {
        // 按「来源 + 文件编号」分组入库：题上带了编号的归到那个编号下，没带的（年度计划这类没有
        // SOP 编号的培训）不设编号、按培训主题归类，下次按主题检索得到；来源照实记进题库
        const groups = new Map<string, { source: Row['source']; fileNo: string; rows: Row[] }>()
        for (const row of bankable) {
          const fileNo = (row.file_no || '').trim()
          const key = `${row.source}\u0000${fileNo}`
          const group = groups.get(key) || { source: row.source, fileNo, rows: [] }
          group.rows.push(row)
          groups.set(key, group)
        }
        let inserted = 0
        let failed = 0
        for (const { source, fileNo, rows: list } of groups.values()) {
          try {
            const res = await syncQaToBank({
              file_no: fileNo,
              subject,
              source,
              // 这场培训关联着计划明细的，存进去的题也关联上：下次按计划带得出
              plan_item_id: planItemId || null,
              // SOP 登记选题上下文：新题绑到这条登记上，同编号其它登记不串题（严格绑定）
              sop_record_id: sopRecordId || null,
              questions: list.map((row) => ({
                question: row.question.trim(), answer: row.answer, score: row.score, options: row.options,
              })),
            })
            inserted += res.data?.inserted ?? 0
          } catch {
            failed += list.length
          }
        }
        if (failed > 0) message.warning(`有 ${failed} 题存入题库失败，不影响本次使用`)
        if (inserted > 0) message.info(`已存入题库 ${inserted} 题${inserted + failed < bankable.length ? `（${bankable.length - inserted - failed} 题与题库重复，没有重复入库）` : ''}`)
      }
      await onConfirm(scored.map(toRow))
      onClose()
    } catch (err: unknown) {
      message.error(errorText(err, '保存题目失败'))
    } finally {
      setSaving(false)
    }
  }

  const { Text } = Typography
  const hasBankable = rows.some((row) => row.source !== '题库')

  // 受限定模式（二级转训）的题目池表：只勾选，不编辑——要改题去「生成一级材料」弹窗里改
  const poolColumns: ColumnsType<Row> = [
    { title: '序号', width: 48, align: 'center', render: (_v, _row, index) => index + 1 },
    {
      title: '题型', dataIndex: 'type', width: 72,
      render: (type: AssessmentQuestionType) => <Tag>{ASSESSMENT_QUESTION_TYPE_LABELS[type]}</Tag>,
    },
    {
      title: '题目', dataIndex: 'question',
      render: (_v, row) => (
        <span className="whitespace-pre-wrap">
          {row.options?.length
            ? [row.question, ...row.options.map((o) => `${o.label}. ${o.text}`)].join('\n')
            : row.question}
        </span>
      ),
    },
    { title: '参考答案', dataIndex: 'answer', width: 200, ellipsis: true },
    { title: '分值', dataIndex: 'score', width: 64, align: 'center' },
    {
      // 题库题带着所属题库的主题（一级那套题没有）：标出是哪份关联题库里的题
      title: '来源 / 编号', key: 'src', width: 220,
      render: (_v, row) => (
        <Space size={4} wrap>
          <Tag color={SOURCE_TAG_COLORS[row.source] ?? 'default'}>{row.source || '—'}</Tag>
          {row.file_no ? <Text type="secondary" className="text-xs">{row.file_no}</Text> : null}
          {row.subject ? <Text type="secondary" className="text-xs">主题：{row.subject}</Text> : null}
        </Space>
      ),
    },
  ]

  const bankColumns: ColumnsType<QuestionBankItem> = [
    { title: 'SOP号 / 文件编号', dataIndex: 'file_no', width: 150, ellipsis: true, render: (v: string | null) => v || '—' },
    { title: '考题', dataIndex: 'question', ellipsis: true },
    { title: '答案', dataIndex: 'answer', ellipsis: true, width: 200 },
    {
      title: '来源', dataIndex: 'source', width: 80,
      render: (v: string) => <Tag color={v === 'AI生成' ? 'purple' : 'blue'}>{v || '—'}</Tag>,
    },
  ]

  // 关联题库的题目表：主题 / SOP号标出每道题属于哪份题库
  const linkedColumns: ColumnsType<QuestionBankItem> = [
    {
      title: '主题 / SOP号', key: 'bank', width: 220, ellipsis: true,
      render: (_v, row) => (
        <span>
          {row.subject || '—'}
          {row.file_no ? <Text type="secondary" className="text-xs"> · {row.file_no}</Text> : null}
        </span>
      ),
    },
    { title: '考题', dataIndex: 'question', ellipsis: true },
    { title: '答案', dataIndex: 'answer', ellipsis: true, width: 200 },
    {
      // 宽一点：放得下「docx_import」
      title: '来源', dataIndex: 'source', width: 104,
      render: (v: string) => <Tag color={v === 'AI生成' ? 'purple' : 'blue'}>{v || '—'}</Tag>,
    },
  ]

  const pickedColumns: ColumnsType<Row> = [
    { title: '序号', width: 48, align: 'center', render: (_v, _row, index) => index + 1 },
    {
      title: '题型', dataIndex: 'type', width: 64,
      render: (type: AssessmentQuestionType) => <Tag>{ASSESSMENT_QUESTION_TYPE_LABELS[type]}</Tag>,
    },
    {
      title: '题目', dataIndex: 'question',
      render: (_v, row) => (
        <div>
          <Input.TextArea
            variant="borderless"
            autoSize={{ minRows: 1, maxRows: 6 }}
            value={row.question}
            placeholder="题干"
            onChange={(e) => updateRow(row.key, { question: e.target.value })}
          />
          {(row.options || []).length > 0 && (
            <div className="pl-2 text-xs text-gray-500">
              {row.options?.map((option) => <div key={option.label}>{option.label}. {option.text}</div>)}
            </div>
          )}
        </div>
      ),
    },
    {
      title: '参考答案', dataIndex: 'answer', width: 190,
      render: (_v, row) => (
        <Input
          variant="borderless"
          value={row.answer}
          placeholder="答案"
          onChange={(e) => updateRow(row.key, { answer: e.target.value })}
        />
      ),
    },
    {
      // 来源下面是这道题的文件编号：题库题带的是题库里的编号，AI 生成的取「AI 生成」里填的编号，
      // 都能在这里改；上传、手工录入的题也在这里补编号
      title: '来源 / 编号', dataIndex: 'source', width: 128,
      render: (source: AssessmentQuestion['source'], row) => (
        <>
          <Tag color={SOURCE_TAG_COLORS[source]}>{source}</Tag>
          <Input
            variant="borderless"
            size="small"
            value={row.file_no || ''}
            placeholder="编号"
            maxLength={128}
            aria-label="文件编号"
            onChange={(e) => updateRow(row.key, { file_no: e.target.value })}
          />
        </>
      ),
    },
    {
      title: '操作', width: 56, align: 'center',
      render: (_v, row) => (
        <Button type="text" size="small" danger icon={<DeleteOutlined />} aria-label="删除" onClick={() => removeRows([row.key])} />
      ),
    },
  ]

  return (
    <Modal
      title="选题"
      open={open}
      onCancel={onClose}
      width={980}
      mask={{ closable: false }}
      destroyOnHidden
      footer={
        <Space>
          <Button onClick={onClose}>取消</Button>
          <Button type="primary" loading={saving} onClick={() => { void handleConfirm() }}>
            确定选题（{scoped ? poolChecked.length : rows.length} 题）
          </Button>
        </Space>
      }
    >
      {scoped ? (
        <div className="space-y-3">
          <Alert
            type="info"
            showIcon
            title={
              poolRows.length > 0
                ? `二级转训只能从一级培训生成的题目里勾选：这里是批次上那套题，加上和这份培训关联的题库里的题（上传题库时主题选了这场培训的计划「${subject}」，或主题与它一致）${linkedBankCount > 0 ? `，其中关联题库 ${linkedBankCount} 题` : ''}；其他题库的题目不显示`
                : '一级还没生成题目、这份培训也没有关联题库：先在「生成一级材料」弹窗里设置题目（生成的题会按这场培训的主题归档），或去「题库」页上传题库时把主题选成这条计划的培训内容，二级才能在这里勾选'
            }
          />
          <Space size={8} wrap>
            <Input
              allowClear
              value={poolKeyword}
              onChange={(e) => setPoolKeyword(e.target.value)}
              placeholder="搜索关键词过滤题目"
              prefix={<SearchOutlined className="text-[var(--color-stone)]" />}
              style={{ width: 200 }}
              aria-label="题目池关键词过滤"
            />
            <InputNumber
              min={1}
              value={randomCount}
              onChange={(v) => setRandomCount(v ?? 5)}
              style={{ width: 72 }}
              aria-label="随机抽题数量"
            />
            <span className="text-sm">题</span>
            <Button size="small" disabled={poolRows.length === 0} onClick={handleRandomPick}>
              随机抽题
            </Button>
            <Text type="secondary" className="text-xs">
              从题目池随机抽，替换当前勾选；抽完可再手动勾选增减
            </Text>
          </Space>
          <Table
            rowKey="key"
            size="small"
            dataSource={visiblePoolRows}
            rowSelection={{ selectedRowKeys: poolChecked, onChange: (keys) => setPoolChecked(keys) }}
            pagination={visiblePoolRows.length > 10 ? { pageSize: 10, showSizeChanger: false } : false}
            columns={poolColumns}
            scroll={{ y: 380 }}
            locale={{ emptyText: poolRows.length ? '没有匹配关键词的题目' : undefined }}
          />
          <div className="text-[13px] text-[var(--color-steel)]">
            已勾选 {poolChecked.length} 题 · 满分 {poolRows.filter((row) => poolChecked.includes(row.key)).reduce((sum, row) => sum + (row.score || 0), 0)} 分；确认后这个部门就考这些题。
          </div>
        </div>
      ) : (
        <div className="space-y-3">
        {(presetQuestions?.length ?? 0) > 0 && (
          <Alert
            type="info"
            showIcon
            title={`培训执行已为这场培训设置 ${presetQuestions?.length} 道题`}
            action={
              <Button
                size="small"
                onClick={() => { setRows((presetQuestions || []).map(newRow)); setCheckedKeys([]) }}
              >
                使用这套题
              </Button>
            }
          />
        )}

        {sourceOptions.length > 0 && (
          <Segmented options={sourceOptions} value={activeSource} onChange={(v) => switchSource(v as Source)} />
        )}
        {/* 这份培训没有关联题库时提一句怎么关联；有就不用提示——已经默认停在「关联题库」 */}
        {linked && !hasLinked && (
          <Text type="secondary" className="text-xs">
            这份培训还没有关联题库：在「题库」页上传题库时把主题选成这条计划的培训内容（或与培训主题一致），这里会自动带出。
          </Text>
        )}

        {activeSource === 'linked' && (
          <div>
            <Space wrap className="mb-2">
              {linked?.banks.map((bank, index) => (
                <Tag key={`linked-bank-${index}`}>
                  {bank.subject || '未填主题'}{bank.file_no ? ` · ${bank.file_no}` : ''}：{bank.question_count} 题
                </Tag>
              ))}
              <Button type="primary" disabled={linkedPickedIds.length === 0} onClick={() => addLinkedPicks()}>
                加入已选（{linkedPickedIds.length} 题）
              </Button>
              <Button disabled={!hasLinked} onClick={() => addLinkedPicks(linked?.questions.map((item) => item.id) ?? [])}>
                全部加入已选
              </Button>
            </Space>
            <Table
              rowKey="id"
              size="small"
              dataSource={linked?.questions ?? []}
              rowSelection={{
                selectedRowKeys: linkedPickedIds,
                onChange: (keys) => setLinkedPickedIds(keys),
              }}
              pagination={{ pageSize: 50, showSizeChanger: false }}
              columns={linkedColumns}
              scroll={{ y: 220 }}
            />
          </div>
        )}

        {activeSource === 'bank' && (
          <div>
            <Space wrap className="mb-2">
              <Input
                placeholder="SOP/文件编号"
                value={bankFileNo}
                onChange={(e) => setBankFileNo(e.target.value)}
                allowClear
                style={{ width: 180 }}
              />
              <Input
                placeholder="题干/主题关键词"
                value={bankKeyword}
                onChange={(e) => setBankKeyword(e.target.value)}
                onPressEnter={() => { void loadBank(1) }}
                allowClear
                style={{ width: 240 }}
              />
              <Button icon={<SearchOutlined />} onClick={() => { void loadBank(1) }}>搜索</Button>
              <Button type="primary" disabled={bankPickedIds.length === 0} onClick={addBankPicks}>
                加入已选（{bankPickedIds.length} 题）
              </Button>
              <Text type="secondary" className="text-xs">默认按培训主题检索</Text>
            </Space>
            <Table
              rowKey="id"
              size="small"
              loading={bankLoading}
              dataSource={bankItems}
              rowSelection={{
                selectedRowKeys: bankPickedIds,
                onChange: (keys) => setBankPickedIds(keys),
                preserveSelectedRowKeys: true,
              }}
              pagination={{ current: bankPage, pageSize: BANK_PAGE_SIZE, total: bankTotal, showSizeChanger: false, onChange: (p) => { void loadBank(p) } }}
              columns={bankColumns}
              scroll={{ y: 220 }}
            />
          </div>
        )}

        {activeSource === 'upload' && (
          <div className="border rounded-lg p-4 space-y-3">
            <Space wrap>
              <Upload
                fileList={uploadFiles}
                onChange={(info) => setUploadFiles(info.fileList.slice(-1))}
                beforeUpload={() => false}
                accept=".docx,.xlsx,.txt"
                maxCount={1}
              >
                <Button icon={<UploadOutlined />}>选择题目文件</Button>
              </Upload>
              <Button type="primary" loading={parsing} disabled={uploadFiles.length === 0} onClick={() => { void handleParse() }}>
                解析并加入已选
              </Button>
            </Space>
            <Text type="secondary">
              支持 Word / Excel / Txt：培训记录表、「问：/答：」问答题库、「题目 / 答案」两列表、一行题一行答。
              解析完在下方「已选题目」里修改。
            </Text>
          </div>
        )}

        {activeSource === 'ai' && (
          <div className="border rounded-lg p-4 space-y-3">
            <Space wrap>
              <Upload
                fileList={aiFiles}
                onChange={(info) => setAiFiles(info.fileList.slice(-1))}
                beforeUpload={() => false}
                accept=".docx,.txt"
                maxCount={1}
              >
                <Button icon={<UploadOutlined />}>培训材料（可选）</Button>
              </Upload>
              <span className="text-sm">
                编号 <Input
                  placeholder="文件编号，选填"
                  value={aiFileNo}
                  onChange={(e) => setAiFileNo(e.target.value)}
                  allowClear
                  maxLength={128}
                  style={{ width: 210 }}
                />
              </span>
              {assessmentMethod === '问答' ? (
                <span className="text-sm">
                  题数 <InputNumber min={1} max={20} value={qaCount} onChange={(v) => setQaCount(v ?? 5)} />
                </span>
              ) : (
                <span className="text-sm flex items-center gap-2 flex-wrap">
                  单选 <InputNumber min={0} max={20} value={counts.choice} onChange={(v) => setCounts((c) => ({ ...c, choice: v ?? 0 }))} />
                  判断 <InputNumber min={0} max={20} value={counts.true_false} onChange={(v) => setCounts((c) => ({ ...c, true_false: v ?? 0 }))} />
                  多选 <InputNumber min={0} max={20} value={counts.multi} onChange={(v) => setCounts((c) => ({ ...c, multi: v ?? 0 }))} />
                  填空 <InputNumber min={0} max={20} value={counts.fill} onChange={(v) => setCounts((c) => ({ ...c, fill: v ?? 0 }))} />
                </span>
              )}
              <Button
                type="primary"
                icon={<RobotOutlined />}
                loading={generating}
                onClick={() => { void handleAiGenerate() }}
              >
                AI 生成
              </Button>
            </Space>
            <Text type="secondary">
              上传培训材料出的题贴合材料内容；不上传材料时按培训主题「{subject || '（未填写）'}」出通用题，出完请逐题核对。
              材料支持 .docx / .txt。
              <br />
              填了编号，这次生成的题就归到它下面（问答实操记录表的「文件编号」栏写它，存题库时也按它归）；
              没填或要改，可以在下方「已选题目」的「来源 / 编号」里逐题填。
            </Text>
            {aiNotice && <Alert type="warning" showIcon title={aiNotice} />}
          </div>
        )}

        <div className="flex items-center justify-between gap-3 pt-1">
          <Space>
            <Text strong>已选题目</Text>
            <Text type="secondary">{rows.length} 题</Text>
            <Text type="secondary">
              {validCount > 0
                ? `满分 ${FULL_SCORE} 分 · 每题 ${perQuestionText} 分（按题数自动平均）`
                : `满分 ${FULL_SCORE} 分 · 选题后按题数自动平均每题分值`}
            </Text>
            {validCount > 0 && !scoreValid && (
              <Text type="danger">
                平均每题 {perQuestionText} 分不是整数或 x.5：请增减题目数量
              </Text>
            )}
          </Space>
          <Space>
            <Button
              icon={<PlusOutlined />}
              // 空行直接加（appendRows 会跳过题干为空的行，那是给解析/生成结果去空用的）
              onClick={() => setRows((prev) => [...prev, newRow({ question: '', answer: '', source: '手工录入', type: 'qa' })])}
            >
              手工录入
            </Button>
            <Button danger disabled={checkedKeys.length === 0} icon={<DeleteOutlined />} onClick={() => removeRows(checkedKeys)}>
              删除选中{checkedKeys.length > 0 ? `（${checkedKeys.length}）` : ''}
            </Button>
          </Space>
        </div>
        <Table
          rowKey="key"
          size="small"
          dataSource={rows}
          columns={pickedColumns}
          rowSelection={{ selectedRowKeys: checkedKeys, onChange: (keys) => setCheckedKeys(keys) }}
          pagination={false}
          scroll={{ y: 240 }}
          locale={{ emptyText: '还没有选题：从上面选，或点「手工录入」' }}
        />
        {hasBankable && canExam && (
          <Checkbox checked={saveToBank} onChange={(e) => setSaveToBank(e.target.checked)}>
            同时存入题库（带编号的按编号、其余按培训主题归类，下次可以直接从题库选；题库里已有的不重复入库）
          </Checkbox>
        )}
        </div>
      )}
    </Modal>
  )
}
