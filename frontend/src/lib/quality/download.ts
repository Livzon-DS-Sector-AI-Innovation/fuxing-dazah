/** 把 Blob 作为文件下载（模块内 20 余处重复的「建临时链接 + 触发点击 + 释放」收敛到这里）。 */
export function downloadBlob(blob: Blob, filename: string) {
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = filename
  a.click()
  URL.revokeObjectURL(url)
}
