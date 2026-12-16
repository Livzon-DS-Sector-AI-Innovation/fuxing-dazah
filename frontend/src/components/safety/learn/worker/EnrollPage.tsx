'use client'

import { useState } from 'react'
import { useRouter } from 'next/navigation'
import { Alert, Spin, message } from 'antd'
import { useQuery } from '@tanstack/react-query'
import { acceptFaceConsent, enrollFace, fetchFaceConsent } from '@/lib/api/safety-learn-worker'
import { captureCompressedImage } from '@/lib/image-capture'
import { LEARN_PRIMARY } from '../shared'

/**
 * 底照注册页（L4-02，/learn/enroll，不显示底部页签）：
 * 告知与授权全文 → 勾选「我已阅读并同意」（留痕）→ 拍照（系统相机）→ 结果。
 */
export function EnrollPage() {
  const router = useRouter()
  const messageApi = message.useMessage()[0]
  const view = useQuery({
    queryKey: ['worker', 'face-consent'],
    queryFn: fetchFaceConsent,
  })
  const [agreed, setAgreed] = useState(false)
  const [phase, setPhase] = useState<'consent' | 'capture' | 'result'>('consent')
  const [submitting, setSubmitting] = useState(false)
  const [result, setResult] = useState<'success' | 'failed' | null>(null)
  const [errorMessage, setErrorMessage] = useState<string | null>(null)
  // 二要素（开启时）：姓名＋身份证号随注册请求发给腾讯云核验，不落库不写日志
  const [idName, setIdName] = useState('')
  const [idNumber, setIdNumber] = useState('')

  if (view.isLoading) {
    return <Spin style={{ display: 'block', margin: '80px auto' }} />
  }
  if (view.error || view.data === undefined) {
    return (
      <Alert
        type="error"
        showIcon
        title={`注册页加载失败：${(view.error as Error | null)?.message ?? '无数据'}`}
        style={{ margin: 24 }}
      />
    )
  }
  const data = view.data

  // off 模式没有注册入口；已注册提示已注册
  if (data.face_mode === 'off') {
    return (
      <div style={{ padding: 24 }}>
        <Alert type="info" showIcon title="当前没有开放人脸核验，无需注册" />
      </div>
    )
  }
  if (data.enrolled && phase === 'consent') {
    return (
      <div style={{ padding: 24 }}>
        <Alert
          type="success"
          showIcon
          title="你已完成人脸注册"
          description="如需更换底照请联系管理员。现在可以回到学习页开始学习。"
          action={
            <button
              type="button"
              onClick={() => router.push('/learn')}
              style={{ height: 44, padding: '0 20px', borderRadius: 8, border: 'none', background: LEARN_PRIMARY, color: '#fff', fontSize: 14 }}
            >
              返回我的学习
            </button>
          }
        />
      </div>
    )
  }

  const doAgree = async () => {
    setAgreed(true)
    try {
      await acceptFaceConsent()
    } catch {
      // 留痕失败不挡流程（注册时还会以「已同意」语义提交）；提示但不阻塞
      messageApi.info('同意已记录在本页，继续拍照')
    }
    setPhase('capture')
  }

  const doCapture = async (file: File) => {
    if (data.id_check_enabled && (idName.trim() === '' || idNumber.trim() === '')) {
      setErrorMessage('请先填写姓名和身份证号')
      setResult('failed')
      setPhase('result')
      return
    }
    setSubmitting(true)
    setErrorMessage(null)
    try {
      const image = await captureCompressedImage(file)
      await enrollFace(
        image,
        data.id_check_enabled ? { id_name: idName.trim(), id_number: idNumber.trim() } : undefined,
      )
      setResult('success')
      setPhase('result')
    } catch (error) {
      const err = error as Error & { status?: number }
      setErrorMessage(err.message)
      setResult('failed')
      setPhase('result')
    } finally {
      setSubmitting(false)
    }
  }

  if (phase === 'result') {
    return (
      <div style={{ padding: 24 }}>
        {result === 'success' ? (
          <Alert
            type="success"
            showIcon
            title="注册成功"
            description="以后每次开始学习都会核验是不是你本人。"
            action={
              <button
                type="button"
                onClick={() => router.push('/learn')}
                style={{ height: 44, padding: '0 20px', borderRadius: 8, border: 'none', background: LEARN_PRIMARY, color: '#fff', fontSize: 14 }}
              >
                返回我的学习
              </button>
            }
          />
        ) : (
          <Alert
            type="warning"
            showIcon
            title="注册没有完成"
            description={errorMessage ?? '请重试'}
            action={
              <button
                type="button"
                onClick={() => {
                  setPhase('capture')
                  setErrorMessage(null)
                }}
                style={{ height: 44, padding: '0 20px', borderRadius: 8, border: 'none', background: LEARN_PRIMARY, color: '#fff', fontSize: 14 }}
              >
                重新拍照
              </button>
            }
          />
        )}
      </div>
    )
  }

  return (
    <div style={{ padding: 16, maxWidth: 640, margin: '0 auto' }}>
      <div style={{ fontSize: 20, fontWeight: 600, marginBottom: 4 }}>人脸核验注册</div>
      {data.warning ? (
        <Alert type="warning" showIcon title={data.warning} style={{ marginBottom: 12 }} />
      ) : null}
      <div
        style={{
          background: '#fafaf9',
          border: '1px solid #e5e3df',
          borderRadius: 12,
          padding: 16,
          fontSize: 14,
          lineHeight: 1.7,
          color: '#1a1a1a',
          whiteSpace: 'pre-wrap',
          maxHeight: 340,
          overflowY: 'auto',
        }}
      >
        {data.consent.notice}
        {'\n\n'}
        {data.consent.consent}
      </div>
      {data.id_check_enabled && (
        <div style={{ marginTop: 12, display: 'flex', flexDirection: 'column', gap: 8 }}>
          <Alert
            type="info"
            showIcon
            title="本模块已开启身份证二要素核验：请填写姓名与身份证号（只随本次注册发给核验服务，不保存）"
          />
          <input
            value={idName}
            onChange={(event) => setIdName(event.target.value)}
            placeholder="姓名"
            style={{ height: 44, borderRadius: 8, border: '1px solid #c8c4be', padding: '0 12px', fontSize: 15 }}
          />
          <input
            value={idNumber}
            onChange={(event) => setIdNumber(event.target.value)}
            placeholder="身份证号"
            inputMode="numeric"
            style={{ height: 44, borderRadius: 8, border: '1px solid #c8c4be', padding: '0 12px', fontSize: 15 }}
          />
        </div>
      )}
      {phase === 'consent' ? (
        <div style={{ marginTop: 16 }}>
          <label style={{ display: 'flex', gap: 8, alignItems: 'center', fontSize: 14 }}>
            <input
              type="checkbox"
              checked={agreed}
              onChange={(event) => setAgreed(event.target.checked)}
              style={{ width: 20, height: 20 }}
            />
            我已阅读并同意上述告知与授权
          </label>
          <button
            type="button"
            disabled={!agreed}
            onClick={() => void doAgree()}
            style={{
              width: '100%',
              height: 48,
              marginTop: 12,
              borderRadius: 8,
              border: 'none',
              background: agreed ? LEARN_PRIMARY : '#c8c4be',
              color: '#fff',
              fontSize: 16,
              fontWeight: 500,
            }}
          >
            同意并继续
          </button>
        </div>
      ) : (
        <div style={{ marginTop: 16 }}>
          <input
            type="file"
            accept="image/*"
            capture="user"
            id="enroll-capture"
            style={{ display: 'none' }}
            onChange={(event) => {
              const file = event.target.files?.[0]
              if (file) void doCapture(file)
              event.target.value = ''
            }}
          />
          <button
            type="button"
            disabled={submitting}
            onClick={() => document.getElementById('enroll-capture')?.click()}
            style={{
              width: '100%',
              height: 48,
              borderRadius: 8,
              border: 'none',
              background: submitting ? '#c8c4be' : LEARN_PRIMARY,
              color: '#fff',
              fontSize: 16,
              fontWeight: 500,
            }}
          >
            {submitting ? '上传中…' : '📷 拍照注册'}
          </button>
          {data.face_mode === 'optional' && (
            <button
              type="button"
              onClick={() => router.push('/learn')}
              style={{
                width: '100%',
                height: 44,
                marginTop: 8,
                borderRadius: 8,
                border: '1px solid #c8c4be',
                background: '#fff',
                fontSize: 14,
              }}
            >
              暂不注册（只用点按验证学习）
            </button>
          )}
          <div style={{ fontSize: 12, color: '#787671', marginTop: 8, textAlign: 'center' }}>
            照片仅用于本人身份核验；核验由腾讯云人脸识别完成
          </div>
        </div>
      )}
    </div>
  )
}
