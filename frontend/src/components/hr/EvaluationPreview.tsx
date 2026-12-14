'use client'

// 培训效果评估表的页面预览（打印/导出 Word 的内容与这里一致）。
// 统计区默认按「名单人员全部实到」预填：实到 = 参加考核 = 名单人数，优秀按比例、其余合格、不合格 0；
// 上方工具条可改实到/参加考核/优秀（合格自动 = 参加考核 − 优秀），清空则统计区留空（___）。
// 工具条只在页面显示，打印时隐藏（父组件的打印样式 .eval-stats-editor）。

import { Button, InputNumber, Space } from 'antd'
import { ReloadOutlined } from '@ant-design/icons'
import type { SopEvaluationStats } from '@/types/hr'
import { randomStats } from './sop-training/SopMaterialsModal'

interface Props {
  topicStr: string; dateStr: string; trainingMethodValue: string
  trainerValue: string; assessmentMethodValue: string; deptValue: string
  traineeDepts: string[]; previewNames: any[]; evalDurationHours: string | number | undefined
  /** 培训对象全文（厂级一级培训与导出同一句）；不传时沿用受训部门 */
  traineeText?: string
  /** 名单外的病假/产假/事假人数（名单的「员工状态」，「缺席原因」栏另行列示，不占应到人数） */
  sickLeave: number; maternityLeave: number; personalLeave: number
  /** 统计：null = 留空（打印 ___） */
  stats: SopEvaluationStats | null
  onChange: (stats: SopEvaluationStats | null) => void
  /** 统计填得不对的提示（有值时导出按钮不可用） */
  issue: string
}

const R = { border:'1px solid #666', padding:'4px 8px', fontSize:12, lineHeight:1.5 } as const
const H = { ...R, background:'#e8e8e8', fontWeight:600, textAlign:'center' as const, width:'10%' }

