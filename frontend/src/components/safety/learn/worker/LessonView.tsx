'use client'

import { useCallback, useEffect, useRef, useState, use } from 'react'
import dynamic from 'next/dynamic'
import { useRouter } from 'next/navigation'
import { Alert, Button, Spin, message } from 'antd'
import { useQuery } from '@tanstack/react-query'
import {
  beaconHeartbeat,
  endSession,
  fetchWorkerAssignment,
  finishReading,
  passChallenge,
  resumeSession,
  sendHeartbeat,
  startSessionChecked,
  workerMediaUrl,
  type HeartbeatError,
  type HeartbeatView,
  type SessionView,
  type WorkerAssignmentDetail,
  type WorkerChallenge,
} from '@/lib/api/safety-learn-worker'
import { LEARN_PRIMARY } from '../shared'
import { FaceChallengeOverlay } from './FaceChallengeOverlay'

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

/** 接口返回的验证 → 遮罩状态。不是人脸的一律按点按（L4 验收 P1-1：缺省值曾让两个遮罩都不渲染）。 */
function challengeState(challenge: WorkerChallenge): { id: string; remaining: number; kind: 'tap' | 'face' } {
  return {
    id: challenge.challenge_id,
    remaining: challenge.remaining_seconds,
    kind: challenge.challenge_type === 'face' ? 'face' : 'tap',
  }
}

type SessionState = 'active' | 'paused' | 'ended'

interface ChallengeOverlayProps {
  remaining: number
  onPass: () => Promise<void>
}

