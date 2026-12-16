'use client'

import CandidateAnalysisReportCard from './CandidateAnalysisReportCard'
import InterviewScheduleModal from './InterviewScheduleModal'

import { useState, useEffect, useCallback, useRef } from 'react'
import { useRouter, useSearchParams } from 'next/navigation'
import {
  App, Button, Descriptions, Tag, Spin, Select, Input, Tabs,
  Form, Modal, Card, InputNumber, Empty, Space, Upload, Rate, Popconfirm, Tooltip,
} from 'antd'
import {
  ArrowLeftOutlined, ArrowUpOutlined, ArrowDownOutlined,
  EditOutlined, SaveOutlined, CloseOutlined, PlusOutlined,
  CheckCircleOutlined, CheckCircleFilled, SendOutlined,
  FileSearchOutlined, AuditOutlined, UserAddOutlined, BarChartOutlined, ClockCircleOutlined,
} from '@ant-design/icons'
import type { Candidate, Interview, InterviewFeedback, OnboardingTask } from '@/types/hr'
import { parseResumeAction } from '@/lib/api/hr'
import {
  updateCandidateAction, updateCandidateRecommendationLevelAction,
  transitionCandidateStatus,
  updateInterview, deleteInterview, pushInterviewScore,
  saveInterviewFeedback, fetchInterviewFeedback,
  pushCandidateReview, decideCandidateReview, pushOnboardingReview,
  fetchCandidateInterviews,
  fetchCandidateReviews,
  onboardCandidate, fetchResumePreview,
  fetchOnboardingTasks, updateOnboardingTask,
  fetchCandidateAnalysisReports, generateCandidateAnalysisReport,
  fetchEmployeesAction, screenCandidateAction, fetchJobRequirements,
} from '@/actions/hr'
import { base64ToObjectUrl, candidateStatusColor, INTERVIEW_STATUS_TAG_COLORS, RECOMMENDATION_LEVEL_TAG_COLORS } from '@/lib/hr'
import { usePermission } from '@/hooks/usePermission'

// 面试前筛简历阶段：AI 简历初筛按钮只在这些状态显示（与 RecruitmentClient 对齐；进入面试后以胜任度分析报告为准）
const SCREENING_PHASE_STATUSES = new Set(['待筛选', '已筛选', '待部门审核'])

interface CandidateDetailClientProps {
  candidate: Candidate
  /** 写操作后重新拉取候选人（页面级 state 由 [id]/page.tsx 持有），返回最新数据 */
  onReload?: () => Promise<Candidate | null | undefined>
}

