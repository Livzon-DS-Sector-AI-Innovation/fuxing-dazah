'use client'

import { useCallback, useEffect, useRef, useState, use } from 'react'
import dynamic from 'next/dynamic'
import { useRouter } from 'next/navigation'
import { Alert, Spin, message } from 'antd'
import { useQuery } from '@tanstack/react-query'
import {
  beaconHeartbeat,
  endSession,
  fetchWorkerAssignment,
  finishReading,
  passChallenge,
  resumeSession,
  sendHeartbeat,
  startSession,
  workerMediaUrl,
  type HeartbeatView,
  type SessionView,
  type WorkerAssignmentDetail,
} from '@/lib/api/safety-learn-worker'
import { LEARN_PRIMARY } from '../shared'

// pdfjs 在服务端求值会炸（DOMMatrix is not defined，L2 验收 P1-2）：只进客户端 bundle
const PdfReader = dynamic(() => import('./PdfReader').then((m) => ({ default: m.PdfReader })), {
  ssr: false,
})

const HEARTBEAT_SECONDS = 15

interface Props {
  params: Promise<{ assignmentId: string; lessonId: string }>
}

function formatClock(seconds: number): string {
  if (!Number.isFinite(seconds) || seconds < 0) return '0:00'
  const total = Math.floor(seconds)
  return `${Math.floor(total / 60)}:${String(total % 60).padStart(2, '0')}`
}

/** 验证遮罩（模拟图④）：倒计时＋确认按钮，不可跳过。 */
function ChallengeOverlay({
  remaining,
  onPass,
}: {
  remaining: number
  onPass: () => void
}) {
  const [countdown, setCountdown] = useState(remaining)
  useEffect(() => {
    const timer = setInterval(() => setCountdown((value) => Math.max(value - 1, 0)), 1000)
    return () => clearInterval(timer)
  }, [])
  return (
    <div
      style={{
        position: 'fixed',
        inset: 0,
        zIndex: 1000,
        background: 'rgba(10, 21, 48, 0.92)',
        color: '#fff',
        display: 'flex',
        flexDirection: 'column',
        alignItems: 'center',
        justifyContent: 'center',
        gap: 16,
        padding: 24,
      }}
    >
      <div style={{ fontSize: 44, fontWeight: 600 }}>{countdown}s</div>
      <div style={{ fontSize: 17 }}>请确认是你在学习</div>
      <button
        type="button"
        onClick={onPass}
        style={{
          height: 48,
          padding: '0 32px',
          borderRadius: 8,
          border: 'none',
          background: '#fff',
          color: '#1a1a1a',
          fontSize: 16,
          fontWeight: 500,
        }}
      >
        我在，继续学习
      </button>
      <div style={{ color: 'rgba(255,255,255,0.6)', fontSize: 13, textAlign: 'center' }}>
        不点确认不计入学习时间；超时会暂停
      </div>
    </div>
  )
}

