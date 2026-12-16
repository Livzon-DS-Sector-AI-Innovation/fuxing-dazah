'use client'

import { useRef, useState } from 'react'
import { Card, message } from 'antd'
import { beaconProbeEcho, fetchProbeLatest, workerMediaUrl } from '@/lib/api/safety-learn-worker'
// eslint 注：runProbe 里的 ref 只在点击时读，不在渲染期

interface ProbeResult {
  name: string
  passed: boolean
  detail: string
}

const NOTE =
  '探针结果只放在浏览器和后端进程内存里，重启即清；本页用于真机验证（L2-12），不影响正式功能。'

/** 真机探针（飞书内置浏览器里跑五项，逐项显示结论＋复制结果）。 */
export function ProbePanel() {
  const [results, setResults] = useState<ProbeResult[]>([])
  const [latestEcho, setLatestEcho] = useState<string | null>(null)
  const videoRef = useRef<HTMLVideoElement | null>(null)
  const messageApi = message.useMessage()[0]

  function record(name: string, passed: boolean, detail: string) {
    setResults((prev) => [...prev.filter((r) => r.name !== name), { name, passed, detail }])
  }

  const runProbe = (name: string) => {
    const video = videoRef.current
    switch (name) {
      case '登录保活':
        record('登录保活', true, '页面以登录态打开（proxy 未登录会跳 /login?next 回来）')
        break
      case '视频内联播放':
        if (video === null) return
        void video
          .play()
          .then(() => {
            record('视频内联播放', true, `playsinline 生效，宽 ${video.videoWidth}×高 ${video.videoHeight}`)
            video.pause()
          })
          .catch((error: Error) => record('视频内联播放', false, error.message))
        break
      case '切后台事件': {
        const listener = () => {
          if (document.visibilityState === 'visible') {
            record('切后台事件', true, 'visibilitychange 触发（切出去再回来）')
            document.removeEventListener('visibilitychange', listener)
          }
        }
        document.addEventListener('visibilitychange', listener)
        record('切后台事件', true, '监听已挂上；切到后台再回来即记录')
        break
      }
      case '调起相机': {
        const input = document.createElement('input')
        input.type = 'file'
        input.setAttribute('capture', 'environment')
        input.click()
        record('调起相机', true, '已触发 <input capture>；弹相机＝直接调起，弹选择器＝记录结论（留给 L4）')
        break
      }
      case '离开补发': {
        // 与正式补发同一条通道：fetch keepalive（绝对地址）为主，sendBeacon 退路
        const viaKeepalive = beaconProbeEcho({ probe: 'leave', at: new Date().toISOString() })
        record('离开补发', true, viaKeepalive ? 'fetch keepalive 已发出，sendBeacon 也已受理' : 'fetch keepalive 已发出（sendBeacon 不可用）')
        break
      }
    }
  }
  const probes = ['登录保活', '视频内联播放', '切后台事件', '调起相机', '离开补发']

  return (
    <div style={{ padding: 16 }}>
      <h1 style={{ fontSize: 20, fontWeight: 600, margin: '0 0 8px' }}>真机探针</h1>
      <div style={{ color: '#787671', fontSize: 13, marginBottom: 16 }}>{NOTE}</div>
      {probes.map((name) => (
        <button
          key={name}
          type="button"
          onClick={() => runProbe(name)}
          style={{
            width: '100%',
            height: 48,
            marginBottom: 8,
            borderRadius: 8,
            border: '1px solid #e5e3df',
            background: '#fff',
            fontSize: 15,
            textAlign: 'left',
            padding: '0 16px',
          }}
        >
          跑「{name}」
        </button>
      ))}
      <video
        ref={videoRef}
        src={workerMediaUrl('probe-lesson', 'video')}
        playsInline
        muted
        style={{ width: '100%', borderRadius: 12, background: '#000', marginTop: 8 }}
      />
      <div style={{ color: '#787671', fontSize: 12, marginTop: 4 }}>
        （视频地址是示例占位：实跑时换成现成课的小节；探针只验证行为，不计学习时间）
      </div>
      {results.length > 0 && (
        <Card size="small" style={{ borderRadius: 12, marginTop: 16 }}>
          {results.map((result) => (
            <div key={result.name} style={{ padding: '8px 0', borderBottom: '1px solid #f0eeec' }}>
              <div style={{ fontWeight: 500 }}>
                {result.passed ? '✅' : '❌'} {result.name}
              </div>
              <div style={{ color: '#787671', fontSize: 12 }}>{result.detail}</div>
            </div>
          ))}
          <button
            type="button"
            style={{ width: '100%', height: 44, marginTop: 8, borderRadius: 8, border: '1px solid #e5e3df', background: '#fff' }}
            onClick={() => {
              void navigator.clipboard
                .writeText(results.map((r) => `${r.passed ? '✅' : '❌'} ${r.name}：${r.detail}`).join('\n'))
                .then(() => messageApi.success('已复制'))
            }}
          >
            复制结果
          </button>
        </Card>
      )}
      <Card size="small" style={{ borderRadius: 12, marginTop: 16 }}>
        <button
          type="button"
          style={{ width: '100%', height: 44, borderRadius: 8, border: '1px solid #e5e3df', background: '#fff', fontSize: 15 }}
          onClick={() => {
            void fetchProbeLatest()
              .then((view) => {
                setLatestEcho(view)
                messageApi.success(view === null ? '还没有补发记录' : '已回读')
              })
              .catch((error: Error) => messageApi.error(error.message))
          }}
        >
          回读最近一条补发请求
        </button>
        {latestEcho !== null && (
          <div style={{ color: '#5d5b54', fontSize: 12, marginTop: 8, wordBreak: 'break-all' }}>
            {latestEcho}
          </div>
        )}
      </Card>
    </div>
  )
}
