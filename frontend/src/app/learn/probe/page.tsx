import { ProbePanel } from '@/components/safety/learn/worker/ProbePanel'

export const dynamic = 'force-dynamic'

/** 真机探针页（原 L2-00）：五项一次跑完；结果只在浏览器与后端进程内存里。 */
export default function LearnProbePage() {
  return <ProbePanel />
}
