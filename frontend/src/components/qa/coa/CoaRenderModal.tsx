'use client'

import { useId, useState } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { useRouter } from 'next/navigation'
import { Alert, App, Button, Modal, Segmented, Spin, Tag } from 'antd'
import { DownloadOutlined, LinkOutlined, PrinterOutlined } from '@ant-design/icons'
import {
  checkCoaRender,
  coaPrintUrl,
  downloadCoaRender,
  generateCoaSerial,
} from '@/lib/api/qa'
import type { CoaConclusionChoice, CoaRenderBlocking, CoaRenderConclusion, CoaReport } from '@/types/qa'
import {
  autoChoice,
  blockingMessage,
  canOfferSwitch,
  choiceNote,
  conclusionSegments,
  markCaption,
  reasonLead,
  showCompactRow,
  wordingPreview,
} from './coaConclusionModel'
import { describeSlot } from './coaTemplateBindingModel'
import styles from './CoaRenderModal.module.css'

export interface CoaRenderModalProps {
  report: CoaReport
  /** 重开：出过的记录先换一个系统流水号，再重新出具（原流水号的留档保留）。 */
  reissue?: boolean
  /** 标准页靠产品码/模板码定位到这份标准（URL 参数），缺项处理完回去接着做 */
  productCode: string
  standardCode: string
  onClose: () => void
  /** 有字段没登记值：关闭本框去补录（打开编辑表单） */
  onEdit: () => void
}

const errorText = (error: unknown, fallback: string) =>
  error instanceof Error && error.message ? error.message : fallback

const UNBOUND_NOUN = { unbound_items: '个项目', unbound_batch: '项批次信息' } as const

type RenderMode = 'issue' | 'again' | 'reissue'

/** 按钮和完成提示跟这次的动作走：首次出具 / 沿用当前流水号再出一份 / 重开换号。 */
const ACTION_TEXT: Record<RenderMode, { verb: string; print: string; download: string }> = {
  issue: { verb: '出具', print: '出具并打印', download: '出具并下载' },
  again: { verb: '生成', print: '快速打印', download: '下载 COA' },
  reissue: { verb: '重开', print: '重开并打印', download: '重开并下载' },
}

/** 结论二选一：控件上只有「符合 / 不符合」两个短标签，选中的那句用语按纸面段落预览在下面。
 *  labelledBy 指向说明表里现成的「结论」标签；判定区里没有现成标签，就自己带一个（label）。 */
function ConclusionChoice({
  conclusion,
  choice,
  onPick,
  labelledBy,
  label,
}: {
  conclusion: CoaRenderConclusion
  choice: CoaConclusionChoice
  onPick: (next: CoaConclusionChoice) => void
  labelledBy?: string
  label?: string
}) {
  const ownId = useId()
  const note = choiceNote(conclusion)
  return (
    <div className={styles.choice}>
      <div className={styles.choiceHead}>
        {label && (
          <span id={ownId} className={styles.choiceLabel}>
            {label}
          </span>
        )}
        <Segmented<CoaConclusionChoice>
          size="small"
          value={choice}
          aria-labelledby={labelledBy ?? (label ? ownId : undefined)}
          options={conclusionSegments(conclusion).map((segment) => ({
            value: segment.choice,
            disabled: segment.disabled,
            label: (
              // 选了「不符合」：标签用出具页「超标」的深红——这份 COA 写的是不符合
              <span
                className={
                  segment.choice === 'negative' && choice === 'negative'
                    ? styles.nonconformLabel
                    : undefined
                }
              >
                {segment.label}
              </span>
            ),
          }))}
          onChange={(next) => onPick(next)}
        />
      </div>
      {note && <p className={styles.choiceNote}>{note}</p>}
      <p className={styles.choicePreview}>{wordingPreview(conclusion, choice)}</p>
    </div>
  )
}

