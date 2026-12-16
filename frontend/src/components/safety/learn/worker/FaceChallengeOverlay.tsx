'use client'

import { useEffect, useRef, useState } from 'react'
import { passFaceChallenge } from '@/lib/api/safety-learn-worker'
import { captureCompressedImage } from '@/lib/image-capture'

interface Props {
  challengeId: string
  remaining: number
  /** 核验完成（通过）；失败与超时由组件内部处理后再回调 */
  onPassed: (view: { session_token: string; status: string }) => void
  /** 最终失败（3 次用尽被暂停）或超时：父组件刷新状态（心跳会带回暂停提示） */
  onSettled: () => void
}

/**
 * 人脸核验遮罩（模拟图⑤）：相机图标、「拍照核验」、「需要确认是你在学习」、
 * 大按钮、底部「识别不通过可重试 2 次 · 照片仅用于身份核验」＋倒计时。
 * 页面是 HTTP：拍照走系统相机 <input capture="user">（方案 1.2 结论 6）。
 */
export function FaceChallengeOverlay({ challengeId, remaining, onPassed, onSettled }: Props) {
  const [countdown, setCountdown] = useState(remaining)
  const [submitting, setSubmitting] = useState(false)
  const [failed, setFailed] = useState(false)
  const [message, setMessage] = useState<string | null>(null)
  const inputRef = useRef<HTMLInputElement | null>(null)

  useEffect(() => {
    const timer = setInterval(() => setCountdown((value) => Math.max(value - 1, 0)), 1000)
    return () => clearInterval(timer)
  }, [])

  const submit = async (file: File) => {
    if (submitting) return
    setSubmitting(true)
    setMessage(null)
    try {
      const image = await captureCompressedImage(file)
      const view = await passFaceChallenge(challengeId, image)
      onPassed(view)
    } catch (error) {
      const err = error as Error & { status?: number }
      if (err.status === 409) {
        // 用尽 3 次被暂停（或已超时）：让父组件重新拉状态
        setFailed(true)
        setMessage(err.message)
        onSettled()
        return
      }
      setFailed(true)
      setMessage(err.message)
    } finally {
      setSubmitting(false)
    }
  }

  return (
    <div
      style={{
        position: 'fixed',
        inset: 0,
        zIndex: 1000,
        background: 'rgba(10, 21, 48, 0.92)',
        display: 'flex',
        alignItems: 'center',
        justifyContent: 'center',
        padding: 24,
      }}
    >
      <div
        style={{
          background: '#fff',
          borderRadius: 16,
          width: '100%',
          maxWidth: 360,
          padding: '28px 24px',
          display: 'flex',
          flexDirection: 'column',
          alignItems: 'center',
          gap: 12,
        }}
      >
        <div
          style={{
            width: 88,
            height: 88,
            borderRadius: 9999,
            background: '#e6e0f5',
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'center',
            fontSize: 36,
          }}
          aria-hidden
        >
          📷
        </div>
        <div style={{ fontSize: 20, fontWeight: 600, color: '#1a1a1a' }}>拍照核验</div>
        <div style={{ fontSize: 14, color: '#5d5b54' }}>需要确认是你在学习</div>
        <input
          ref={inputRef}
          type="file"
          accept="image/*"
          capture="user"
          style={{ display: 'none' }}
          onChange={(event) => {
            const file = event.target.files?.[0]
            if (file) void submit(file)
            event.target.value = ''
          }}
        />
        <button
          type="button"
          onClick={() => inputRef.current?.click()}
          disabled={submitting}
          style={{
            width: '100%',
            height: 48,
            borderRadius: 8,
            border: 'none',
            background: submitting ? '#c8c4be' : '#5645d4',
            color: '#fff',
            fontSize: 16,
            fontWeight: 500,
          }}
        >
          {submitting ? '核验中…' : '📷 拍照核验'}
        </button>
        {message !== null && (
          <div style={{ fontSize: 13, color: '#e03131', textAlign: 'center' }}>{message}</div>
        )}
        <div style={{ fontSize: 12, color: '#787671', textAlign: 'center', lineHeight: 1.5 }}>
          识别不通过可重试 2 次 · 照片仅用于身份核验
          <br />
          请在 <span style={{ color: '#5645d4', fontWeight: 600 }}>{countdown}</span> 秒内完成
        </div>
        {failed && (
          <button
            type="button"
            onClick={() => window.location.reload()}
            style={{
              height: 40,
              padding: '0 20px',
              borderRadius: 8,
              border: '1px solid #c8c4be',
              background: '#fff',
              color: '#1a1a1a',
              fontSize: 14,
            }}
          >
            刷新页面
          </button>
        )}
      </div>
    </div>
  )
}