/** 验证遮罩（模拟图④）：倒计时＋确认按钮，不可跳过。 */
function ChallengeOverlay({ remaining, onPass }: ChallengeOverlayProps) {
  const [countdown, setCountdown] = useState(remaining)
  // 双击防护＋失败出口（L3 验收 P3-11：第二次 pass 409 会把遮罩卡死）
  const [passing, setPassing] = useState(false)
  const [failed, setFailed] = useState(false)
  useEffect(() => {
    const timer = setInterval(() => setCountdown((value) => Math.max(value - 1, 0)), 1000)
    return () => clearInterval(timer)
  }, [])
  const handlePass = () => {
    if (passing) return
    setPassing(true)
    onPass()
      .then(() => undefined)
      .catch(() => {
        setPassing(false)
        setFailed(true)
      })
  }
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
      {failed ? (
        <>
          <div style={{ color: 'rgba(255,255,255,0.85)', fontSize: 14, textAlign: 'center' }}>
            验证没有完成，可以重试或刷新页面重新进入本节
          </div>
          <button
            type="button"
            onClick={handlePass}
            disabled={passing}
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
            {passing ? '提交中…' : '再试一次'}
          </button>
          <button
            type="button"
            onClick={() => window.location.reload()}
            style={{
              height: 44,
              padding: '0 24px',
              borderRadius: 8,
              border: '1px solid rgba(255,255,255,0.5)',
              background: 'transparent',
              color: '#fff',
              fontSize: 14,
            }}
          >
            刷新页面
          </button>
        </>
      ) : (
        <button
          type="button"
          onClick={handlePass}
          disabled={passing}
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
          {passing ? '提交中…' : '我在，继续学习'}
        </button>
      )}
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
  const [challenge, setChallenge] = useState<{ id: string; remaining: number; kind: 'tap' | 'face' } | null>(null)
  // 服务端眼里的会话状态：暂停→给「继续学习」，结束→给「重新进入」
  // （L4 验收 P1-2：暂停后原先没有任何恢复入口，再按播放静默不记账）
  const [sessionState, setSessionState] = useState<SessionState>('active')
  const sessionStateRef = useRef<SessionState>('active')
  useEffect(() => {
    sessionStateRef.current = sessionState
  }, [sessionState])
  const [boundary, setBoundary] = useState(0)
  const [completed, setCompleted] = useState(false)
  const [statusMessage, setStatusMessage] = useState<string | null>(null)
  const [playPosition, setPlayPosition] = useState(0)
  const [videoDuration, setVideoDuration] = useState(0)
  // 开会话失败是终态提示（不再一直转圈，L3 验收 P3-12）；带重试
  const [startError, setStartError] = useState<{ message: string; code?: string } | null>(null)
  const [startNonce, setStartNonce] = useState(0)
  const videoRef = useRef<HTMLVideoElement | null>(null)
  const sessionRef = useRef<string | null>(null)
  // 最新分界线放 ref：监听器与心跳回调现读，不进 effect 依赖（L2 验收 P1-1/P1-5）
  const boundaryRef = useRef(0)
  const pageRef = useRef(1)
  const [pageNoState, setPageNoState] = useState(1)
  const [totalPagesState, setTotalPagesState] = useState(0)
  const playingRef = useRef(false)
  // 终态 409（等验证/暂停/被顶掉/已结束）后停掉心跳循环：恢复（pass/resume）时再打开；
  // 网络类失败与上限到顶都不停——下一拍重试/由服务端每拍重新判定（L3 验收 P2-4）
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

  // 心跳响应的统一落点（正常拍/离开补发拍共用；补发拍回来也要更新分界线 P3-13）
  const applyHeartbeatView = useCallback((view: HeartbeatView) => {
    boundaryRef.current = view.boundary ?? boundaryRef.current
    setBoundary(boundaryRef.current)
    setCompleted(view.lesson_completed)
    if (view.challenge !== null && view.challenge !== undefined) {
      setChallenge(challengeState(view.challenge))
      videoRef.current?.pause()
    }
    if (view.abnormal) {
      setStatusMessage('不能快进：已退回已看位置')
      if (videoRef.current !== null) videoRef.current.currentTime = boundaryRef.current
    } else if (view.not_recorded_reason !== null) {
      // 单日上限／会话余额到顶：暂停并明说原因，不按跳看弹回（L2 验收 P2-2）。
      // 循环保持运行：上限由服务端每拍重新判定，恢复后点「播放」会接着记（P2-4）
      videoRef.current?.pause()
      setStatusMessage(
        view.not_recorded_reason === 'daily_cap'
          ? '今日学习时长已到上限，明天再继续；到时点「播放」会接着记录'
          : '这一段的学习时长已到上限，休息一下再点「播放」继续',
      )
    }
  }, [])

  // 开会话／恢复会话的响应落到页面：待验证（开课必核、恢复后重发）和会话状态
  // （L4 验收 P1-3：开会话响应里的 challenge 之前被丢掉，遮罩永远弹不出来）
  const acceptSessionView = useCallback((view: SessionView) => {
    sessionRef.current = view.session_token
    if (view.challenge !== null && view.challenge !== undefined) {
      setChallenge(challengeState(view.challenge))
      videoRef.current?.pause()
    }
    setSessionState(view.status === 'paused' ? 'paused' : 'active')
  }, [])

  const handleHeartbeat = useCallback(
    async (position: number | null, page: number | null): Promise<HeartbeatView | null> => {
      const token = sessionRef.current
      if (token === null) return null
      try {
        const view = await sendHeartbeat(token, {
          ...(position !== null ? { position } : {}),
          ...(page !== null ? { page } : {}),
        })
        applyHeartbeatView(view)
        return view
      } catch (error) {
        const err = error as HeartbeatError
        if (err.status === 409) {
          // 终态 409：会话状态变了——停循环，并按状态给出路：
          // 等验证→补出遮罩；已暂停→给「继续学习」；已结束→给「重新进入」
          heartbeatStoppedRef.current = true
          const challengeNow = err.data?.challenge
          if (err.data?.session_status === 'awaiting_challenge' && challengeNow != null) {
            setChallenge(challengeState(challengeNow))
          } else if (err.data?.session_status === 'paused') {
            setSessionState('paused')
          } else if (err.data?.session_status === 'ended') {
            setSessionState('ended')
          }
          setStatusMessage(err.message)
          videoRef.current?.pause()
        } else {
          // 临时失败（网络切换等）：循环不停，下一拍重试（L3 验收 P2-4）
          setStatusMessage('网络不稳，这一拍没有记上，稍后自动重试')
        }
        return null
      }
    },
    [applyHeartbeatView],
  )

  // 暂停后继续：先让服务端恢复会话（不补记），再重开心跳；恢复响应里可能带新的验证
  const continueWatching = useCallback(async () => {
    const token = sessionRef.current
    if (token === null) return
    try {
      const view = await resumeSession(token)
      acceptSessionView(view)
      heartbeatStoppedRef.current = false
      setStatusMessage(null)
      // 恢复后服务端又发了验证的话，先完成验证（遮罩已由 acceptSessionView 弹出），不自动播
      if (view.challenge == null && lessonTypeRef.current === 'video') void videoRef.current?.play()
    } catch (error) {
      setStatusMessage((error as Error).message)
    }
  }, [acceptSessionView])

  // 会话已结束（离开太久／在别的设备上开了）：重新开一个会话
  const reenter = useCallback(() => {
    setSession(null)
    setChallenge(null)
    setStatusMessage(null)
    setSessionState('active')
    setStartNonce((value) => value + 1)
  }, [])

  // 开会话（一次；失败给终态提示＋重试，不再一直转圈）。
  // startError 的清空在「重试」事件里做（effect 里同步 setState 会被 react-hooks 规则拦下）
  useEffect(() => {
    let cancelled = false
    startSessionChecked(assignmentId, lessonId)
      .then((view) => {
        if (cancelled) return
        setSession(view)
        boundaryRef.current = view.boundary ?? 0
        setBoundary(view.boundary ?? 0)
        heartbeatStoppedRef.current = false
        acceptSessionView(view)
      })
      .catch((error: Error & { code?: string }) => {
        if (cancelled) return
        setStartError({
          message:
            error.code === 'face_not_enrolled'
              ? '这门课需要人脸核验，请先完成注册'
              : error.message,
          code: error.code,
        })
      })
    return () => {
      cancelled = true
    }
  }, [assignmentId, lessonId, startNonce, acceptSessionView])

  // 心跳循环：每 15 秒一次——只在播放中（视频）/前台打；终态 409 之后停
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

  // 切后台立刻暂停＋补发一拍（visibilitychange / pagehide）；回来对齐分界线（P1-5）。
  // 补发那一拍的响应也更新分界线（P3-13），回来时对齐到的就是最新位置
  useEffect(() => {
    const onHide = () => {
      videoRef.current?.pause()
      const token = sessionRef.current
      if (token === null) return
      const type = lessonTypeRef.current
      const video = videoRef.current
      const position = type === 'video' ? (video?.currentTime ?? null) : null
      const page = type === 'doc' ? pageRef.current : null
      beaconHeartbeat(
        token,
        {
          ...(position !== null ? { position } : {}),
          ...(page !== null ? { page } : {}),
        },
        (view) => applyHeartbeatView(view),
      )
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
  }, [applyHeartbeatView])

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
            if (token !== null) void endSession(token).catch(() => undefined)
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

      {session === null && startError !== null && (
        <Alert
          type="warning"
          showIcon
          title={startError.message}
          style={{ marginTop: 12 }}
          action={
            startError.code === 'face_not_enrolled' ? (
              <Button size="small" type="primary" onClick={() => router.push('/learn/enroll')}>
                去注册
              </Button>
            ) : (
              <Button
                size="small"
                onClick={() => {
                  setStartError(null)
                  setStartNonce((value) => value + 1)
                }}
              >
                重试
              </Button>
            )
          }
        />
      )}

      {session === null && startError === null && <Spin style={{ display: 'block', margin: '40px auto' }} />}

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
                    if (sessionStateRef.current === 'paused') {
                      // 验证超时等被服务端暂停：先恢复会话再播（直接播不会记账）
                      void continueWatching()
                      return
                    }
                    if (sessionStateRef.current === 'ended') {
                      reenter()
                      return
                    }
                    // 暂停后继续（含上限恢复）：不回退上一拍；上限是否解除由服务端每拍判定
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
      {sessionState === 'paused' && (
        <button
          type="button"
          style={{
            width: '100%',
            height: 48,
            marginTop: 12,
            borderRadius: 8,
            border: 'none',
            background: LEARN_PRIMARY,
            color: '#fff',
            fontSize: 16,
            fontWeight: 500,
          }}
          onClick={() => void continueWatching()}
        >
          继续学习
        </button>
      )}
      {sessionState === 'ended' && (
        <button
          type="button"
          style={{
            width: '100%',
            height: 48,
            marginTop: 12,
            borderRadius: 8,
            border: 'none',
            background: LEARN_PRIMARY,
            color: '#fff',
            fontSize: 16,
            fontWeight: 500,
          }}
          onClick={reenter}
        >
          重新进入本节
        </button>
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

      {challenge !== null && challenge.kind === 'face' && (
        <FaceChallengeOverlay
          challengeId={challenge.id}
          remaining={challenge.remaining}
          onPassed={(view) => {
            setChallenge(null)
            sessionRef.current = view.session_token
            heartbeatStoppedRef.current = false
          }}
          onSettled={() => {
            // 最终失败/超时：会话已被服务端暂停；清遮罩，状态提示由下一拍/提示条给出
            setChallenge(null)
          }}
        />
      )}

      {challenge !== null && challenge.kind === 'tap' && (
        <ChallengeOverlay
          remaining={challenge.remaining}
          onPass={async () => {
            try {
              await passChallenge(challenge.id)
              setChallenge(null)
              heartbeatStoppedRef.current = false
            } catch (error) {
              // 多半是验证超时（服务端已把会话转暂停）：先恢复会话，恢复成功就接着学；
              // 恢复也失败才把错误交给遮罩（显示「再试一次／刷新页面」出口）
              const token = sessionRef.current
              if (token === null) throw error
              try {
                const view = await resumeSession(token)
                setChallenge(null)
                acceptSessionView(view)
                heartbeatStoppedRef.current = false
                messageApi.info('验证已超时，会话已恢复；请重新开始本节学习')
              } catch {
                // 恢复失败：落到遮罩失败出口
                throw error
              }
            }
          }}
        />
      )}
    </div>
  )
}
