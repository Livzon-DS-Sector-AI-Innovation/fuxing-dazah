'use client'

import { useCallback, useEffect, useRef, useState, use } from 'react'
import { useRouter } from 'next/navigation'
import { Alert, Modal, Spin, message } from 'antd'
import { useQuery } from '@tanstack/react-query'
import {
  beaconPost,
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
import { PdfReader } from './PdfReader'

const HEARTBEAT_SECONDS = 15

interface Props {
  params: Promise<{ assignmentId: string; lessonId: string }>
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
  const videoRef = useRef<HTMLVideoElement | null>(null)
  const sessionRef = useRef<string | null>(null)
  const pageRef = useRef(1)
  const lastPageRef = useRef(0)
  const [pageNoState, setPageNoState] = useState(1)
  const [totalPagesState, setTotalPagesState] = useState(0)
  const playingRef = useRef(false)

  const detailQuery = useQuery({
    queryKey: ['worker', 'assignment', assignmentId],
    queryFn: (): Promise<WorkerAssignmentDetail> => fetchWorkerAssignment(assignmentId),
  })
  const lesson = detailQuery.data?.lessons.find((item) => item.lesson_id === lessonId)

  // 开会话（一次）
  useEffect(() => {
    let cancelled = false
    startSession(assignmentId, lessonId)
      .then((view) => {
        if (cancelled) return
        setSession(view)
        sessionRef.current = view.session_token
        setBoundary(view.boundary ?? 0)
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
        setBoundary(view.boundary ?? boundary)
        setCompleted(view.lesson_completed)
        if (view.challenge !== null) {
          setChallenge({ id: view.challenge.challenge_id, remaining: view.challenge.remaining_seconds })
          videoRef.current?.pause()
        }
        if (view.abnormal) {
          setStatusMessage('不能快进：已退回已看位置')
          if (videoRef.current !== null) videoRef.current.currentTime = view.boundary ?? 0
        }
        return view
      } catch (error) {
        const text = (error as Error).message
        // 409：被顶掉 / 暂停——前端暂停并提示，服务器不认的时间一分都不会多
        setStatusMessage(text)
        videoRef.current?.pause()
        return null
      }
    },
    [boundary],
  )

  // 心跳循环：每 15 秒一次（播放/阅读中）
  useEffect(() => {
    if (session === null || completed) return
    const timer = setInterval(() => {
      const video = videoRef.current
      const position = lesson?.lesson_type === 'video' ? (video?.currentTime ?? null) : null
      const page = lesson?.lesson_type === 'doc' ? pageRef.current : null
      void handleHeartbeat(position, page)
    }, HEARTBEAT_SECONDS * 1000)
    return () => clearInterval(timer)
  }, [session, completed, lesson?.lesson_type, handleHeartbeat])

  // 切后台立刻暂停（visibilitychange / pagehide），回来对齐分界线；离开时补发结束
  useEffect(() => {
    const video = videoRef.current
    const onHide = () => {
      video?.pause()
      const token = sessionRef.current
      if (token !== null) {
        const position = lesson?.lesson_type === 'video' ? (video?.currentTime ?? null) : null
        const page = lesson?.lesson_type === 'doc' ? pageRef.current : null
        beaconPost(`/api/v1/safety/learn/me/sessions/${token}/heartbeat`, {
          ...(position !== null ? { position } : {}),
          ...(page !== null ? { page } : {}),
        })
      }
    }
    const onVisible = () => {
      if (document.visibilityState === 'visible' && video !== null) {
        video.currentTime = boundary // 回来先对齐服务器记的位置
      }
    }
    const onUnload = () => {
      const token = sessionRef.current
      if (token !== null) beaconPost(`/api/v1/safety/learn/me/sessions/${token}/end`, {})
    }
    document.addEventListener('visibilitychange', onVisible)
    window.addEventListener('pagehide', onHide)
    window.addEventListener('beforeunload', onUnload)
    return () => {
      document.removeEventListener('visibilitychange', onVisible)
      window.removeEventListener('pagehide', onHide)
      window.removeEventListener('beforeunload', onUnload)
      // SPA 内路由离开（组件卸载）：补发 /end（后端对已结束的会话幂等）
      const token = sessionRef.current
      if (token !== null) {
        void endSession(token).catch(() => undefined)
      }
    }
  }, [boundary, lesson?.lesson_type])

  if (detailQuery.isLoading) {
    return <Spin style={{ display: 'block', margin: '80px auto' }} />
  }
  if (detailQuery.isError || lesson === undefined) {
    return (
      <Alert type="error" showIcon title="这一节不在你的学习任务里" style={{ margin: 24 }} />
    )
  }

  const isVideo = lesson.lesson_type === 'video'

  return (
    <div style={{ padding: 16 }}>
      <div style={{ display: 'flex', alignItems: 'center', gap: 12, marginBottom: 12 }}>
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
        <div style={{ fontWeight: 600, fontSize: 16, minWidth: 0, overflow: 'hidden', textOverflow: 'ellipsis' }}>
          {lesson.position}. {lesson.title}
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
            onRateChange={(event) => {
              // 禁倍速：一律回 1
              event.currentTarget.playbackRate = 1
            }}
            onSeeking={(event) => {
              const target = event.currentTarget
              // 未学完的小节：禁止拖过已看分界线（复习模式随便拖）
              if (!completed && target.currentTime > boundary + 0.5) {
                target.currentTime = boundary
              }
            }}
            onEnded={(event) => {
              playingRef.current = false
              void handleHeartbeat(event.currentTarget.duration, null) // 播完发最后一次心跳
            }}
          />
          <div style={{ display: 'flex', gap: 8, marginTop: 12 }}>
            <button
              type="button"
              style={{ flex: 1, height: 44, borderRadius: 8, border: 'none', background: '#1a1a1a', color: '#fff', fontSize: 15 }}
              onClick={() => {
                const video = videoRef.current
                if (video === null) return
                if (video.paused) {
                  video.currentTime = boundary // 播放前对齐已看位置
                  void video.play()
                } else {
                  video.pause()
                  void handleHeartbeat(video.currentTime, null)
                }
              }}
            >
              播放 / 暂停
            </button>
            <button
              type="button"
              style={{ width: 64, height: 44, borderRadius: 8, border: '1px solid #e5e3df', background: '#fff', fontSize: 14 }}
              onClick={() => videoRef.current?.requestFullscreen?.()}
            >
              全屏
            </button>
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
              style={{ width: '100%', height: 44, borderRadius: 8, border: 'none', background: pageNoState < totalPagesState ? '#f0eeec' : '#1a1a1a', color: pageNoState < totalPagesState ? '#bbb8b1' : '#fff', fontSize: 15 }}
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
          type={statusMessage.includes('不能快进') ? 'warning' : 'info'}
          showIcon
          title={statusMessage}
          style={{ marginTop: 12 }}
          closable
          onClose={() => setStatusMessage(null)}
        />
      )}
      {completed && (
        <div style={{ marginTop: 16, display: 'flex', gap: 8 }}>
          <button
            type="button"
            style={{ flex: 1, height: 44, borderRadius: 8, border: '1px solid #e5e3df', background: '#fff', fontSize: 15 }}
            onClick={() => router.push(`/learn/assignments/${assignmentId}`)}
          >
            返回任务
          </button>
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
              })
              .catch((error: Error) => {
                // 超时被拒：给「继续学习」
                const token = sessionRef.current
                if (token !== null) {
                  void resumeSession(token).then(() => setChallenge(null))
                }
                messageApi.error(error.message)
              })
          }}
        />
      )}
      <Modal open={false} />
    </div>
  )
}
