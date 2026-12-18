import { apiGet, formatApiErrorMessage } from '@/lib/http-client'
import type {
  PrecursorConfig,
  PrecursorExportSheet,
  PrecursorReport,
} from '@/types/warehouse-precursor'

const CLIENT_API = process.env.NEXT_PUBLIC_API_BASE_URL || ''
const BASE = '/api/v1/warehouse/precursor'

function periodParams(startDate: string, endDate: string): URLSearchParams {
  const sp = new URLSearchParams()
  sp.set('start_date', startDate)
  sp.set('end_date', endDate)
  return sp
}

export async function fetchPrecursorConfig(): Promise<PrecursorConfig> {
  return apiGet<PrecursorConfig>(`${CLIENT_API}${BASE}/config`)
}

export async function fetchPrecursorReport(
  startDate: string,
  endDate: string,
): Promise<PrecursorReport> {
  return apiGet<PrecursorReport>(
    `${CLIENT_API}${BASE}/reports?${periodParams(startDate, endDate).toString()}`,
  )
}

/** 从 Content-Disposition 取文件名（后端用 RFC 5987 的 `filename*=UTF-8''` 形式） */
function filenameFrom(disposition: string | null): string | null {
  if (!disposition) return null
  const encoded = /filename\*=UTF-8''([^;]+)/i.exec(disposition)
  if (encoded) {
    try {
      return decodeURIComponent(encoded[1])
    } catch {
      return null
    }
  }
  const plain = /filename="?([^";]+)"?/i.exec(disposition)
  return plain ? plain[1] : null
}

/**
 * 导出易制毒三表 Excel——按页面上这份（点「生成」后保存在本地的）报表数据排版，
 * 后端不再重读飞书：导出件与页面所见一致，也不用再等读飞书。
 * （平衡表的签名处例外：页面显示飞书里选的签的人，导出件签名列留空供手签。）
 * 二进制走原生 fetch 取 blob（apiGet 只解 JSON），凭据与 http-client 一致用 cookie。
 */
export async function exportPrecursorReport(
  report: PrecursorReport,
  sheet: PrecursorExportSheet,
  fallbackFilename: string,
): Promise<string> {
  const resp = await fetch(`${CLIENT_API}${BASE}/reports/export?sheet=${sheet}`, {
    method: 'POST',
    credentials: 'include',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(report),
  })
  if (!resp.ok) {
    if (resp.status === 401) {
      window.location.href = '/login'
      throw new Error('登录已过期，正在跳转...')
    }
    const body: unknown = await resp.json().catch(() => null)
    throw new Error(formatApiErrorMessage(body, resp.status))
  }
  const filename = filenameFrom(resp.headers.get('Content-Disposition')) ?? fallbackFilename

  const url = URL.createObjectURL(await resp.blob())
  const link = document.createElement('a')
  link.href = url
  link.download = filename
  link.click()
  URL.revokeObjectURL(url)
  return filename
}
