'use client'

// 出具登记页工具栏上的「当前流水号」：全产品共用、按天重计。有出具权限的人点开可以手动设置。
// 静态时与旁边几格统计同款（steel 标签 + charcoal 等宽数字），笔形图标常驻说明这一格可改。

import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { App, Button, Input, Popover, Tooltip } from 'antd'
import { EditOutlined } from '@ant-design/icons'
import { fetchCoaSerialStatus, setCoaSerialCurrent } from '@/lib/api/qa'
import type { CoaSerialStatus } from '@/types/qa'
import styles from './CoaSerialCounter.module.css'

/** 设成这个号之后下一份出具拿几；不是「今天的日期 + 至少两位且不为 0 的序号」时为 null。 */
function nextSerialOf(input: string, day: string): string | null {
  const text = input.trim()
  const seq = text.slice(day.length)
  if (!text.startsWith(day) || !/^[0-9]{2,}$/.test(seq) || Number(seq) < 1) return null
  return `${day}${String(Number(seq) + 1).padStart(2, '0')}`
}

export function CoaSerialCounter({ editable }: { editable: boolean }) {
  const { message } = App.useApp()
  const queryClient = useQueryClient()
  const statusQuery = useQuery({
    queryKey: ['qa', 'coa', 'serial'],
    queryFn: fetchCoaSerialStatus,
  })
  const [open, setOpen] = useState(false)
  const status = statusQuery.data
  const shown = status
    ? (status.current ?? '—')
    : statusQuery.isError
      ? '读取失败'
      : '…'

  const save = useMutation({
    mutationFn: setCoaSerialCurrent,
    onSuccess: (next) => {
      message.success(`当前流水号已设为 ${next.current}`)
      setOpen(false)
      // 进度变了：这一格和台账跟着刷新
      void queryClient.invalidateQueries({ queryKey: ['qa', 'coa'] })
    },
    onError: (error) =>
      message.error(
        error instanceof Error && error.message ? error.message : '设置失败，请稍后重试'
      ),
  })

  // 静态度数同时给出「当前」和「下一份」：今天还没发过号时 current 是空的，只显示一个「—」看不出这一格是什么
  const chip = (
    <>
      当前流水号
      <b>{shown}</b>
      {status && <span className={styles.next}>下一份 {status.next}</span>}
      {editable && <EditOutlined className={styles.editIcon} />}
    </>
  )

  if (!editable) {
    return (
      <Tooltip title="全产品共用，每天从 01 重新计">
        <span className={`${styles.trigger} ${styles.readonly}`}>{chip}</span>
      </Tooltip>
    )
  }
  return (
    <Popover
      trigger="click"
      placement="bottomLeft"
      open={open}
      onOpenChange={(next) => {
        if (!save.isPending) setOpen(next)
      }}
      arrow={false}
      styles={{ container: { padding: 0 } }}
      // 关着时内容也必须可渲染：antd 的 Popover 在 content 为空时不打开浮层。
      // 面板随浮层销毁重建：每次打开都按最新进度预填，关掉就丢掉没保存的输入
      destroyOnHidden
      content={
        status ? (
          <SerialEditor
            status={status}
            saving={save.isPending}
            onSave={(value) => save.mutate(value)}
            onClose={() => setOpen(false)}
          />
        ) : (
          <div className={styles.editor}>
            <p className={styles.hint}>{statusQuery.isError ? '读取失败，请刷新页面重试' : '正在读取…'}</p>
          </div>
        )
      }
    >
      <button
        type="button"
        className={styles.trigger}
        aria-label={`当前流水号 ${shown}，下一份 ${status?.next ?? '待定'}，点击手动设置`}
      >
        {chip}
      </button>
    </Popover>
  )
}

/** 设置面板：当前 / 下一份两行事实，输入框随敲随算「保存后下一份是几」。 */
function SerialEditor({
  status,
  saving,
  onSave,
  onClose,
}: {
  status: CoaSerialStatus
  saving: boolean
  onSave: (value: string) => void
  onClose: () => void
}) {
  const [value, setValue] = useState(status.current ?? '')
  const next = nextSerialOf(value, status.day)
  const submit = () => {
    if (next && !saving) onSave(value.trim())
  }

  return (
    <div
      className={styles.editor}
      onKeyDown={(e) => {
        if (e.key === 'Escape') {
          e.stopPropagation()
          onClose()
        }
      }}
    >
      <dl className={styles.facts}>
        <dt>当前</dt>
        <dd>{status.current ?? '今天还没发过'}</dd>
        <dt>下一份</dt>
        <dd>{status.next}</dd>
      </dl>
      <Input
        autoFocus
        size="small"
        maxLength={32}
        inputMode="numeric"
        aria-label="设为当前流水号"
        placeholder={`如 ${status.day}20`}
        value={value}
        disabled={saving}
        onChange={(e) => setValue(e.target.value)}
        onPressEnter={submit}
      />
      <p className={styles.hint} aria-live="polite">
        {next
          ? `保存后，下一份出具的流水号是 ${next}`
          : `以今天的日期 ${status.day} 开头，后接两位以上序号`}
      </p>
      <div className={styles.actions}>
        <Button size="small" disabled={saving} onClick={onClose}>
          取消
        </Button>
        <Button size="small" type="primary" loading={saving} disabled={!next} onClick={submit}>
          保存
        </Button>
      </div>
    </div>
  )
}
