export interface User {
  id: string
  name: string
  email: string | null
  mobile: string | null
  avatar_url: string | null
  employee_no: string | null
  department: string | null
  position: string | null
  // 新增权限相关字段（/me 接口返回）
  permissions?: string[]
  roles?: string[]
  data_scopes?: Record<string, string>
}

export interface ImpersonateUserInfo {
  id: string
  name: string
  department: string
  position: string
}

export interface ImpersonationStatus {
  is_impersonating: boolean
  real_user: ImpersonateUserInfo | null
  target_user: ImpersonateUserInfo | null
  expires_at: string | null
}

/** 员工下拉选项：只有下拉要用的字段，不带联系方式 */
export interface StaffOption {
  employee_no: string | null
  name: string
  department: string | null
}

/** 移动端访问测试页提交的表单 */
export interface SmokeTestPayload {
  employee_no: string
  note: string
}

/** 后端对冒烟测试表单的回显 */
export interface SmokeTestResult {
  received: SmokeTestPayload
  user: { name: string; employee_no: string | null }
  server_time: string
}
