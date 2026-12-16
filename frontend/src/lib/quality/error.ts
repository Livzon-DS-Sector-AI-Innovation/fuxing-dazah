/** 从 catch 到的任意值里取可展示的报错文案（模块内各处的 `err instanceof Error ? err.message : String(err)` 收敛到这里）。 */
export function getErrMsg(err: unknown): string {
  return err instanceof Error ? err.message : String(err)
}
