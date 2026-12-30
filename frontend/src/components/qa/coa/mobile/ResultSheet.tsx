'use client'

import { useEffect, useId, useRef, useState } from 'react'
import { ExclamationCircleFilled, InfoCircleOutlined } from '@ant-design/icons'
import type { CoaMethodRow } from '@/types/qa'
import { useSettledInput } from '../CoaLimitFlag'
import { focusNextResultInput } from '../CoaResultInput'
import { editResultDraft, switchResultMode } from '../coaResultDraft'
import type { CoaResultDraft, CoaResultMode } from '../coaResultDraft'
import { limitHitDetail, limitHitLabel, mergedRowLimitHit } from '../coaSpecLimit'
import { groupRowsByMethod, resultDraftOf, sopShortLabel } from './coaMobileModel'
import styles from './coaMobile.module.css'

/**
 * 检验结果录入单（移动端）：该批次的检测项目按检验方法 SOP 分组，一行填一次、各模板同步。
 * 分组表头滚动时吸在批号栏下面，检验员滚到自己的 SOP 就能停下来填。
 * 越界只提醒不拦：停手或离开输入框后，行左缘出色条、输入框下直接写出原因（触屏没有悬停）。
 */
export function ResultSheet({
  rows,
  templateCount,
  overrides,
  onDraftChange,
  saving,
}: {
  rows: CoaMethodRow[]
  /** 结果会写进几个模板 */
  templateCount: number
  /** 本次改过的格（没改的行由已登记的值派生，不镜像进这里） */
  overrides: Readonly<Record<string, CoaResultDraft>>
  onDraftChange: (code: string, draft: CoaResultDraft) => void
  /** 保存进行中：锁住所有输入 */
  saving: boolean
}) {
  const settling = useSettledInput()
  const baseId = useId()
  const groups = groupRowsByMethod(rows)
  // 导航和分组表头只显示 SOP 号末四位；末四位撞号时退回完整编号，避免选错
  const shortLabels = groups.map((group) =>
    group.key ? (sopShortLabel(group.key) ?? group.key) : null,
  )
  const shortLabelTotals = new Map<string, number>()
  shortLabels.forEach((label) => {
    if (label !== null) shortLabelTotals.set(label, (shortLabelTotals.get(label) ?? 0) + 1)
  })
  const groupLabels = groups.map((group, index) => {
    const short = shortLabels[index]
    const unique = short !== null && (shortLabelTotals.get(short) ?? 0) === 1
    return {
      nav: group.key ? (unique ? short : group.key) : '未标注',
      heading: group.key ? (unique ? short : group.key) : '未标注检验方法',
    }
  })
  const showSopNav = groups.length > 1
  const [activeIndex, setActiveIndex] = useState(0)
  const navRef = useRef<HTMLElement | null>(null)
  const chipRefs = useRef<Array<HTMLButtonElement | null>>([])
  const sectionRefs = useRef<Array<HTMLElement | null>>([])
  const currentIndex = Math.min(activeIndex, Math.max(groups.length - 1, 0))
  const draftOf = (row: CoaMethodRow) => resultDraftOf(row, overrides)

  // 吸顶 SOP 导航跟着滚动位置高亮当前分组；点击编号则滚到该分组。
  useEffect(() => {
    if (groups.length < 2) return
    let frame = 0
    const update = () => {
      frame = 0
      const nav = navRef.current
      const sections = sectionRefs.current.filter(
        (section): section is HTMLElement => section !== null,
      )
      if (!nav || sections.length === 0) return
      const atBottom =
        window.innerHeight + window.scrollY >= document.documentElement.scrollHeight - 2
      let next = 0
      if (atBottom) {
        next = sections.length - 1
      } else {
        const navBottom = nav.getBoundingClientRect().bottom
        sections.forEach((section, index) => {
          if (section.getBoundingClientRect().top <= navBottom + 12) next = index
        })
      }
      setActiveIndex((current) => (current === next ? current : next))
    }
    const onScroll = () => {
      if (frame === 0) frame = window.requestAnimationFrame(update)
    }
    window.addEventListener('scroll', onScroll, { passive: true })
    window.addEventListener('resize', onScroll)
    return () => {
      if (frame !== 0) window.cancelAnimationFrame(frame)
      window.removeEventListener('scroll', onScroll)
      window.removeEventListener('resize', onScroll)
    }
  }, [groups.length])

  // 当前分组换了（手动滚动或点击跳转），把对应的 SOP 编号滚到导航可见区域中间
  useEffect(() => {
    if (!showSopNav) return
    const nav = navRef.current
    const chip = chipRefs.current[currentIndex]
    if (!nav || !chip) return
    const navRect = nav.getBoundingClientRect()
    const chipRect = chip.getBoundingClientRect()
    const edge = 14
    if (chipRect.left >= navRect.left + edge && chipRect.right <= navRect.right - edge) return
    const targetLeft =
      nav.scrollLeft +
      (chipRect.left - navRect.left) -
      (navRect.width - chipRect.width) / 2
    nav.scrollTo({
      left: Math.max(0, targetLeft),
      behavior: 'auto',
    })
  }, [currentIndex, showSopNav])

  const jumpTo = (index: number) => {
    const target = sectionRefs.current[index]
    if (!target) return
    setActiveIndex(index)
    const reduceMotion = window.matchMedia('(prefers-reduced-motion: reduce)').matches
    // 远距离直接跳到位，避免长列表里平滑滚动耗时太久；邻近分组保留平滑滚动
    const distance = Math.abs(target.getBoundingClientRect().top)
    const smooth = !reduceMotion && distance < window.innerHeight * 1.5
    target.scrollIntoView({
      behavior: smooth ? 'smooth' : 'auto',
      block: 'start',
    })
  }

  return (
    <div className={styles.sheet} data-coa-result-scope>
      {showSopNav && (
        <nav className={styles.sopNav} ref={navRef} aria-label="检验方法快速跳转">
          {groups.map((group, index) => {
            const active = index === currentIndex
            return (
              <button
                key={group.key ?? 'none'}
                ref={(node) => {
                  chipRefs.current[index] = node
                }}
                type="button"
                className={`${styles.sopChip} ${active ? styles.sopChipActive : ''}`}
                aria-controls={`${baseId}-sop-${index}`}
                aria-current={active ? 'location' : undefined}
                aria-label={group.key ? `跳到 ${group.key}` : '跳到未标注检验方法'}
                onClick={() => jumpTo(index)}
              >
                {groupLabels[index].nav}
              </button>
            )
          })}
        </nav>
      )}
      <p className={styles.sheetNote}>
        <InfoCircleOutlined aria-hidden="true" />
        <span>
          {templateCount > 0 ? (
            <>
              同一项目只填一次，结果会写入 <b>{templateCount}</b> 份 COA 登记。
            </>
          ) : (
            '结果会写入该批号的 COA 登记，保存前请先核对登记记录。'
          )}
        </span>
      </p>
      {groups.map((group, index) => {
        const filledInGroup = group.rows.filter((row) => draftOf(row).raw.trim() !== '').length
        const headingId = `${baseId}-group-${index}`
        const sectionId = `${baseId}-sop-${index}`
        return (
          <section
            key={group.key ?? 'none'}
            id={sectionId}
            ref={(node) => {
              sectionRefs.current[index] = node
            }}
            className={styles.sopSection}
            aria-labelledby={headingId}
          >
            <div className={styles.groupHead}>
              <span
                className={`${styles.methodChip} ${
                  group.key ? '' : styles.methodChipUntagged
                }`}
                id={headingId}
                title={group.key ?? undefined}
              >
                {groupLabels[index].heading}
              </span>
              <span className={styles.groupProgress}>
                已填 <b>{filledInGroup}</b> / {group.rows.length}
              </span>
            </div>
            {group.rows.map((row) => (
              <ResultRow
                key={row.code}
                row={row}
                draft={draftOf(row)}
                settled={settling.unsettledId !== row.code}
                disabled={saving}
                onChange={(next) => onDraftChange(row.code, next)}
                onUnsettled={() => settling.markUnsettled(row.code)}
                onSettle={settling.settle}
              />
            ))}
          </section>
        )
      })}
    </div>
  )
}