/** 学习页：开会话 → 心跳循环（15 秒）→ 验证遮罩 → 离开补发；视频禁快进、教材按页。 */
export function LessonView({ params }: Props) {
  const { assignmentId, lessonId } = use(params)
  const router = useRouter()
  const messageApi = message.useMessage()[0]
  const [session, setSession] = useState<SessionView | null>(null)
  const [challenge, setChallenge] = useState<{ id: string; remaining: number } | null>(null)
  const [boundary, setBoundary] = useState(0)
  const [completed, setCompleted] = useState(false)
  const [statusMessage, setStatusMessage] = useState<string | null>(null)
  const [playPosition, setPlayPosition] = useState(0)
  const [videoDuration, setVideoDuration] = useState(0)
  const videoRef = useRef<HTMLVideoElement | null>(null)
  const sessionRef = useRef<string | null>(null)
  // 最新分界线放 ref：监听器与心跳回调现读，不进 effect 依赖（L2 验收 P1-1/P1-5）
  const boundaryRef = useRef(0)
  const pageRef = useRef(1)
  const lastPageRef = useRef(0)
  const [pageNoState, setPageNoState] = useState(1)
  const [totalPagesState, setTotalPagesState] = useState(0)
  const playingRef = useRef(false)
  // 409 / 上限到顶后停掉心跳循环：恢复（pass/resume）时再打开
  const heartbeatStoppedRef = useRef(false)
  const lessonTypeRef = useRef<'video' | 'doc' | null>(null)

  const detailQuery = useQuery({
    queryKey: ['worker', 'assignment', assignmentId],
    queryFn: (): Promise<WorkerAssignmentDetail> => fetchWorkerAssignment(assignmentId),
  })
  const lesson = detailQuery.data?.lessons.find((item) => item.lesson_id === lessonId)

  // 小节类型同步进 ref（监听器/循环回调现读，不进依赖）
  useEffect(() => {
    lessonTypeRef.current = lesson?.lesson_type ?? null
  })

  // 开会话（一次）
  useEffect(() => {
    let cancelled = false
    startSession(assignmentId, lessonId)
      .then((view) => {
        if (cancelled) return
        setSession(view)
        sessionRef.current = view.session_token
        boundaryRef.current = view.boundary ?? 0
        setBoundary(view.boundary ?? 0)
        heartbeatStoppedRef.current = false
      })
      .catch((error: Error) => {
        if (!cancelled) messageApi.error(error.message)
      })
    return () => {
      cancelled = true
    }
  }, [assignmentId, lessonId, messageApi])

  const handleHeartbeat = useCallback(
    async (position: number | null, page: number | null): Promise<HeartbeatView | null> => {
      const token = sessionRef.current
      if (token === null) return null
      try {
        const view = await sendHeartbeat(token, {
          ...(position !== null ? { position } : {}),
          ...(page !== null ? { page } : {}),
        })
        boundaryRef.current = view.boundary ?? boundaryRef.current
        setBoundary(boundaryRef.current)
        setCompleted(view.lesson_completed)
        if (view.challenge !== null) {
          setChallenge({ id: view.challenge.challenge_id, remaining: view.challenge.remaining_seconds })
          videoRef.current?.pause()
        }
        if (view.abnormal) {
          setStatusMessage('不能快进：已退回已看位置')
          if (videoRef.current !== null) videoRef.current.currentTime = boundaryRef.current
        } else if (view.not_recorded_reason !== null) {
          // 单日上限／会话余额到顶：暂停并明说原因，不按跳看弹回（L2 验收 P2-2）
          heartbeatStoppedRef.current = true
          videoRef.current?.pause()
          setStatusMessage(
            view.not_recorded_reason === 'daily_cap'
              ? '今日学习时长已到上限，明天再继续'
              : '这一段的学习时长已到上限，休息一下再继续',
          )
        }
        return view
      } catch (error) {
        // 409：等验证 / 暂停 / 被顶掉 / 已结束——暂停、停循环并给出明确状态
        heartbeatStoppedRef.current = true
        setStatusMessage((error as Error).message)
        videoRef.current?.pause()
        return null
      }
    },
    [],
  )

  // 心跳循环：每 15 秒一次——只在播放中（视频）/前台打；409 与上限之后停
  useEffect(() => {
    if (session === null || completed) return
    const timer = setInterval(() => {
      if (heartbeatStoppedRef.current) return
      if (document.visibilityState === 'hidden') return
      if (lessonTypeRef.current === 'video' && !playingRef.current) return
      const video = videoRef.current
      const position = lessonTypeRef.current === 'video' ? (video?.currentTime ?? null) : null
      const page = lessonTypeRef.current === 'doc' ? pageRef.current : null
      void handleHeartbeat(position, page)
    }, HEARTBEAT_SECONDS * 1000)
    return () => clearInterval(timer)
  }, [session, completed, handleHeartbeat])

  // 切后台立刻暂停＋补发一拍（visibilitychange / pagehide）；回来对齐分界线（P1-5）
  useEffect(() => {
    const onHide = () => {
      videoRef.current?.pause()
      const token = sessionRef.current
      if (token === null) return
      const type = lessonTypeRef.current
      const video = videoRef.current
      const position = type === 'video' ? (video?.currentTime ?? null) : null
      const page = type === 'doc' ? pageRef.current : null
      beaconHeartbeat(token, {
        ...(position !== null ? { position } : {}),
        ...(page !== null ? { page } : {}),
      })
    }
    const onVisibility = () => {
      if (document.visibilityState === 'hidden') {
        onHide()
        return
      }
      const video = videoRef.current
      if (video !== null) video.currentTime = boundaryRef.current // 回来先对齐服务器记的位置
    }
    document.addEventListener('visibilitychange', onVisibility)
    window.addEventListener('pagehide', onHide)
    return () => {
      document.removeEventListener('visibilitychange', onVisibility)
      window.removeEventListener('pagehide', onHide)
    }
  }, [])

  // SPA 内路由离开（组件卸载）：补发 /end（独立 effect，依赖为空；后端幂等）
  useEffect(() => {
    return () => {
      const token = sessionRef.current
      if (token !== null) {
        void endSession(token).catch(() => undefined)
      }
    }
  }, [])

  if (detailQuery.isLoading) {
    return <Spin style={{ display: 'block', margin: '80px auto' }} />
  }
  if (detailQuery.isError || lesson === undefined || detailQuery.data === undefined) {
    return (
      <Alert type="error" showIcon title="这一节不在你的学习任务里" style={{ margin: 24 }} />
    )
  }

  const isVideo = lesson.lesson_type === 'video'
  const lessons = detailQuery.data.lessons
  const nextLesson = lessons.find((item) => item.position === lesson.position + 1)
  const duration = videoDuration
  const watchedPercent = duration > 0 ? Math.min(100, (boundary / duration) * 100) : 0

  return (
    <div style={{ padding: 16 }}>
      <div style={{ display: 'flex', alignItems: 'center', gap: 12, marginBottom: 4 }}>
        <button
          type="button"
          onClick={() => {
            const token = sessionRef.current
            if (token !== null) void endSession(token)
            router.push(`/learn/assignments/${assignmentId}`)
          }}
          style={{
            width: 44,
            height: 44,
            borderRadius: 8,
            border: '1px solid #e5e3df',
            background: '#fff',
            fontSize: 18,
          }}
        >
          ‹
        </button>
        <div style={{ minWidth: 0, overflow: 'hidden' }}>
          <div style={{ fontWeight: 600, fontSize: 16, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
            {lesson.position}. {lesson.title}
          </div>
          <div style={{ color: '#787671', fontSize: 12 }}>
            第 {lesson.position} 节 / 共 {lessons.length} 节
          </div>
        </div>
      </div>

      {session === null && <Spin style={{ display: 'block', margin: '40px auto' }} />}

      {isVideo && session !== null && (
        <div style={{ position: 'relative' }}>
          <video
            ref={videoRef}
            src={workerMediaUrl(lessonId, 'video')}
            playsInline
            webkit-playsinline="true"
            controls={false}
            style={{ width: '100%', borderRadius: 12, background: '#000', maxHeight: '60vh' }}
            onPlay={() => {
              playingRef.current = true
            }}
            onPause={() => {
              playingRef.current = false
            }}
            onLoadedMetadata={(event) => {
              setVideoDuration(event.currentTarget.duration)
            }}
            onTimeUpdate={(event) => {
              setPlayPosition(event.currentTarget.currentTime)
            }}
            onRateChange={(event) => {
              // 禁倍速：一律回 1
              event.currentTarget.playbackRate = 1
            }}
            onSeeking={(event) => {
              const target = event.currentTarget
              // 未学完的小节：禁止拖过已看分界线（复习模式随便拖）
              if (!completed && target.currentTime > boundaryRef.current + 0.5) {
                target.currentTime = boundaryRef.current
              }
            }}
            onEnded={(event) => {
              playingRef.current = false
              void handleHeartbeat(event.currentTarget.duration, null) // 播完发最后一次心跳
            }}
          />
          {/* 自绘控制条：播放/暂停、时间、只读进度条（白点＝已看分界线）、全屏 */}
          <div style={{ marginTop: 12, display: 'flex', flexDirection: 'column', gap: 8 }}>
            <div
              style={{
                position: 'relative',
                height: 4,
                borderRadius: 9999,
                background: '#e5e3df',
                overflow: 'visible',
              }}
            >
              <div
                style={{
                  position: 'absolute',
                  left: 0,
                  top: 0,
                  height: 4,
                  width: `${watchedPercent}%`,
                  borderRadius: 9999,
                  background: LEARN_PRIMARY,
                }}
              />
              <div
                style={{
                  position: 'absolute',
                  left: `${watchedPercent}%`,
                  top: -3,
                  width: 10,
                  height: 10,
                  borderRadius: 9999,
                  background: '#fff',
                  border: '1px solid #c8c4be',
                  transform: 'translateX(-5px)',
                }}
              />
            </div>
            <div style={{ display: 'flex', alignItems: 'center', gap: 12 }}>
              <button
                type="button"
                style={{
                  width: 44,
                  height: 44,
                  borderRadius: 9999,
                  border: 'none',
                  background: LEARN_PRIMARY,
                  color: '#fff',
                  fontSize: 16,
                  flexShrink: 0,
                }}
                onClick={() => {
                  const video = videoRef.current
                  if (video === null) return
                  if (video.paused) {
                    // 暂停后继续：不回退到上一拍的位置（最多回退 15 秒的旧体验已去掉）
                    void video.play()
                  } else {
                    video.pause()
                    void handleHeartbeat(video.currentTime, null)
                  }
                }}
              >
                ▶
              </button>
              <div style={{ color: '#5d5b54', fontSize: 13, whiteSpace: 'nowrap' }}>
                {formatClock(playPosition)} / {formatClock(duration)}
              </div>
              <button
                type="button"
                style={{
                  marginLeft: 'auto',
                  height: 44,
                  padding: '0 16px',
                  borderRadius: 8,
                  border: '1px solid #e5e3df',
                  background: '#fff',
                  fontSize: 14,
                }}
                onClick={() => videoRef.current?.requestFullscreen?.()}
              >
                全屏
              </button>
            </div>
          </div>
        </div>
      )}

      {!isVideo && session !== null && (
        <PdfReader
          src={workerMediaUrl(lessonId, 'file')}
          footerReadyWhenLastPage
          onPageChange={(pageNo, totalPages) => {
            pageRef.current = pageNo
            lastPageRef.current = totalPages
            setPageNoState(pageNo)
            setTotalPagesState(totalPages)
          }}
          footerExtra={
            <button
              type="button"
              disabled={pageNoState < totalPagesState}
              style={{ width: '100%', height: 44, borderRadius: 8, border: 'none', background: pageNoState < totalPagesState ? '#f0eeec' : LEARN_PRIMARY, color: pageNoState < totalPagesState ? '#bbb8b1' : '#fff', fontSize: 15 }}
              onClick={() => {
                void finishReading(assignmentId, lessonId)
                  .then(() => {
                    messageApi.success('本节已完成')
                    setCompleted(true)
                  })
                  .catch((error: Error) => messageApi.error(error.message))
              }}
            >
              我已读完
            </button>
          }
        />
      )}

      {statusMessage !== null && (
        <Alert
          type={statusMessage.includes('不能快进') || statusMessage.includes('上限') ? 'warning' : 'info'}
          showIcon
          title={statusMessage}
          style={{ marginTop: 12 }}
          closable
          onClose={() => setStatusMessage(null)}
        />
      )}
      {completed && (
        <div style={{ marginTop: 16, display: 'flex', gap: 8 }}>
          <div style={{ flex: 1, display: 'flex', alignItems: 'center', justifyContent: 'center', height: 44, borderRadius: 8, background: '#d9f3e1', color: '#1aae39', fontSize: 15, fontWeight: 500 }}>
            本节已完成
          </div>
          {nextLesson !== undefined ? (
            <button
              type="button"
              style={{
                flex: 1,
                height: 44,
                borderRadius: 8,
                border: 'none',
                background: LEARN_PRIMARY,
                color: '#fff',
                fontSize: 15,
                fontWeight: 500,
              }}
              onClick={() => router.push(`/learn/assignments/${assignmentId}/lessons/${nextLesson.lesson_id}`)}
            >
              下一节：{nextLesson.title.length > 6 ? `${nextLesson.title.slice(0, 6)}…` : nextLesson.title}
            </button>
          ) : (
            <button
              type="button"
              style={{
                flex: 1,
                height: 44,
                borderRadius: 8,
                border: '1px solid #e5e3df',
                background: '#fff',
                fontSize: 15,
              }}
              onClick={() => router.push(`/learn/assignments/${assignmentId}`)}
            >
              返回任务
            </button>
          )}
        </div>
      )}

      {challenge !== null && (
        <ChallengeOverlay
          remaining={challenge.remaining}
          onPass={() => {
            void passChallenge(challenge.id)
              .then((view) => {
                setChallenge(null)
                sessionRef.current = view.session_token
                heartbeatStoppedRef.current = false
              })
              .catch((error: Error) => {
                // 超时被拒：给「继续学习」；恢复失败也不让异常裸奔
                const token = sessionRef.current
                if (token !== null) {
                  void resumeSession(token)
                    .then(() => {
                      setChallenge(null)
                      heartbeatStoppedRef.current = false
                    })
                    .catch(() => undefined)
                }
                messageApi.error(error.message)
              })
          }}
        />
      )}
    </div>
  )
}
