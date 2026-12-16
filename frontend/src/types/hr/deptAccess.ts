/** 部门数据权限（系统配置）：授权里「指定人员」相关的人。候选与已选的人都来自培训人员名单 */
export interface GrantPerson {
  employee_number: string
  /** 姓名；工号后来不在名单上了时后端回空串，页面上回落显示工号 */
  name: string
  /** 名单的体现部门 */
  department: string
}
