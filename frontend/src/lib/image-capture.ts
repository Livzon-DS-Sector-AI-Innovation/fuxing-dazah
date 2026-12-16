/**
 * 人脸照片的采集与压缩（L4-02）。
 *
 * 页面是 HTTP 时用系统相机（<input type="file" capture="user">，方案 1.2 结论 6）；
 * 压缩用 canvas：最长边 1280、JPEG 质量 0.85，产物 ≤2MB（后端兜底 5MB）。
 */

const MAX_EDGE = 1280
const JPEG_QUALITY = 0.85
const MAX_BYTES = 2 * 1024 * 1024

/** 读用户选的文件并压缩成 JPEG 字节；失败抛可读错误。 */
export async function captureCompressedImage(file: File): Promise<Uint8Array> {
  if (!file.type.startsWith('image/')) {
    throw new Error('请选择照片')
  }
  const bitmap = await loadImage(file)
  const { width, height } = scaleTo(bitmap.width, bitmap.height)
  const canvas = document.createElement('canvas')
  canvas.width = width
  canvas.height = height
  const ctx = canvas.getContext('2d')
  if (ctx === null) {
    throw new Error('当前浏览器不支持图片压缩')
  }
  ctx.drawImage(bitmap, 0, 0, width, height)
  let blob = await toJpeg(canvas, JPEG_QUALITY)
  if (blob.size > MAX_BYTES) {
    blob = await toJpeg(canvas, 0.7)
  }
  if (blob.size > MAX_BYTES) {
    throw new Error('照片压不进 2MB，请换一张拍')
  }
  return new Uint8Array(await blob.arrayBuffer())
}

async function loadImage(file: File): Promise<ImageBitmap | HTMLImageElement> {
  if (typeof createImageBitmap === 'function') {
    return createImageBitmap(file)
  }
  const url = URL.createObjectURL(file)
  try {
    const img = new Image()
    await new Promise<void>((resolve, reject) => {
      img.onload = () => resolve()
      img.onerror = () => reject(new Error('照片读取失败'))
      img.src = url
    })
    return img
  } finally {
    URL.revokeObjectURL(url)
  }
}

function scaleTo(width: number, height: number): { width: number; height: number } {
  const longest = Math.max(width, height)
  if (longest <= MAX_EDGE) return { width, height }
  const ratio = MAX_EDGE / longest
  return { width: Math.round(width * ratio), height: Math.round(height * ratio) }
}

function toJpeg(canvas: HTMLCanvasElement, quality: number): Promise<Blob> {
  return new Promise((resolve, reject) => {
    canvas.toBlob(
      (blob) => (blob ? resolve(blob) : reject(new Error('照片编码失败'))),
      'image/jpeg',
      quality,
    )
  })
}
