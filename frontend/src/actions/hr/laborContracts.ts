'use server'

import { fetchHrApi } from './_helpers'
import type {
  ContractEntryPreview,
  LaborContract,
  LaborContractCreateInput,
  LaborContractDetail,
  LaborContractListParams,
  LaborContractUpdateInput,
} from '@/types/hr'

interface PagedEnvelope<T> {
  data: T[]
  meta: { total: number; page: number; page_size: number }
}

/** 劳动合同档案（分页；expiring_days 只看每人最新一份合同里 N 天内到期的，status 按合同状态筛） */
export async function fetchLaborContracts(
  params: LaborContractListParams
): Promise<PagedEnvelope<LaborContract>> {
  const qs = new URLSearchParams()
  if (params.keyword) qs.set('keyword', params.keyword)
  if (params.expiring_days) qs.set('expiring_days', String(params.expiring_days))
  if (params.department) qs.set('department', params.department)
  if (params.status) qs.set('status', params.status)
  qs.set('page', String(params.page ?? 1))
  qs.set('page_size', String(params.page_size ?? 20))
  return fetchHrApi(`/hr/labor-contracts?${qs.toString()}`, {
    errorMessage: '获取劳动合同档案失败',
  })
}

/** 合同详情（含同一员工历次合同、归档能力） */
export async function fetchLaborContractDetail(id: string): Promise<{ data: LaborContractDetail }> {
  return fetchHrApi(`/hr/labor-contracts/${id}`, { errorMessage: '获取合同详情失败' })
}

/** 录入预推：缺省签订次数（这位员工已有的合同 + 新合同排成时间线推算） */
export async function fetchContractEntryPreview(
  employeeNumber: string,
  startDate: string,
): Promise<{ data: ContractEntryPreview }> {
  const qs = new URLSearchParams({ employee_number: employeeNumber, start_date: startDate })
  return fetchHrApi(`/hr/labor-contracts/entry-preview?${qs.toString()}`, {
    errorMessage: '签订次数推算失败',
  })
}

/** 录入劳动合同（签订次数缺省放进这位员工的合同时间线推算；期限按实际起止日期归纳） */
export async function createLaborContract(
  input: LaborContractCreateInput
): Promise<{ data: LaborContract; message: string }> {
  return fetchHrApi(`/hr/labor-contracts`, {
    method: 'POST',
    body: JSON.stringify(input),
    errorMessage: '录入合同失败',
  })
}

/** 编辑合同（整体替换：表单里的值都要带上） */
export async function updateLaborContract(
  id: string,
  input: LaborContractUpdateInput
): Promise<{ data: LaborContract; message: string }> {
  return fetchHrApi(`/hr/labor-contracts/${id}`, {
    method: 'PUT',
    body: JSON.stringify(input),
    errorMessage: '保存合同失败',
  })
}

/** 删除合同（录错的合同；合同行与扫描件一起软删，腾出的签订次数可以重新录入） */
export async function deleteLaborContract(id: string): Promise<{ ok: true; data: { message: string } } | { ok: false; error: string }> {
  // 结构化返回：'use server' 直接 throw 的文案在生产构建会被 Next 脱敏成 digest，用户看不到真实原因
  try {
    const res = await fetchHrApi(`/hr/labor-contracts/${id}`, {
    method: 'DELETE',
    errorMessage: '删除合同失败',
  })
    return { ok: true, data: res }
  } catch (err) {
    return { ok: false, error: err instanceof Error ? err.message : '删除合同失败' }
  }
}