export default function CandidateDetailClient({ candidate, onReload }: CandidateDetailClientProps) {
  const router = useRouter()
  // ?tab=interviews/onboarding：外部（如面试总览行）直达指定 Tab，免去进页再手切
  const searchParams = useSearchParams()
  const initialTab = searchParams.get('tab') === 'interviews' || searchParams.get('tab') === 'onboarding'
    ? searchParams.get('tab')! : undefined
  // 页签受控：点「上一条 / 下一条」时保持在当前页签（此前是非受控的 defaultActiveKey，切换候选人会跳回「基本信息」）
  const [activeTab, setActiveTab] = useState<string>(initialTab ?? 'info')
  // 上下条切换时带上的页签参数（基本信息是默认页签，不带参数）
  const tabParam = activeTab === 'info' ? '' : `?tab=${activeTab}`
  const { message } = App.useApp()
  // 招聘管理权限：人事专员可操作全流程；用人部门负责人（审核人）仅查看 + 同意/驳回
  const { hasPermission } = usePermission()
  const canManage = hasPermission('hr:recruitment:manage')
  const [pdfLoading, setPdfLoading] = useState(true)
  const [pdfError, setPdfError] = useState(false)
  const [pdfErrorMsg, setPdfErrorMsg] = useState('')
  const [pdfUrl, setPdfUrl] = useState<string | null>(null)
  // 换简历后自增，让下面的预览 effect 重新取 PDF（同一个候选人 id，光靠 id 变化不会触发）
  const [pdfVersion, setPdfVersion] = useState(0)

  // 简历 PDF 通过 Server Action 获取（不经 /api rewrite 代理），转 blob URL 嵌入 iframe
  useEffect(() => {
    let objectUrl: string | null = null
    fetchResumePreview(candidate.id)
      .then((r) => {
        objectUrl = base64ToObjectUrl(r.base64, 'application/pdf')
        setPdfUrl(objectUrl)
      })
      .catch((err: any) => {
        setPdfErrorMsg(
          err?.message?.includes('无简历文件')
            ? '简历文件缺失，请重新上传'
            : '简历加载失败'
        )
        setPdfError(true)
        setPdfLoading(false)
      })
    return () => { if (objectUrl) window.URL.revokeObjectURL(objectUrl) }
  }, [candidate.id, pdfVersion])
  const [recommendationLevel, setRecommendationLevel] = useState(candidate.recommendation_level || '')

  // 写操作后刷新候选人：此前各处调 router.refresh()，但候选人数据在页面级 state 里，
  // refresh 不会重新拉取——状态流转、转入职、保存修改之后页面显示的仍是旧数据
  const refreshCandidate = useCallback(async () => {
    const fresh = await onReload?.()
    // 推荐等级是本地 state（初值取自进入页面时的候选人），需随新数据同步，否则 AI 初筛后按钮仍可重复触发
    if (fresh) setRecommendationLevel(fresh.recommendation_level || '')
  }, [onReload])
  const [updating, setUpdating] = useState(false)
  const [navContext, setNavContext] = useState<{ ids: string[]; currentIndex: number } | null>(null)
  const [isEditing, setIsEditing] = useState(false)
  const [formData, setFormData] = useState({
    position: candidate.position || '',
    gender: candidate.gender || '',
    school: candidate.school || '',
    education: candidate.education || '',
    major: candidate.major || '',
    phone: candidate.phone || '',
    email: candidate.email || '',
    expected_salary: candidate.expected_salary || '',
    current_company: candidate.current_company || '',
    work_years: candidate.work_years ?? undefined as number | undefined,
    notes: candidate.notes || '',
  })
  const [saving, setSaving] = useState(false)

  // 面试相关状态
  const [interviews, setInterviews] = useState<Interview[]>([])
  const [analysisReports, setAnalysisReports] = useState<any[]>([])
  const [reportGeneratingId, setReportGeneratingId] = useState<string | null>(null)
  const [interviewsLoading, setInterviewsLoading] = useState(false)
  // 安排/编辑面试走共享弹窗 InterviewScheduleModal（表单与冲突处理内聚在组件里）
  const [scheduleOpen, setScheduleOpen] = useState(false)
  const [scheduleEditing, setScheduleEditing] = useState<Interview | null>(null)
  const [completingId, setCompletingId] = useState<string | null>(null)
  // 推送评分卡（发飞书表单卡给面试官本人，提交后回写面试评价并通知 HR）
  const [scorePushingId, setScorePushingId] = useState<string | null>(null)

  // 人工面试评价（区别于 AI 胜任度报告：面试官结构化打分 + 结论）
  const FEEDBACK_DIMENSIONS = ['专业能力', '沟通表达', '岗位匹配', '发展潜力']
  const [feedbacks, setFeedbacks] = useState<Record<string, InterviewFeedback>>({})
  const [feedbackModalOpen, setFeedbackModalOpen] = useState(false)
  const [feedbackInterview, setFeedbackInterview] = useState<Interview | null>(null)
  const [feedbackSaving, setFeedbackSaving] = useState(false)
  const [feedbackForm] = Form.useForm()

  // AI评估状态

  // 入职任务状态
  const [onboardingTasks, setOnboardingTasks] = useState<OnboardingTask[]>([])
  const [tasksLoading, setTasksLoading] = useState(false)
  const tasksLoadedRef = useRef(false)
  // 任务是否已加载过（渲染用；ref 不能在渲染期读取）。页签标题在加载前只写「入职任务」，不显示误导的 0/0
  const [tasksLoaded, setTasksLoaded] = useState(false)

  // force=true 时跳过「已加载」短路（点「刷新」强制重拉）
  const loadOnboardingTasks = useCallback(async (force = false) => {
    if (tasksLoadedRef.current && !force) return
    setTasksLoading(true)
    try { const r = await fetchOnboardingTasks(candidate.id); setOnboardingTasks(r.data || []) } catch { /* 仅已入职候选人有任务 */ }
    finally { setTasksLoading(false); tasksLoadedRef.current = true; setTasksLoaded(true) }
  }, [candidate.id])

  // 状态流转
  const [statusUpdating, setStatusUpdating] = useState(false)

  // 推送审核
  const [pushModalOpen, setPushModalOpen] = useState(false)
  const [pushForm] = Form.useForm()
  const [pushLoading, setPushLoading] = useState(false)
  const [reviewLoading, setReviewLoading] = useState(false)
  // 审核记录（推给了谁/备注/结果）
  const [reviews, setReviews] = useState<any[]>([])

  const loadReviews = useCallback(async () => {
    try {
      const r = await fetchCandidateReviews(candidate.id)
      setReviews(r.data || [])
    } catch { /* 审核记录加载失败不阻塞页面 */ }
  }, [candidate.id])

  useEffect(() => { loadReviews() }, [loadReviews])

  // 一键入职
  const [onboardLoading, setOnboardLoading] = useState(false)

  const handleOnboard = async () => {
    Modal.confirm({
      title: '确认入职',
      content: `确定将「${candidate.name}」转为入职员工？系统将自动创建入职记录。`,
      onOk: async () => {
        setOnboardLoading(true)
        try {
          const d = await onboardCandidate(candidate.id)
          message.success(`入职成功！工号：${d.data?.employee_number || ''}`)
          void refreshCandidate()
        } catch (err: any) { message.error(err.message || '入职失败') }
        finally { setOnboardLoading(false) }
      },
    })
  }

  useEffect(() => {
    const raw = sessionStorage.getItem('candidate_list_context')
    if (raw) {
      try {
        const parsed = JSON.parse(raw)
        if (parsed.ids?.includes(candidate.id)) setNavContext(parsed)
      } catch { /* ignore */ }
    }
  }, [candidate.id])

  useEffect(() => {
    const timer = setTimeout(() => { if (pdfLoading) { setPdfError(true); setPdfLoading(false) } }, 30000)
    return () => clearTimeout(timer)
  }, [pdfLoading])

  const loadInterviews = useCallback(async () => {
    setInterviewsLoading(true)
    try {
      const r = await fetchCandidateInterviews(candidate.id)
      setInterviews(r.data || [])
      // AI 评估已统一到胜任度报告：加载面试时一并拉最新报告列表
      fetchCandidateAnalysisReports(candidate.id)
        .then((d) => setAnalysisReports(d.data || []))
        .catch(() => {})
      // 人工评价并行拉取（每场一条）
      const fbResults = await Promise.allSettled(
        (r.data || []).map((iv: Interview) => fetchInterviewFeedback(iv.id))
      )
      fbResults.forEach((res, i) => {
        if (res.status === 'fulfilled' && res.value.data) {
          const iv = (r.data || [])[i]
          setFeedbacks(prev => ({ ...prev, [iv.id]: res.value.data }))
        }
      })
    } catch (err: any) {
      console.error('加载面试列表失败:', err)
      message.error('加载面试列表失败: ' + (err.message || '未知错误'))
      setInterviews([])
    }
    finally { setInterviewsLoading(false) }
  }, [candidate.id, message])

  useEffect(() => { loadInterviews() }, [loadInterviews])

  const handlePrev = () => {
    if (!navContext) return
    const prevIndex = navContext.currentIndex - 1
    const prevId = navContext.ids[prevIndex]
    if (prevId) {
      sessionStorage.setItem('candidate_list_context', JSON.stringify({ ...navContext, currentIndex: prevIndex }))
      router.push(`/hr/recruitment/${prevId}${tabParam}`)
    }
  }

  const handleNext = () => {
    if (!navContext) return
    const nextIndex = navContext.currentIndex + 1
    const nextId = navContext.ids[nextIndex]
    if (nextId) {
      sessionStorage.setItem('candidate_list_context', JSON.stringify({ ...navContext, currentIndex: nextIndex }))
      router.push(`/hr/recruitment/${nextId}${tabParam}`)
    }
  }

  // AI 初筛：直接用该候选人已存档的简历按关联岗位打分（免重复上传）
  const [screening, setScreening] = useState(false)
  const handleScreenCandidate = async () => {
    setScreening(true)
    try {
      const r = await screenCandidateAction(candidate.id)
      if (!r.ok) { message.error(r.error); return }
      message.success(`AI 初筛完成：${r.data.recommendation}（胜任度 ${r.data.total_score}/100）`)
      void refreshCandidate()
    } catch (err: any) { message.error(err.message || 'AI 初筛失败') }
    finally { setScreening(false) }
  }

  const handleUpdateRecommendation = async (value: string) => {
    if (!value) return
    setUpdating(true)
    try { await updateCandidateRecommendationLevelAction(candidate.id, value); setRecommendationLevel(value); message.success('推荐等级更新成功') }
    catch (err: any) { message.error(err.message || '更新失败') }
    finally { setUpdating(false) }
  }

  const handleSave = async () => {
    setSaving(true)
    try {
      await updateCandidateAction(candidate.id, {
        position: formData.position,
        gender: formData.gender || undefined,
        school: formData.school || undefined,
        education: formData.education || undefined,
        major: formData.major || undefined,
        phone: formData.phone || undefined,
        email: formData.email || undefined,
        expected_salary: formData.expected_salary || undefined,
        current_company: formData.current_company || undefined,
        work_years: formData.work_years,
        notes: formData.notes || undefined,
      })
      message.success('保存成功'); setIsEditing(false); void refreshCandidate()
    } catch (err: any) { message.error(err.message || '保存失败') }
    finally { setSaving(false) }
  }

  const handleCancel = () => {
    setFormData({
      position: candidate.position || '', gender: candidate.gender || '',
      school: candidate.school || '', education: candidate.education || '',
      major: candidate.major || '', phone: candidate.phone || '',
      email: candidate.email || '', expected_salary: candidate.expected_salary || '',
      current_company: candidate.current_company || '',
      work_years: candidate.work_years ?? undefined,
      notes: candidate.notes || '',
    })
    setIsEditing(false)
  }

  // 面试操作：安排/编辑弹窗内聚在共享 InterviewScheduleModal；
  // 标记完成是一键操作（Popconfirm 防误触——「已完成」是终态不可回退）
  const handleMarkComplete = async (id: string) => {
    setCompletingId(id)
    try {
      await updateInterview(id, { status: '已完成' })
      message.success('面试已标记完成；候选人无剩余轮次时将自动推进到「已面试」')
      loadInterviews()
      void refreshCandidate()  // 候选人状态可能自动推进，头部状态需同步刷新
    } catch (err: any) { message.error(err.message || '操作失败') }
    finally { setCompletingId(null) }
  }

  // 推送评分卡：面试官在飞书卡上提交四维打分+结论，直接回写「面试评价」并通知发起 HR
  const handlePushScore = async (iv: Interview) => {
    setScorePushingId(iv.id)
    try {
      const r: any = await pushInterviewScore(iv.id)
      message.success(r?.message || `评分卡已发送给面试官 ${iv.interviewer}`)
      loadInterviews()
    } catch (err: any) { message.error(err.message || '推送失败') }
    finally { setScorePushingId(null) }
  }

  const openFeedbackModal = (iv: Interview) => {
    setFeedbackInterview(iv)
    const existing = feedbacks[iv.id]
    const dims: Record<string, { score?: number; comment?: string }> = {}
    FEEDBACK_DIMENSIONS.forEach((name) => {
      const d = existing?.dimensions?.find((x) => x.name === name)
      dims[name] = { score: d?.score, comment: d?.comment }
    })
    feedbackForm.setFieldsValue({
      evaluator: existing?.evaluator || iv.interviewer || '',
      dims,
      overall_comment: existing?.overall_comment || '',
      result: existing?.result,
    })
    setFeedbackModalOpen(true)
  }

  const handleSaveFeedback = async () => {
    if (!feedbackInterview) return
    const v = await feedbackForm.validateFields()
    setFeedbackSaving(true)
    try {
      const res = await saveInterviewFeedback(feedbackInterview.id, {
        evaluator: v.evaluator,
        result: v.result,
        overall_comment: v.overall_comment || undefined,
        dimensions: FEEDBACK_DIMENSIONS
          .map((name) => ({
            name,
            score: v.dims?.[name]?.score ?? 0,
            comment: v.dims?.[name]?.comment || undefined,
          }))
          .filter((d) => d.score > 0 || d.comment),
      })
      setFeedbacks(prev => ({ ...prev, [feedbackInterview.id]: res.data }))
      message.success('面试评价已保存')
      setFeedbackModalOpen(false)
    } catch (err: any) { message.error(err.message || '保存失败') }
    finally { setFeedbackSaving(false) }
  }

  const handleDeleteInterview = async (id: string) => {
    Modal.confirm({ title: '确认取消', content: '取消此面试安排？', onOk: async () => { try { await deleteInterview(id); message.success('已取消'); loadInterviews() } catch (err: any) { message.error(err.message || '操作失败') } } })
  }

  const handleGenerateReport = async (interviewId: string) => {
    setReportGeneratingId(interviewId)
    try {
      const r = await generateCandidateAnalysisReport(candidate.id, interviewId)
      if (!r.ok) { message.error(r.error); return }
      message.success(r.message)
      const d = await fetchCandidateAnalysisReports(candidate.id)
      setAnalysisReports(d?.data || [])
    } catch (err: any) {
      message.error(err.message || '生成报告失败')
    } finally {
      setReportGeneratingId(null)
    }
  }

  // 状态流转
  const handleStatusTransition = async (newStatus: string) => {
    setStatusUpdating(true)
    try {
      await transitionCandidateStatus(candidate.id, { status: newStatus })
      message.success(`状态已变更为「${newStatus}」`)
      void refreshCandidate()
    } catch (err: any) { message.error(err.message || '操作失败') }
    finally { setStatusUpdating(false) }
  }

  const recommendationOptions = [
    { value: '强烈推荐', label: '强烈推荐' }, { value: '推荐', label: '推荐' },
    { value: '待定', label: '待定' }, { value: '不推荐', label: '不推荐' },
  ]
  const statusTransitions: Record<string, string[]> = {
    '待筛选': ['已筛选', '已拒绝'],
    '已筛选': ['待部门审核', '已拒绝'],
    '待部门审核': ['面试中', '已拒绝'],
    '面试中': ['已面试', '已拒绝'],
    '已面试': ['录用中', '已拒绝'],
    '录用中': ['已录用', '已拒绝'],
    '已录用': ['待入职审批', '已拒绝'],
    // 已入职只能通过「入职操作」完成（创建入职记录/工号/子任务），不放裸流转
    '待入职审批': ['已录用', '已拒绝'],
  }
  // 审核人选择器：远程搜索在职员工（值存姓名，发卡按姓名查人）；空关键字=默认前 20 人
  const [reviewerOptions, setReviewerOptions] = useState<{ value: string; label: string }[]>([])
  const [reviewerSearching, setReviewerSearching] = useState(false)
  const reviewerSearchSeq = useRef(0)
  const searchReviewerOptions = async (keyword: string) => {
    const seq = ++reviewerSearchSeq.current
    setReviewerSearching(true)
    try {
      const d = await fetchEmployeesAction({ status: '在职', keyword, page: 1, page_size: 20 })
      if (seq !== reviewerSearchSeq.current) return  // 过期响应丢弃
      setReviewerOptions(((d?.data as any)?.items || (d?.data as any) || []).map((e: any) => ({
        value: e.name,
        label: `${e.name}（${e.employee_number || ''}）`,
      })))
    } catch (err: any) {
      // 静默空列表会让下拉"无人可选"无从排查，失败要透出
      message.error(err?.message || '员工搜索失败，请稍后重试')
    }
    finally { if (seq === reviewerSearchSeq.current) setReviewerSearching(false) }
  }

  // 补传/更新简历：解析 PDF → 更新 resume_url → 刷新预览
  const handleResumeUpload = async (file: File) => {
    const fd = new FormData()
    fd.append('resume', file)
    try {
      const r = await parseResumeAction(fd)
      const path = (r?.data as any)?.resume_file_path || (r as any)?.resume_file_path
      if (!path) throw new Error('简历解析失败，未返回文件路径')
      await updateCandidateAction(candidate.id, { resume_url: path })
      message.success('简历已更新')
      // 局部刷新：重取 PDF 预览 + 重拉候选人（此前整页 reload，当前页签与已加载的面试记录全部丢失）
      setPdfLoading(true)
      setPdfError(false)
      setPdfVersion((v) => v + 1)
      void refreshCandidate()
    } catch (err: any) { message.error(err.message || '上传失败') }
    return false // 阻止 Upload 默认上传
  }

  // 发起入职审批（已录用状态 → 推送入职审批，审核人同意后由 HR 转为入职员工）
  const handlePushOnboarding = () => {
    Modal.confirm({
      title: '发起入职审批',
      content: '将把该候选人推送至入职审批流程，确认？',
      okText: '确认发起',
      onOk: async () => {
        try {
          await pushOnboardingReview(candidate.id, { pushed_by: 'HR' })
          message.success('已发起入职审批')
          void refreshCandidate(); loadReviews()
        } catch (err: any) { message.error(err.message || '发起失败') }
      },
    })
  }

  // 打开推送弹窗：预填岗位需求上配置的负责人（可改选），同时预载一批在职员工供直接选择
  const [jdOwnerPrefill, setJdOwnerPrefill] = useState<string | null>(null)
  const openPushModal = () => {
    pushForm.resetFields()
    setJdOwnerPrefill(null)
    setPushModalOpen(true)
    void searchReviewerOptions('')  // 下拉默认展示前 20 名在职员工，不必先输入关键字
    if (!candidate.job_requirement_id) return
    fetchJobRequirements()
      .then(r => {
        const jd = (r.data || []).find((j: any) => j.id === candidate.job_requirement_id)
        if (jd?.owner) setJdOwnerPrefill(jd.owner)
      })
      .catch(() => { /* 预填失败不影响手动搜索 */ })
  }

  // Modal 打开且拿到岗位负责人后填入表单（Form 需随 Modal 挂载后才能 setFieldsValue）
  useEffect(() => {
    if (!pushModalOpen || !jdOwnerPrefill) return
    pushForm.setFieldsValue({ reviewer: jdOwnerPrefill })
    // 负责人置顶并保留已加载的候选列表，避免覆盖成只剩一项
    setReviewerOptions(prev => [
      { value: jdOwnerPrefill, label: `${jdOwnerPrefill}（岗位负责人）` },
      ...prev.filter(o => o.value !== jdOwnerPrefill),
    ])
  }, [pushModalOpen, jdOwnerPrefill, pushForm])

  // 推送审核操作
  const handlePushReview = async () => {
    const v = await pushForm.validateFields()
    setPushLoading(true)
    try {
      await pushCandidateReview(candidate.id, { pushed_by: 'HR', push_note: v.push_note, reviewer: v.reviewer || undefined })
      message.success('已推送至用人部门审核')
      setPushModalOpen(false); pushForm.resetFields()
      void refreshCandidate(); loadReviews()
    } catch (err: any) { message.error(err.message || '推送失败') }
    finally { setPushLoading(false) }
  }

  const handleDecideReview = async (decision: string) => {
    let comment = ''
    if (decision === '已拒绝') {
      // 不合适时需要填写原因
      Modal.confirm({
        title: '确认不合适',
        content: (
          <div className="mt-2">
            <div className="text-sm mb-1">请填写不合适原因：</div>
            <Input.TextArea id="reject-reason" rows={3} placeholder="简述不合适原因" />
          </div>
        ),
        onOk: async () => {
          const input = document.getElementById('reject-reason') as HTMLTextAreaElement
          comment = input?.value || ''
          if (!comment.trim()) { message.warning('请填写原因'); return Promise.reject() }
          await doDecide(decision, comment)
        },
      })
    } else {
      await doDecide(decision)
    }
  }

  const doDecide = async (decision: string, comment?: string) => {
    setReviewLoading(true)
    try {
      await decideCandidateReview(candidate.id, { decision, review_comment: comment })
      message.success(decision === '已同意' ? '已同意面试' : '已标记为不合适')
      void refreshCandidate(); loadReviews()
    } catch (err: any) { message.error(err.message || '操作失败') }
    finally { setReviewLoading(false) }
  }

  const nextStatuses = statusTransitions[candidate.status || ''] || []
  // 当前待处理的审核（部门审核或入职审批），用于展示推给了谁
  const pendingReview = reviews.find(r => r.status === '待审核') || null

  // ─── 基本信息 Tab ───
  // 两栏各占固定视口高度、各自滚动：偏移量按「顶部导航 64 + 页头 + 页签 + 间距」估算；
  // 此前偏移只留 180px，比实际 chrome 小，页面与信息栏会出现双滚动条
  const infoTab = (
    <div className="flex gap-4" style={{ height: 'calc(100vh - 262px)', minHeight: 460 }}>
      <div className="flex-[3] bg-white rounded-xl border border-[var(--color-hairline)] overflow-hidden relative">
        <Spin spinning={pdfLoading} className="absolute inset-0 z-10 flex items-center justify-center" />
        {pdfError && (
          <div className="absolute inset-0 z-20 flex flex-col items-center justify-center bg-white">
            <p className="text-gray-500 mb-4">{pdfErrorMsg || '简历加载失败'}</p>
            <Space>
              <Upload
                accept=".pdf"
                showUploadList={false}
                beforeUpload={handleResumeUpload}
              >
                <Button type="primary">上传简历</Button>
              </Upload>
              <Button onClick={() => window.location.reload()}>刷新页面</Button>
            </Space>
          </div>
        )}
        {pdfUrl && (
          <iframe src={pdfUrl} className="w-full h-full border-0"
            onLoad={() => setPdfLoading(false)} title="简历预览" />
        )}
      </div>
      <div className="flex-[2] bg-white rounded-xl border border-[var(--color-hairline)] p-6 overflow-auto">
        {/* 姓名 / 推荐等级 / 状态已在页面级页头常驻，这里只留操作区 */}
        <div className="flex items-center justify-end gap-2 mb-4">
          {isEditing ? (
            <>
              <Button icon={<SaveOutlined />} type="primary" loading={saving} onClick={handleSave}>保存修改</Button>
              <Button icon={<CloseOutlined />} onClick={handleCancel} disabled={saving}>取消</Button>
            </>
          ) : (
            <>
              {canManage && candidate.status === '已录用' && (
                <Button type="primary" icon={<AuditOutlined />} onClick={handlePushOnboarding}>
                  发起入职审批
                </Button>
              )}
              {canManage && candidate.status === '待入职审批' && (
                <>
                  <Button
                    type="primary" icon={<UserAddOutlined />}
                    loading={onboardLoading} onClick={handleOnboard}
                    title="入职审批通过后执行：建档并发起信息收集"
                  >
                    转为入职员工
                  </Button>
                  <Button danger onClick={() => handleDecideReview('已拒绝')}>驳回入职</Button>
                </>
              )}
              {canManage && (
                <Button icon={<EditOutlined />} onClick={() => setIsEditing(true)}>编辑</Button>
              )}
            </>
          )}
        </div>

        {/* 只读字段两列排：此前单列 12 行，768 高度下推荐等级和推送/流转操作都在折叠线以下 */}
        <Descriptions bordered size="small" column={{ xs: 1, md: 2 }}>
          <Descriptions.Item label="应聘职位">
            {isEditing ? <Input value={formData.position} onChange={e => setFormData({ ...formData, position: e.target.value })} /> : (candidate.position || '-')}
          </Descriptions.Item>
          <Descriptions.Item label="手机">
            {isEditing ? <Input value={formData.phone} onChange={e => setFormData({ ...formData, phone: e.target.value })} /> : (candidate.phone || '-')}
          </Descriptions.Item>
          <Descriptions.Item label="邮箱">
            {isEditing ? <Input value={formData.email} onChange={e => setFormData({ ...formData, email: e.target.value })} /> : (candidate.email || '-')}
          </Descriptions.Item>
          <Descriptions.Item label="性别">
            {isEditing ? <Input value={formData.gender} onChange={e => setFormData({ ...formData, gender: e.target.value })} /> : (candidate.gender || '-')}
          </Descriptions.Item>
          <Descriptions.Item label="学校">
            {isEditing ? <Input value={formData.school} onChange={e => setFormData({ ...formData, school: e.target.value })} /> : (candidate.school || '-')}
          </Descriptions.Item>
          <Descriptions.Item label="学历">{isEditing ? <Input value={formData.education} onChange={e => setFormData({ ...formData, education: e.target.value })} /> : <Tag color="blue">{candidate.education || '-'}</Tag>}</Descriptions.Item>
          <Descriptions.Item label="专业">
            {isEditing ? <Input value={formData.major} onChange={e => setFormData({ ...formData, major: e.target.value })} /> : (candidate.major || '-')}
          </Descriptions.Item>
          <Descriptions.Item label="当前公司">
            {isEditing ? <Input value={formData.current_company} onChange={e => setFormData({ ...formData, current_company: e.target.value })} /> : (candidate.current_company || '-')}
          </Descriptions.Item>
          <Descriptions.Item label="工作年限">
            {isEditing ? <InputNumber value={formData.work_years} onChange={v => setFormData({ ...formData, work_years: v ?? undefined })} style={{ width: '100%' }} /> : (candidate.work_years != null ? `${candidate.work_years}年` : '-')}
          </Descriptions.Item>
          <Descriptions.Item label="期望薪资">
            {isEditing ? <Input value={formData.expected_salary} onChange={e => setFormData({ ...formData, expected_salary: e.target.value })} /> : (candidate.expected_salary || '-')}
          </Descriptions.Item>
          <Descriptions.Item label="Offer状态">{candidate.offer_status ? <Tag color={candidate.offer_status === '已接受' ? 'green' : candidate.offer_status === '已拒绝' ? 'red' : 'blue'}>{candidate.offer_status}</Tag> : <span className="text-gray-400">未发送</span>}</Descriptions.Item>
          <Descriptions.Item label="备注">
            {isEditing ? <Input.TextArea value={formData.notes} onChange={e => setFormData({ ...formData, notes: e.target.value })} rows={2} /> : (candidate.notes || '-')}
          </Descriptions.Item>
          {candidate.match_report && (
            <Descriptions.Item label="AI匹配报告">
              <div className="text-sm whitespace-pre-wrap">{candidate.match_report}</div>
            </Descriptions.Item>
          )}
        </Descriptions>

        <div className="mt-6 pt-4 border-t border-gray-100 space-y-4">
          <div>
            <h3 className="text-sm font-medium mb-2">推荐等级</h3>
            <Select style={{ width: '100%' }} placeholder="选择推荐等级" value={recommendationLevel || undefined}
              onChange={handleUpdateRecommendation} options={recommendationOptions} loading={updating} />
            {candidate.resume_url && candidate.job_requirement_id && canManage && !recommendationLevel && SCREENING_PHASE_STATUSES.has(candidate.status || '') && (
              <Button className="mt-2" block icon={<FileSearchOutlined />}
                loading={screening}
                onClick={handleScreenCandidate}
                title="面试前：按已存简历+岗位JD AI 打分，结果写入推荐等级与匹配报告">
                AI 初筛
              </Button>
            )}
          </div>
          {/* 推送审核：已筛选状态时显示（HR 操作） */}
          {candidate.status === '已筛选' && canManage && (
            <div className="mt-2">
              <Button type="primary" icon={<SendOutlined />} onClick={openPushModal}>
                推送给用人部门审核
              </Button>
            </div>
          )}
          {/* 审核决策：待部门审核时显示 */}
          {candidate.status === '待部门审核' && (
            <div className="mt-2 p-3 rounded bg-orange-50 border border-orange-200">
              <div className="text-sm font-medium text-orange-700 mb-2">
                <ClockCircleOutlined style={{ color: 'var(--color-warning)' }} /> 待用人部门审核{pendingReview?.reviewer ? `（审核人：${pendingReview.reviewer}）` : ''}
              </div>
              <div className="flex gap-2">
                <Button type="primary" icon={<CheckCircleOutlined />}
                  loading={reviewLoading} onClick={() => handleDecideReview('已同意')}>
                  同意面试
                </Button>
                <Button danger loading={reviewLoading} onClick={() => handleDecideReview('已拒绝')}>
                  不合适
                </Button>
              </div>
            </div>
          )}
          {/* 审核记录：历次推送详情（部门审核/入职审批） */}
          {reviews.length > 0 && (
            <div>
              <h3 className="text-sm font-medium mb-2">审核记录</h3>
              <div className="space-y-2">
                {reviews.map(rv => (
                  <div key={rv.id} className={`p-2.5 rounded border text-xs space-y-1 ${rv.status === '待审核' ? 'bg-orange-50 border-orange-200' : 'bg-gray-50 border-gray-100'}`}>
                    <div className="flex items-center justify-between">
                      <span className="font-medium">{rv.review_type || '部门审核'}</span>
                      <Tag color={rv.status === '已同意' ? 'green' : rv.status === '已拒绝' ? 'red' : 'orange'} style={{ fontSize: 10, margin: 0 }}>
                        {rv.status}
                      </Tag>
                    </div>
                    <div className="text-gray-500">
                      推送给 <span className="text-gray-700 font-medium">{rv.reviewer || '-'}</span>
                      {' '}· {rv.pushed_by || '-'} 推送于 {rv.created_at?.slice(0, 10) || '-'}
                    </div>
                    {rv.push_note && <div className="text-blue-600">备注：{rv.push_note}</div>}
                    {rv.review_comment && <div className="text-gray-600">审核意见：{rv.review_comment}</div>}
                  </div>
                ))}
              </div>
            </div>
          )}
          {canManage && nextStatuses.length > 0 && (
            <div>
              <h3 className="text-sm font-medium mb-2">状态流转</h3>
              <div className="flex gap-2">
                {nextStatuses.map(s => (
                  <Button key={s} size="small" loading={statusUpdating} onClick={() => handleStatusTransition(s)}>{s}</Button>
                ))}
              </div>
            </div>
          )}
        </div>
      </div>
    </div>
  )

  // ─── 面试记录 Tab：按轮次（初试/复试/终试）分子标签，报告跟轮次走 ───
  const renderInterviewCard = (iv: Interview) => (
    <Card key={iv.id} size="small" title={
      <div className="flex items-center gap-2">
        <Tag color={INTERVIEW_STATUS_TAG_COLORS[iv.status || ''] || 'default'}>{iv.status}</Tag>
        <span>{iv.interview_type}</span>
        <span className="text-gray-400 text-xs">
          {iv.interview_date || '时间待定'}
          {iv.start_time ? ` ${iv.start_time.slice(0, 5)}${iv.end_time ? `-${iv.end_time.slice(0, 5)}` : ''}` : ''}
        </span>
        {iv.calendar_event_id && <Tag color="purple" className="text-xs">日历已同步</Tag>}
        {feedbacks[iv.id] && (
          <Tag color={feedbacks[iv.id].result === '通过' ? 'green' : feedbacks[iv.id].result === '不通过' ? 'red' : 'orange'} className="text-xs">
            评价：{feedbacks[iv.id].result}
          </Tag>
        )}
        {/* 已推送评分卡但面试官还没提交（评价 Tag 出现即替代此提示） */}
        {!feedbacks[iv.id] && iv.score_pushed_at && (
          <Tag color="geekblue" className="text-xs">已推送评分 · 待面试官提交</Tag>
        )}
      </div>
    } extra={
      <div className="flex gap-1">
        {(iv.status === '待安排' || iv.status === '已安排') && (
          <Popconfirm
            title="标记为已完成？"
            description="完成后不可回退；候选人无剩余轮次时将自动推进到「已面试」"
            onConfirm={() => handleMarkComplete(iv.id)} okText="确认完成" cancelText="再等等"
          >
            <Button size="small" type="primary" ghost loading={completingId === iv.id}>标记完成</Button>
          </Popconfirm>
        )}
        {/* 推送评分卡给面试官本人（飞书内提交打分，免 HR 代填）；已有人工评价后不再推 */}
        {iv.interviewer && !feedbacks[iv.id] && iv.status !== '已取消' && (
          <Button size="small"
            loading={scorePushingId === iv.id}
            title={`向面试官 ${iv.interviewer} 私发评分表单卡：四维打分+结论，提交后自动写入面试评价并通知你`}
            onClick={() => handlePushScore(iv)}>
            {iv.score_pushed_at ? '重推评分' : '推送评分'}
          </Button>
        )}
        <Button size="small" onClick={() => { setScheduleEditing(iv); setScheduleOpen(true) }}>编辑</Button>
        <Button size="small" onClick={() => openFeedbackModal(iv)}>面试评价</Button>
        {/* 已有逐字稿/备注 = 面试已实际进行过，不再提供取消入口 */}
        {!(iv.transcript_text || iv.notes) && (
          <Button size="small" danger onClick={() => handleDeleteInterview(iv.id)}>取消面试</Button>
        )}
      </div>
    }>
      <Descriptions size="small" column={2}>
        <Descriptions.Item label="面试官">{iv.interviewer || '-'}</Descriptions.Item>
        <Descriptions.Item label="地点">{iv.location || '-'}</Descriptions.Item>
      </Descriptions>

      {/* 逐字稿输入区 */}
      <div className="mt-3">
        <div className="text-xs text-gray-500 mb-1">面试逐字稿（粘贴第三方转写文本）</div>
        <Input.TextArea
          rows={4}
          defaultValue={iv.transcript_text || ''}
          placeholder="粘贴面试逐字稿..."
          onBlur={async (e) => {
            const val = e.target.value
            if (val !== iv.transcript_text) {
              try {
                await updateInterview(iv.id, { transcript_text: val || undefined })
                message.success('逐字稿已保存，胜任度报告后台生成中')
                // 同步本地缓存，否则二次编辑同一文本时 diff 判断失真
                setInterviews(prev => prev.map(x => x.id === iv.id ? { ...x, transcript_text: val } : x))
              } catch (err: any) {
                message.error(err?.message || '逐字稿保存失败，请重试')
              }
            }
          }}
        />
      </div>

      {/* AI 评估已统一到胜任度报告：单按钮生成，结果在下方报告区展示 */}
      <div className="mt-3 flex items-center gap-2 flex-wrap">
        {analysisReports.some((rep: any) => rep.interview_id === iv.id) && (
          <Tag color="success" icon={<CheckCircleFilled />} className="text-xs">AI 报告已生成</Tag>
        )}
        <Tooltip title={!(iv.transcript_text || iv.notes) ? '请先在下方填写面试记录' : undefined}>
          <Button
            icon={<BarChartOutlined />}
            loading={reportGeneratingId === iv.id}
            onClick={() => handleGenerateReport(iv.id)}
            disabled={!(iv.transcript_text || iv.notes)}
          >
            生成胜任度报告
          </Button>
        </Tooltip>
      </div>
    </Card>
  )

  // 轮次 Tab 内容：该轮全部面试卡 + 该轮关联的胜任度报告（按 interview_id 归组）
  const renderRoundPanel = (type: string) => {
    const roundIvs = interviews.filter(iv => iv.interview_type === type)
    const roundIds = new Set(roundIvs.map(iv => iv.id))
    const roundReports = analysisReports.filter((r: any) => roundIds.has(r.interview_id))
    return (
      <div className="space-y-4">
        {roundIvs.map(renderInterviewCard)}
        {roundReports.length > 0 && (
          <Card title="胜任度多维分析报告" className="mt-4">
            <div className="space-y-4">
              {roundReports.map((r: any) => (
                <div key={r.id} className="border-b border-[var(--color-hairline)] pb-3 last:border-b-0 last:pb-0">
                  <CandidateAnalysisReportCard
                    report={r}
                    candidateName={candidate.name}
                    candidatePosition={candidate.position || ''}
                  />
                </div>
              ))}
            </div>
          </Card>
        )}
      </div>
    )
  }

  const interviewTab = (
    <div className="space-y-4">
      <div className="flex justify-between items-center">
        <h3 className="text-lg font-medium">面试记录</h3>
        <Button type="primary" icon={<PlusOutlined />} onClick={() => { setScheduleEditing(null); setScheduleOpen(true) }}>安排面试</Button>
      </div>

      {interviewsLoading ? <Spin className="flex justify-center py-12" /> :
        interviews.length === 0 ? <Empty description="暂无面试记录" className="py-12" /> : (() => {
          // 轮次顺序固定（初试→复试→终试），数据里的其他类型殿后；只显示存在的轮次
          const KNOWN_ORDER = ['初试', '复试', '终试']
          const extra = [...new Set(interviews.map(iv => iv.interview_type).filter(Boolean) as string[])]
            .filter(t => !KNOWN_ORDER.includes(t))
          const types = [...KNOWN_ORDER.filter(t => interviews.some(iv => iv.interview_type === t)), ...extra]
          return (
            <Tabs items={types.map(t => ({
              key: t,
              label: `${t} (${interviews.filter(iv => iv.interview_type === t).length})`,
              children: renderRoundPanel(t),
            }))} />
          )
        })()
      }

      {/* 人工面试评价 Modal */}
      <Modal title={feedbackInterview ? `面试评价 —— ${feedbackInterview.interview_type}` : '面试评价'}
        open={feedbackModalOpen}
        onCancel={() => setFeedbackModalOpen(false)} onOk={handleSaveFeedback} confirmLoading={feedbackSaving}>
        <Form form={feedbackForm} layout="vertical">
          <Form.Item name="evaluator" label="评价人" rules={[{ required: true, message: '请填写评价人' }]}>
            <Input placeholder="默认面试官" />
          </Form.Item>
          {FEEDBACK_DIMENSIONS.map((name) => (
            <div key={name} className="mb-2">
              <div className="text-sm mb-1">{name}</div>
              <div className="flex gap-3 items-start">
                <Form.Item name={['dims', name, 'score']} noStyle>
                  <Rate />
                </Form.Item>
                <Form.Item name={['dims', name, 'comment']} noStyle className="flex-1">
                  <Input.TextArea rows={1} placeholder={`${name}评语（可选）`} />
                </Form.Item>
              </div>
            </div>
          ))}
          <Form.Item name="overall_comment" label="总体评价"><Input.TextArea rows={3} /></Form.Item>
          <Form.Item name="result" label="面试结论" rules={[{ required: true, message: '请选择面试结论' }]}>
            <Select options={[
              { label: '通过', value: '通过' },
              { label: '待定', value: '待定' },
              { label: '不通过', value: '不通过' },
            ]} />
          </Form.Item>
        </Form>
      </Modal>

    </div>
  )

  // ─── 入职任务 Tab ───
  const onboardingTasksTab = (
    <div className="space-y-4">
      <div className="flex justify-between items-center">
        <h3 className="text-lg font-medium">入职任务</h3>
        <Button size="small" onClick={() => loadOnboardingTasks(true)}>刷新</Button>
      </div>
      {tasksLoading ? <Spin className="flex justify-center py-12" /> :
        onboardingTasks.length === 0 ? <Empty description="暂无入职任务（入职审批通过后自动创建）" className="py-12" /> :
          <div className="space-y-2">
            {onboardingTasks.map(task => {
              const isDone = task.status === '已完成'
              return (
                <Card key={task.id} size="small" className={isDone ? 'opacity-70' : ''}
                  style={{ borderRadius: 10, borderLeft: isDone ? '3px solid var(--color-success)' : '3px solid var(--color-warning)' }}>
                  <div className="flex items-center justify-between">
                    <div className="flex items-center gap-3">
                      <span className="text-base">{isDone ? <CheckCircleFilled style={{ color: 'var(--color-success)' }} /> : <ClockCircleOutlined style={{ color: 'var(--color-warning)' }} />}</span>
                      <div>
                        <div className="font-medium text-sm" style={{ color: 'var(--color-charcoal)' }}>{task.task_type}</div>
                        {task.completed_at && <div className="text-xs text-gray-400">完成于 {new Date(task.completed_at).toLocaleDateString('zh-CN')}{task.completed_by ? ` · ${task.completed_by}` : ''}</div>}
                        {task.notes && <div className="text-xs text-gray-400 mt-0.5">{task.notes}</div>}
                      </div>
                    </div>
                    <Button size="small" type={isDone ? 'default' : 'primary'}
                      onClick={async () => {
                        const newStatus = isDone ? '待完成' : '已完成'
                        try {
                          await updateOnboardingTask(candidate.id, task.id, { status: newStatus })
                          setOnboardingTasks(prev => prev.map(t => t.id === task.id ? { ...t, status: newStatus, completed_at: newStatus === '已完成' ? new Date().toISOString() : undefined } as OnboardingTask : t))
                          message.success(isDone ? '已重置' : '已完成')
                        } catch (err: any) { message.error(err.message || '操作失败') }
                      }}>
                      {isDone ? '重置' : '完成'}
                    </Button>
                  </div>
                </Card>
              )
            })}
          </div>
      }
    </div>
  )

  const tabItems = [
    { key: 'info', label: '基本信息', children: infoTab },
    // 面试记录/入职任务是 HR 操作区：用人部门负责人（仅审核）不展示
    ...(canManage ? [
      { key: 'interviews', label: `面试记录 (${interviews.length})`, children: interviewTab },
      { key: 'onboarding', label: tasksLoaded ? `入职任务 (${onboardingTasks.filter(t => t.status === '已完成').length}/${onboardingTasks.length})` : '入职任务', children: onboardingTasksTab },
    ] : []),
  ]

  // 无管理权限的角色没有「面试记录 / 入职任务」页签：网址带了这些页签时回落到基本信息
  const currentTab = tabItems.some(t => t.key === activeTab) ? activeTab : 'info'

  return (
    <div className="space-y-4">
      {/* 页面级页头：姓名 / 推荐等级 / 状态 / 应聘岗位常驻，切到「面试记录」等页签后也知道当前是谁
          （此前顶栏只有「返回列表 / 上一条 / 下一条」三个按钮，候选人信息全埋在基本信息页签里） */}
      <div className="flex items-center gap-3 flex-wrap">
        <Button icon={<ArrowLeftOutlined />} onClick={() => router.push('/hr/recruitment')}>返回</Button>
        <h1 className="text-[22px] font-semibold leading-tight text-[var(--color-charcoal)] m-0">{candidate.name}</h1>
        {recommendationLevel && (
          <Tag color={RECOMMENDATION_LEVEL_TAG_COLORS[recommendationLevel] || 'default'}>{recommendationLevel}</Tag>
        )}
        <Tag color={candidateStatusColor(candidate.status)}>{candidate.status || '未知'}</Tag>
        <span className="text-sm text-[var(--color-steel)]">
          {[candidate.position, candidate.department].filter(Boolean).join(' · ')}
        </span>
        {navContext && (
          <div className="ml-auto flex items-center gap-2">
            <Button icon={<ArrowUpOutlined />} onClick={handlePrev} disabled={navContext.currentIndex <= 0}>上一条</Button>
            <Button icon={<ArrowDownOutlined />} onClick={handleNext} disabled={navContext.currentIndex >= navContext.ids.length - 1}>下一条</Button>
          </div>
        )}
      </div>
      <Tabs items={tabItems} activeKey={currentTab}
        onChange={key => { setActiveTab(key); if (key === 'onboarding') loadOnboardingTasks() }} />

      {/* 推送审核 Modal：置于组件顶层（Tabs 懒渲染未激活面板，
          放在 interviewTab 内时从「基本信息」tab 点推送弹窗不会出现） */}
      <Modal title="推送候选人给用人部门" open={pushModalOpen} onCancel={() => setPushModalOpen(false)}
        onOk={handlePushReview} confirmLoading={pushLoading} okText="确认推送" forceRender>
        <Form form={pushForm} layout="vertical" className="mt-2">
          <div className="text-sm text-gray-500 mb-3">
            默认推送岗位需求上配置的负责人（可在下方改选），确认后将发送飞书通知
          </div>
          <Form.Item name="reviewer" label="用人部门负责人" rules={[{ required: true, message: '请选择用人部门负责人' }]}>
            <Select
              showSearch
              filterOption={false}
              loading={reviewerSearching}
              placeholder="输入姓名搜索；或直接从下方列表选择"
              options={reviewerOptions}
              onSearch={searchReviewerOptions}
              onOpenChange={(open) => { if (open && reviewerOptions.length === 0) void searchReviewerOptions('') }}
            />
          </Form.Item>
          <Form.Item name="push_note" label="推送备注（选填）">
            <Input.TextArea rows={3} placeholder="写给用人部门的话，如：GMP经验对口，建议面试" />
          </Form.Item>
        </Form>
      </Modal>

      {/* 安排/编辑面试共享弹窗：置于组件顶层（Tabs 懒渲染未激活面板，
          放 interviewTab 内时从「基本信息」tab 打开会不出现） */}
      <InterviewScheduleModal
        open={scheduleOpen}
        editing={scheduleEditing}
        candidate={candidate}
        existingTypes={interviews.filter(iv => iv.status !== '已取消').map(iv => iv.interview_type || '')}
        onCancel={() => setScheduleOpen(false)}
        onSaved={() => {
          setScheduleOpen(false)
          loadInterviews()
          void refreshCandidate()  // 编辑弹窗里改状态也可能触发候选人状态自动推进
        }}
      />
    </div>
  )
}