export function CoaRenderModal({
  report,
  reissue = false,
  productCode,
  standardCode,
  onClose,
  onEdit,
}: CoaRenderModalProps) {
  // 没出具过的记录这次就是「出具」；出过的再点生成是沿用当前流水号再出一份
  const mode: RenderMode = reissue ? 'reissue' : (report.issued_count ?? 0) > 0 ? 'again' : 'issue'
  const action = ACTION_TEXT[mode]
  const { message } = App.useApp()
  const router = useRouter()
  const queryClient = useQueryClient()
  // 说明表里「结论」标签的 id：分段选择控件用它当可访问名称
  const conclusionLabelId = useId()
  // 这次弹窗里刚生成出来的流水号：有了它才放出出具按钮
  const [generated, setGenerated] = useState<string | null>(null)
  // 人工指定的结论；null = 按系统判定走（判符合出「符合」用语，判不符合只能出「不符合」）
  const [picked, setPicked] = useState<CoaConclusionChoice | null>(null)
  const preflight = useMutation({
    mutationFn: (conclusion: CoaConclusionChoice | null) => checkCoaRender(report.id, conclusion),
  })
  // 结论按登记结果由后端现判；选了哪一项以最新的预检为准
  const conclusion = preflight.data?.conclusion ?? null
  const choice: CoaConclusionChoice | null = picked ?? (conclusion ? autoChoice(conclusion) : null)
  const pick = (next: CoaConclusionChoice) => {
    setPicked(next)
    preflight.mutate(next)
  }
  const generate = useMutation({
    mutationFn: () => generateCoaSerial(report.id, reissue),
    onSuccess: ({ serial_no }) => {
      setGenerated(serial_no)
      // 号已经写回记录：台账那一行的流水号要跟着变；再预检一遍，出文件的按钮才出来
      void queryClient.invalidateQueries({ queryKey: ['qa', 'coa'] })
      message.success(`已${reissue ? '换新' : '生成'}流水号 ${serial_no}`)
      preflight.mutate(picked)
    },
  })
  const download = useMutation({
    mutationFn: async () => ({
      blob: await downloadCoaRender(report.id, choice),
      filename: preflight.data?.filename ?? `${report.batch_no}_COA.docx`,
    }),
    onSuccess: ({ blob, filename }) => {
      // 下载走 <a download>：File System Access 的保存对话框不是跨浏览器基线
      const url = URL.createObjectURL(blob)
      const anchor = document.createElement('a')
      anchor.href = url
      anchor.download = filename
      document.body.append(anchor)
      anchor.click()
      anchor.remove()
      // 过早回收会让个别浏览器拿不到文件
      window.setTimeout(() => URL.revokeObjectURL(url), 1000)
      // 出文件即留档：验证弹窗里的生成记录、记录上的出具次数都要跟着变
      void queryClient.invalidateQueries({ queryKey: ['qa', 'coa'] })
      message.success(`已${action.verb}并留档 ${filename}`)
      onClose()
    },
  })
  // 新标签页里打开打印版：PDF 由浏览器阅读器显示，用它自带的打印按钮打印。window.open
  // 必须在点击事件里同步调用，否则会被弹窗拦截；返回 null 就是被拦了
  const openPrint = () => {
    const opened = window.open(coaPrintUrl(report.id, choice), '_blank')
    if (!opened) {
      message.warning('浏览器拦截了新窗口，请允许本站弹出窗口后重试')
      return
    }
    opened.opener = null
    // 重开一次只换一个号：打印版在新标签页里出，这边跟着关掉，免得同一弹窗再点一次又换一个号
    if (reissue) onClose()
  }

  const check = preflight.data
  const busy = generate.isPending || download.isPending
  // 结论被拦时后端给的一句话（去哪里、补什么）；没有结论类拦截为空串
  const conclusionBlock = blockingMessage(check?.blocking ?? [])
  // 流水号是出具前明确的一步：记录上没有号（重开则是还没换新号）时，先让人点「生成流水号」
  const serial = generated ?? check?.serial_no ?? null
  const needsSerial = check != null && (reissue ? generated == null : serial == null)
  // 流水号缺失由「生成流水号」按钮解决，不再混在「缺登记值」的清单里
  const missing =
    check?.blocking.filter(
      (b): b is Extract<CoaRenderBlocking, { kind: 'missing' }> =>
        b.kind === 'missing' && !(b.field === 'batch:serial_no' && needsSerial)
    ) ?? []
  const stale = check?.blocking.filter((b) => b.kind === 'stale') ?? []
  const missingItems = missing.filter((b) => b.item).map((b) => b.label)
  const missingBatch = missing.filter((b) => !b.item).map((b) => b.label)
  const noEnglish = check?.warnings.filter((w) => w.kind === 'no_english') ?? []
  // 有登记值、但模板里没有标注位置的项目 / 批次信息（确认标注时认可的不写入）：提示而不拦
  const unbound = (check?.warnings ?? []).filter(
    (w) => w.kind === 'unbound_items' || w.kind === 'unbound_batch'
  )
  const goFixTemplate = () =>
    router.push(`/qa/coa/standards?product=${encodeURIComponent(productCode)}&standard=${encodeURIComponent(standardCode)}`)

  return (
    <Modal
      title={`${reissue ? '重开' : '生成'} COA — 批号 ${report.batch_no}`}
      open
      onCancel={onClose}
      width={620}
      mask={{ closable: !busy }}
      keyboard={!busy}
      afterOpenChange={(open) => {
        if (open && !preflight.data && !preflight.isPending) preflight.mutate(null)
      }}
      footer={
        <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8 }}>
          <Button onClick={onClose} disabled={busy}>
            关闭
          </Button>
          {missing.length > 0 && (
            <Button onClick={onEdit} disabled={busy}>
              去补录
            </Button>
          )}
          {stale.length > 0 && (
            <Button icon={<LinkOutlined />} onClick={goFixTemplate}>
              去核对模板标注
            </Button>
          )}
          {needsSerial ? (
            <Button
              type="primary"
              loading={generate.isPending}
              disabled={preflight.isPending}
              onClick={() => generate.mutate()}
            >
              {reissue ? '生成新流水号' : '生成流水号'}
            </Button>
          ) : (
            check?.ok && (
              <>
                <Button
                  icon={<PrinterOutlined />}
                  onClick={openPrint}
                  disabled={download.isPending || preflight.isPending}
                >
                  {action.print}
                </Button>
                <Button
                  type="primary"
                  icon={<DownloadOutlined />}
                  loading={download.isPending}
                  disabled={preflight.isPending}
                  onClick={() => download.mutate()}
                >
                  {action.download}
                </Button>
              </>
            )
          )}
        </div>
      }
    >
      {preflight.isPending && (
        <div style={{ display: 'grid', gap: 12, justifyItems: 'center', padding: '36px 0' }}>
          <Spin />
          <span style={{ color: 'var(--color-slate)', fontSize: 13 }}>正在预检…</span>
        </div>
      )}

      {preflight.isError && (
        <Alert
          type="error"
          showIcon
          title="这份报告现在不能生成 COA"
          description={errorText(preflight.error, '请稍后重试')}
          action={
            <Button size="small" icon={<LinkOutlined />} onClick={goFixTemplate}>
              去客户标准页处理
            </Button>
          }
        />
      )}

      {check && (
        <div style={{ display: 'grid', gap: 12 }}>
          {/* 系统判不符合：先看到判定和理由，再看到流水号。每条理由以 COA 上实际印出来的写法（@5.6%）开头 */}
          {conclusion?.judged === 'nonconform' && (
            <section className={styles.verdict} role="status">
              <p className={styles.verdictTitle}>系统判定：不符合</p>
              <ul className={styles.reasons}>
                {conclusion.reasons.map((reason) => (
                  <li key={`${reason.item_id}-${reason.kind}`}>
                    <span className={styles.reasonLead}>{reasonLead(reason, check.writes)}</span>
                    <span className={styles.reasonItem}>{reason.item}</span>
                    {reason.detail && <span className={styles.reasonDetail}>{reason.detail}</span>}
                  </li>
                ))}
              </ul>
              {markCaption(conclusion.reasons, check.writes) && (
                <p className={styles.verdictNote}>
                  {markCaption(conclusion.reasons, check.writes)}
                </p>
              )}
              {conclusion.slot_bound && (
                <div className={styles.verdictChoice}>
                  <ConclusionChoice
                    conclusion={conclusion}
                    choice={choice ?? autoChoice(conclusion)}
                    onPick={pick}
                    label="结论"
                  />
                </div>
              )}
              {conclusionBlock && (
                <div className={styles.verdictAction}>
                  <span className={styles.verdictNote}>{conclusionBlock}</span>
                  <Button size="small" icon={<LinkOutlined />} onClick={goFixTemplate}>
                    去核对模板标注
                  </Button>
                </div>
              )}
            </section>
          )}
          {/* 即将印到 COA 上的流水号：出文件之前先让人看清是哪个号；没有号就先生成 */}
          <div className={styles.serialStrip}>
            <span className={styles.serialLabel}>流水号</span>
            {serial ? (
              <span className={styles.serialValue}>{serial}</span>
            ) : (
              <span className={styles.serialEmpty}>还没有流水号</span>
            )}
            {generated !== null && generated === serial ? (
              <Tag color="success">系统分配</Tag>
            ) : mode === 'again' ? (
              <Tag>沿用</Tag>
            ) : null}
          </div>
          {needsSerial && !reissue && (
            <p className={styles.serialNote}>
              出具前先生成流水号：系统按「当天日期 + 全产品当日序号」编号，生成后写回这条记录。
            </p>
          )}
          {reissue && report.serial_no && (
            <p className={styles.serialNote}>
              重开会换新流水号。原流水号 {report.serial_no} 的文件仍可在「历史」里下载。
            </p>
          )}
          {generate.isError && (
            <Alert
              type="error"
              showIcon
              title="流水号没有生成"
              description={errorText(generate.error, '请稍后重试')}
            />
          )}
          {check.ok && download.isError && (
            <Alert
              type="error"
              showIcon
              title="生成失败"
              description={errorText(download.error, '请稍后重试')}
            />
          )}
          {check.ok && (
            <>
              {/* 下载前先讲清楚：按哪份模板、写进去多少内容、出什么文件 */}
              <dl
                style={{
                  display: 'grid',
                  gridTemplateColumns: 'auto minmax(0, 1fr)',
                  gap: '6px 16px',
                  margin: 0,
                  fontSize: 13,
                  lineHeight: 1.6,
                }}
              >
                <dt style={{ color: 'var(--color-steel)' }}>模板</dt>
                <dd style={{ margin: 0, overflowWrap: 'anywhere' }}>
                  {check.template || '（未记录文件名）'}
                </dd>
                <dt style={{ color: 'var(--color-steel)' }}>写入</dt>
                <dd style={{ margin: 0 }}>
                  {check.written
                    ? `${check.written.positions} 个位置（批次信息 ${check.written.batch} 项 · 检测结果 ${check.written.items} 项）`
                    : '按已确认的模板标注'}
                </dd>
                {/* 结论位没绑的不出这一行；判不符合的结论在判定区里选，这里不再重复。
                    能切换才给控件，「不符合」用语没填的只显示将要写的那句 */}
                {conclusion && showCompactRow(conclusion) && (
                  <>
                    <dt id={conclusionLabelId} style={{ color: 'var(--color-steel)' }}>
                      结论
                    </dt>
                    <dd style={{ margin: 0, minWidth: 0 }}>
                      {canOfferSwitch(conclusion) ? (
                        <ConclusionChoice
                          conclusion={conclusion}
                          choice={choice ?? autoChoice(conclusion)}
                          onPick={pick}
                          labelledBy={conclusionLabelId}
                        />
                      ) : (
                        <p className={styles.choicePreview}>{wordingPreview(conclusion, 'positive')}</p>
                      )}
                    </dd>
                  </>
                )}
                <dt style={{ color: 'var(--color-steel)' }}>文件</dt>
                <dd style={{ margin: 0, overflowWrap: 'anywhere' }}>{check.filename}</dd>
                <dt style={{ color: 'var(--color-steel)' }}>打印</dt>
                <dd style={{ margin: 0 }}>
                  在新标签页打开 PDF，用阅读器里的打印按钮打印；首次打开约需数秒
                </dd>
              </dl>
              {noEnglish.length > 0 && (
                <Alert
                  type="warning"
                  showIcon
                  title="有判定词没有英文对照，COA 上只会出现中文"
                  description={`${[...new Set(noEnglish.map((w) => w.text))].join('、')}。可在模板标注的「判定词英文对照」里补上后重新生成。`}
                />
              )}
              {unbound.map((warning) => (
                <Alert
                  key={warning.kind}
                  type="warning"
                  showIcon
                  title={`有 ${warning.count} ${UNBOUND_NOUN[warning.kind]}有登记值，但模板里没有标注位置`}
                  description={`不会出现在 COA 上：${warning.labels.join('、')}${warning.count > warning.labels.length ? ' 等' : ''}。`}
                />
              ))}
            </>
          )}
        </div>
      )}

      {check &&
        !check.ok &&
        (missing.length > 0 ||
          stale.length > 0 ||
          (conclusionBlock !== '' && conclusion?.judged !== 'nonconform')) && (
        <div style={{ display: 'grid', gap: 12, marginTop: 12 }}>
          {conclusionBlock && conclusion?.judged !== 'nonconform' && (
            <Alert type="error" showIcon title={conclusionBlock} />
          )}
          {missing.length > 0 && (
            <Alert
              type="error"
              showIcon
              title={`有 ${missing.length} 个字段没有登记值，不能生成`}
              description={
                <div style={{ display: 'grid', gap: 4 }}>
                  <span>COA 上不许带着模板旧值或空白出报告。补录后重新生成。</span>
                  {missingItems.length > 0 && <span>检测结果：{missingItems.join('、')}</span>}
                  {missingBatch.length > 0 && <span>批次信息：{missingBatch.join('、')}</span>}
                </div>
              }
            />
          )}
          {stale.length > 0 && (
            <Alert
              type="error"
              showIcon
              title="输出里还能找到模板的旧批号/旧日期，不能生成"
              description={
                <div style={{ display: 'grid', gap: 4 }}>
                  <span>说明模板里有位置没标注到。请到客户标准里重新核对模板标注。</span>
                  {stale.map((item) => (
                    <span key={item.sample}>
                      旧值「{item.sample}」还留在：{item.found_in.map(describeSlot).join('、')}
                    </span>
                  ))}
                </div>
              }
            />
          )}
        </div>
      )}
    </Modal>
  )
}
