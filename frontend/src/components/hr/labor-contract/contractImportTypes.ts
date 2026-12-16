// 劳动合同批量导入的前端行模型（组件之间共用，不含逻辑）。

import type { ContractImportFlag, ContractImportPerson, ContractScanRecognition } from '@/types/hr'
import type { ImportDraft } from '@/lib/hr'

/** 核对页的一行：服务端的识别结论 + 录入人员确认过的字段 */
export interface ImportRow {
  /** 前端生成的行标识（上传前就有） */
  id: string
  /** 服务端暂存键；上传被拒的文件没有 */
  storage_key: string | null
  filename: string
  size: number
  page_count: number
  /** uploading = 还在上传并识别；error = 文件不合格被拒收；ready = 可以核对 */
  state: 'uploading' | 'error' | 'ready'
  /** 被拒收 / 识别没做成的原因 */
  error?: string | null
  /** 识别没做成时为 null：这一行全靠对照扫描件手工填 */
  recognized: ContractScanRecognition | null
  /** 对不上唯一的人时供选择的候选人 */
  candidates: ContractImportPerson[]
  /** 当前还成立的提示（改了哪一项就撤掉与它相关的旧提示） */
  flags: ContractImportFlag[]
  /** 确认的字段 */
  draft: ImportDraft
  /** 当前对上的员工（对上的人 / 录入人员选的人）；没对上为 null */
  employee: ContractImportPerson | null
  /** 完整身份证号（只用来匹配员工和给人核对，不落库；核对页只读展示） */
  id_card: string
  confirmed: boolean
  /** 次数核对阶段：人工指定的次数（空 = 交回自动推算） */
  seq_manual: number | null
  /** 次数核对阶段的推算结果；空 = 这一行不能导入（看 seq_flags） */
  seq_no: number | null
  seq_flags: ContractImportFlag[]
  existing_contract: {
    id: string
    seq_no: number
    archive_status: 'unarchived' | 'archived'
  } | null
}