function ResultRow({
  row,
  draft,
  settled,
  disabled,
  onChange,
  onUnsettled,
  onSettle,
}: {
  row: CoaMethodRow
  draft: CoaResultDraft
  /** 这格是否已输完（见 useSettledInput）：输入途中不显示越界标记 */
  settled: boolean
  disabled: boolean
  onChange: (draft: CoaResultDraft) => void
  onUnsettled: () => void
  onSettle: () => void
}) {
  const id = useId()
  const isNum = draft.mode === 'num'
  const specText = row.spec_texts.join(' / ') || null
  const hit = settled && draft.raw.trim() ? mergedRowLimitHit(row, draft) : null
  const possible = hit?.certainty === 'possible'
  const rowClass = `${styles.row} ${hit ? (possible ? styles.rowPossible : styles.rowHit) : ''}`

  return (
    <div className={rowClass} data-coa-row={row.code}>
      <div className={styles.rowHead}>
        <span className={styles.itemName} id={`${id}-label`}>
          {row.name_cn}
        </span>
        {specText && (
          <span className={styles.spec} title={specText}>
            {specText}
          </span>
        )}
      </div>
      <div className={styles.inputLine}>
        <div className={styles.valueField}>
          <input
            className={styles.valueInput}
            aria-labelledby={`${id}-label`}
            aria-describedby={hit ? `${id}-hit` : undefined}
            data-coa-result-input={row.code}
            data-coa-limit-hit={hit ? '' : undefined}
            type="text"
            inputMode={isNum ? 'decimal' : 'text'}
            enterKeyHint="next"
            autoComplete="off"
            autoCapitalize="none"
            autoCorrect="off"
            spellCheck={false}
            placeholder={isNum ? '输入数值' : '如：符合规定'}
            value={draft.raw}
            disabled={disabled}
            onChange={(event) => {
              onUnsettled()
              onChange(editResultDraft(draft, event.target.value))
            }}
            onBlur={onSettle}
            onKeyDown={(event) => {
              if (event.key === 'Enter' && !event.nativeEvent.isComposing) {
                event.preventDefault()
                focusNextResultInput(event.currentTarget)
              }
            }}
          />
          {row.unit && <span className={styles.unit}>{row.unit}</span>}
        </div>
        <ResultModeSwitch
          label={row.name_cn}
          mode={draft.mode}
          disabled={disabled}
          onChange={(mode) => onChange(switchResultMode(draft, mode))}
        />
      </div>
      {hit && (
        <p className={`${styles.hitText} ${possible ? styles.hitTextPossible : ''}`} id={`${id}-hit`}>
          <ExclamationCircleFilled aria-hidden="true" />
          <span>
            <b>{limitHitLabel(hit)}</b>，
            {limitHitDetail({ item: { spec_text: specText, unit: row.unit }, hit })}
          </span>
        </p>
      )}
    </div>
  )
}

/** 数值 / 文字二选一：原生单选组，触屏目标 44px，外观做成紧凑的拨块。 */
function ResultModeSwitch({
  label,
  mode,
  disabled,
  onChange,
}: {
  label: string
  mode: CoaResultMode
  disabled: boolean
  onChange: (mode: CoaResultMode) => void
}) {
  const name = useId()
  return (
    <fieldset className={styles.modeSwitch} aria-label={`${label} 的结果类型`}>
      <label className={styles.modeOption}>
        <input
          className={styles.modeRadio}
          type="radio"
          name={name}
          checked={mode === 'num'}
          disabled={disabled}
          onChange={() => onChange('num')}
        />
        <span>数值</span>
      </label>
      <label className={styles.modeOption}>
        <input
          className={styles.modeRadio}
          type="radio"
          name={name}
          checked={mode === 'text'}
          disabled={disabled}
          onChange={() => onChange('text')}
        />
        <span>文字</span>
      </label>
    </fieldset>
  )
}
