// Quality 模块类型：批放行

export interface BatchRelease {
  id: string
  batch_no: string
  product_name: string
  task_id: string | null
  snapshot: {
    task_status: string
    all_pass: boolean | null
    filled: number
    total: number
    reviewers: string[]
    report_serials: string[]
    retained: { qty: string | null; location: string | null; destroy_due_date: string | null; status: string } | null
  } | null
  status: 'pending' | 'released'
  released_by: string | null
  released_by_name: string | null
  released_at: string | null
  release_remark: string | null
  remark: string | null
  created_at: string
}
