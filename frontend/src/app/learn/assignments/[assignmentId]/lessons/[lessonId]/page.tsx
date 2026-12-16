import { LessonView } from '@/components/safety/learn/worker/LessonView'

export const dynamic = 'force-dynamic'

/** 学习页：视频播放器／教材阅读器共用壳。 */
export default function WorkerLessonPage({
  params,
}: {
  params: Promise<{ assignmentId: string; lessonId: string }>
}) {
  return <LessonView params={params} />
}
