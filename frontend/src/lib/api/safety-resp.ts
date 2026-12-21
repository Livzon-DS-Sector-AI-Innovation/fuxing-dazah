import { apiFetchPaginated, apiGet, apiPost, apiPut } from '@/lib/http-client'
import type {
  RespLedgerItem,
  RespRemindResult,
  RespStats,
  RespTask,
  RespTaskCreated,
  RespTaskDetail,
  RespTemplate,
} from '@/types/safety'

const API_BASE = process.env.NEXT_PUBLIC_API_BASE_URL || (typeof window === 'undefined' ? 'http://localhost:8000' : '')
const RESP_BASE = `${API_BASE}/api/v1/safety/resp`

function qs(params: Record<string, string | number | undefined>): string {
  const search = new URLSearchParams()
  Object.entries(params).forEach(([key, value]) => {
    if (value === undefined || value === '') return
    search.set(key, String(value))
  })
  const text = search.toString()
  return text ? `?${text}` : ''
}

/** 模板列表（同名版本倒序） */
export async function fetchRespTemplates(): Promise<RespTemplate[]> {
  return apiGet<RespTemplate[]>(`${RESP_BASE}/templates`)
}

/** 上传模板 PDF（同名自动升版本，旧版自动停用） */
export async function uploadRespTemplate(
  name: string,
  file: File,
  remark?: string,
): Promise<RespTemplate> {
  const search = new URLSearchParams({ name })
  if (remark) search.set('remark', remark)
  const response = await fetch(`${RESP_BASE}/templates?${search.toString()}`, {
    method: 'POST',
    credentials: 'include',
    headers: { 'Content-Type': 'application/pdf' },
    body: file,
  })
  if (!response.ok) {
    const detail = await response.json().catch(() => null)
    throw new Error(detail?.message || `上传失败: ${response.status}`)
  }
  const body = await response.json()
  return body.data as RespTemplate
}

/** 启用/停用模板（停用只影响新任务） */
export async function updateRespTemplateStatus(
  id: string,
  status: 'active' | 'retired',
): Promise<RespTemplate> {
  return apiPut<RespTemplate>(`${RESP_BASE}/templates/${id}/status`, { status })
}

/** 发起签署任务（同年度进行中防重，force 重建） */
export async function createRespTask(data: {
  title: string
  year: number
  template_id: string
  scope_kind: 'all' | 'departments'
  departments?: string[]
  force?: boolean
}): Promise<RespTaskCreated> {
  return apiPost<RespTaskCreated>(`${RESP_BASE}/tasks`, data)
}

/** 任务列表（新的在前） */
export async function fetchRespTasks(): Promise<RespTask[]> {
  return apiGet<RespTask[]>(`${RESP_BASE}/tasks`)
}

/** 任务详情（含全部签署记录） */
export async function fetchRespTask(id: string): Promise<RespTaskDetail> {
  return apiGet<RespTaskDetail>(`${RESP_BASE}/tasks/${id}`)
}

/** 一键催签：给任务的待签记录重发签署卡，返回新排出去的张数 */
export async function remindRespTask(id: string): Promise<RespRemindResult> {
  return apiPost<RespRemindResult>(`${RESP_BASE}/tasks/${id}/remind`, {})
}

/** 按需导出任务数据（归档件 PDF＋台账 xlsx 的 ZIP；走 cookie 鉴权取二进制） */
export async function exportRespTask(id: string): Promise<Blob> {
  const response = await fetch(`${RESP_BASE}/tasks/${id}/export`, {
    method: 'POST',
    credentials: 'include',
  })
  if (!response.ok) {
    const detail = await response.json().catch(() => null)
    throw new Error(detail?.message || `导出失败: ${response.status}`)
  }
  return response.blob()
}

/** 签署台账（任务/部门/状态/关键字筛选，分页） */
export async function fetchRespLedger(params: {
  task_id?: string
  department?: string
  status?: string
  keyword?: string
  page?: number
  page_size?: number
}) {
  return apiFetchPaginated<RespLedgerItem>(`${RESP_BASE}/ledger${qs({ ...params })}`)
}

/** 签署进度统计（task_id 缺省＝全部任务汇总） */
export async function fetchRespStats(taskId?: string): Promise<RespStats> {
  return apiGet<RespStats>(`${RESP_BASE}/stats${qs({ task_id: taskId })}`)
}

/** 下载归档件 PDF（仅已固化记录；走 cookie 鉴权取二进制） */
export async function downloadRespArchive(signatureId: string): Promise<Blob> {
  const response = await fetch(`${RESP_BASE}/signatures/${signatureId}/archive.pdf`, {
    credentials: 'include',
  })
  if (!response.ok) {
    const text = await response.text().catch(() => '')
    throw new Error(text.slice(0, 200) || `下载失败: ${response.status}`)
  }
  return response.blob()
}

/** 查看当前签名图（人工审核用；走 cookie 鉴权取二进制） */
export async function fetchRespSignatureImage(signatureId: string): Promise<Blob> {
  const response = await fetch(`${RESP_BASE}/signatures/${signatureId}/signature.png`, {
    credentials: 'include',
  })
  if (!response.ok) {
    const text = await response.text().catch(() => '')
    throw new Error(text.slice(0, 200) || `读取签名失败: ${response.status}`)
  }
  return response.blob()
}

/** 人工审核退回（仅已取证记录）：清签字字段＋留痕＋回待签 */
export async function returnRespSignature(
  signatureId: string,
  reason: string,
): Promise<{ id: string; status: string }> {
  return apiPost<{ id: string; status: string }>(
    `${RESP_BASE}/signatures/${signatureId}/return`,
    { reason },
  )
}