export default function EvaluationPreview(p: Props) {
  const names = p.previewNames?.length || 0
  const stats = p.stats
  // 统计区留空时打印 ___
  const blank = (v: number | null | undefined) => (stats && v != null ? v : '___')
  // 改一格时合格跟着重算（合格 = 参加考核 − 优秀，不给输入）
  const base: SopEvaluationStats = stats ?? { actual_count: 0, exam_count: 0, excellent_count: 0, qualified_count: 0 }
  const change = (patch: Partial<SopEvaluationStats>) => {
    const next = { ...base, ...patch }
    p.onChange({ ...next, qualified_count: Math.max(next.exam_count - next.excellent_count, 0) })
  }
  const participation = stats && names > 0 ? Math.round((stats.actual_count / names) * 100) : null
  // 不合格恒 0 → 合格率 100%；没人参加考核时不写
  const passRate = stats ? (stats.exam_count > 0 ? '100%' : '—') : null

  const field = (label: string, key: 'actual_count' | 'exam_count' | 'excellent_count', max: number) => (
    <label className="flex items-center gap-1.5 whitespace-nowrap">
      {label}
      <InputNumber
        size="small" min={0} max={max}
        value={stats ? stats[key] : null}
        onChange={(v) => {
          const value = v ?? 0
          if (key === 'actual_count') change({ actual_count: value })
          else if (key === 'exam_count') change({ exam_count: value })
          else change({ excellent_count: value })
        }}
        style={{ width: 84 }}
      />
    </label>
  )

  return (
    <div>
      {/* 统计工具条：只在页面显示，打印时隐藏 */}
      <div className="eval-stats-editor flex flex-wrap items-center gap-x-4 gap-y-2 mb-3 text-[13px]">
        <span className="font-medium">评估统计</span>
        {field('实到人数', 'actual_count', names)}
        {field('参加考核', 'exam_count', stats?.actual_count ?? names)}
        {field('优秀人数', 'excellent_count', stats?.exam_count ?? names)}
        <span className="text-[var(--color-steel)]">合格 {stats ? stats.qualified_count : '—'}（= 参加考核 − 优秀）</span>
        <Space size={4}>
          <Button
            size="small"
            icon={<ReloadOutlined />}
            disabled={names === 0}
            onClick={() => p.onChange(randomStats({ expected_count: names, sick_leave: 0, maternity_leave: 0, personal_leave: 0 }))}
          >
            重新随机优秀人数
          </Button>
          <Button size="small" disabled={names === 0} onClick={() => p.onChange(null)}>清空</Button>
        </Space>
        <span className="text-[var(--color-steel)] basis-full">
          {names === 0
            ? '先选择应出席受训人员，统计默认按名单人员全部实到填写。'
            : stats
              ? `默认名单人员全部实到、全部参加考核（不合格恒 0）；有人缺席或考核结果不同，可改上面的数字。将写入：参与率 ${participation}%、合格率 ${passRate}。`
              : '统计区留空：评估表导出为空白，培训后再填。'}
        </span>
        {p.issue && <span className="basis-full text-[var(--color-error)]">{p.issue}</span>}
      </div>

      <div className="text-xs text-gray-500 mb-1">QR.SOP.PM.003/18（格式） P8/12</div>
      <div className="text-center text-lg font-bold mb-1">丽珠集团福州福兴医药有限公司</div>
      <div className="text-center text-xl font-bold mb-4">培训效果评估表</div>
      <table style={{ width:'100%', borderCollapse:'collapse', fontSize:12 }}>
        <colgroup>
          <col style={{width:'8%'}} /><col style={{width:'8%'}} /><col style={{width:'7%'}} />
          <col style={{width:'7%'}} /><col style={{width:'5%'}} /><col style={{width:'7%'}} />
          <col style={{width:'7%'}} /><col style={{width:'7%'}} /><col style={{width:'5%'}} />
          <col style={{width:'7%'}} /><col style={{width:'7%'}} /><col style={{width:'7%'}} />
          <col style={{width:'6%'}} /><col style={{width:'6%'}} /><col style={{width:'3%'}} />
          <col style={{width:'3%'}} />
        </colgroup>
        <tbody>
          <tr><td style={H} colSpan={15}>培训内容 Training content</td></tr>
          <tr><td style={R} colSpan={15}>{p.topicStr || '___'}</td></tr>
          <tr>
            <td style={H} colSpan={8}>培训日期 Training date</td>
            <td style={H} colSpan={7}>课 时 Hours</td>
          </tr>
          <tr>
            <td style={R} colSpan={8}>{p.dateStr || '___'}</td>
            <td style={R} colSpan={7}>{String(p.evalDurationHours || '___')}</td>
          </tr>
          <tr>
            <td style={H} colSpan={8}>培训方式 Training method</td>
            <td style={H} colSpan={7}>培训师 Trainer</td>
          </tr>
          <tr>
            <td style={R} colSpan={8}>{p.trainingMethodValue || '___'}</td>
            <td style={R} colSpan={7}>{p.trainerValue || '___'}</td>
          </tr>
          <tr><td style={H} colSpan={15}>培训教材 Training materials</td></tr>
          <tr><td style={R} colSpan={15}>___</td></tr>
          <tr><td style={H} colSpan={15}>培训对象 Trainees · 部门/班组/人员：{p.traineeText || p.traineeDepts.join('、') || p.deptValue || '___'}</td></tr>
          <tr>
            <td style={H} colSpan={2}>应到人数</td><td style={R} colSpan={4}>{names}</td>
            <td style={H} colSpan={2}>实到人数</td><td style={R} colSpan={7}>{blank(stats?.actual_count)}</td>
          </tr>
          <tr>
            <td style={H} colSpan={2}>缺席原因</td>
            {/* 事假 = 名单上标了事假的人 + 应到而未到的人 */}
            <td style={H} colSpan={2}>事假</td><td style={R} colSpan={2}>{stats ? p.personalLeave + Math.max(names - stats.actual_count, 0) : '___'}</td>
            <td style={H} colSpan={2}>病假</td><td style={R} colSpan={3}>{blank(p.sickLeave)}</td>
            <td style={H} colSpan={2}>产假</td><td style={R} colSpan={2}>{blank(p.maternityLeave)}</td>
          </tr>
          <tr>
            <td style={H} colSpan={5}>考核方式 Assessment method</td>
            <td style={R} colSpan={5}>{p.assessmentMethodValue || '___'}</td>
            <td style={H} colSpan={3}>参加考核人数</td>
            <td style={R} colSpan={2}>{stats ? stats.exam_count : names}</td>
          </tr>
          <tr><td style={H} colSpan={15}>缺席人员处理方式：返岗一周内组织再培训并考核</td></tr>
          <tr>
            <td style={H} colSpan={5}>评价标准</td>
            <td style={R} colSpan={5}>优 ≥90</td>
            <td style={R} colSpan={5}>合格 ≥80且＜90 &nbsp; 不合格 ＜80</td>
          </tr>
          <tr>
            <td style={H} colSpan={5}>考核结果</td>
            <td style={H} colSpan={2}>优</td><td style={R} colSpan={3}>{blank(stats?.excellent_count)}</td>
            <td style={H} colSpan={2}>合格</td><td style={R} colSpan={3}>{blank(stats?.qualified_count)}</td>
          </tr>
          <tr>
            <td style={H} colSpan={5}></td>
            <td style={H} colSpan={2}>不合格</td><td style={R} colSpan={3}>{stats ? 0 : '___'}</td>
            <td style={H} colSpan={2}>缺考</td><td style={R} colSpan={3}>{stats ? Math.max(stats.actual_count - stats.exam_count, 0) : '___'}</td>
          </tr>
          {['第一次','第二次','第三次'].map(label => (
            <tr key={label}>
              <td style={H} colSpan={5}>{label}补考结果</td>
              <td style={H} colSpan={2}>优</td><td style={R} colSpan={3}>—</td>
              <td style={H} colSpan={2}>合格</td><td style={R} colSpan={3}>—</td>
            </tr>
          ))}
          <tr>
            <td style={H} colSpan={15}>
              {stats && participation != null
                ? `培训效果总结：参与率 ${participation}%，合格率 ${passRate}`
                : '培训效果总结：参与率 ___%，合格率 ___%'}
            </td>
          </tr>
          <tr><td style={H} colSpan={15}>备注 Remark：——</td></tr>
        </tbody>
      </table>
    </div>
  )
}
