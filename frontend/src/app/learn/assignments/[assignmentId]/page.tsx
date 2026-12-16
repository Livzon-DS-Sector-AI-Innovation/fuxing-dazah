import { AssignmentDetail } from '@/components/safety/learn/worker/AssignmentDetail'

export const dynamic = 'force-dynamic'

/** 任务详情：小节列表（顺序解锁）。 */
export default function WorkerAssignmentPage({
  params,
}: {
  params: Promise<{ assignmentId: string }>
}) {
  return <AssignmentDetail params={params} />
}
