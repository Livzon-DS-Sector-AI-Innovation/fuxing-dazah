'use client'

import { DatePicker, Input } from 'antd'
import dayjs from 'dayjs'
import {
  SPEC_FACT_KEYS,
  SPEC_INFO_FIELDS,
  type QaSpecInfo,
  type SpecInfoKey,
} from './QaSpecModel'
import styles from './QaStructuredData.module.css'

const DATE_FORMAT = 'YYYY-MM-DD'

/** 读态：有值的字段排成一行事实，空的直接不出现（这些字段本来就全部可空）。 */
export function QaSpecInfoFacts({ info }: { info: QaSpecInfo }) {
  const facts = SPEC_FACT_KEYS.map((key) => {
    const field = SPEC_INFO_FIELDS.find((item) => item.key === key)
    return { label: field?.label ?? key, value: info[key]?.trim() ?? '' }
  }).filter((fact) => fact.value)
  if (!facts.length) return <p className={`${styles.hint} ${styles.factMissing}`}>文件里没有产品信息</p>
  return (
    <div className={styles.facts}>
      {facts.map((fact) => (
        <span key={fact.label} className={styles.fact}>
          <span className={styles.factLabel}>{fact.label}</span>
          <span className={styles.factValue}>{fact.value}</span>
        </span>
      ))}
    </div>
  )
}

export function QaSpecInfoInputs({
  value,
  onChange,
  disabled,
  omit = [],
}: {
  value: QaSpecInfo
  onChange: (next: QaSpecInfo) => void
  disabled?: boolean
  /** 这几项由外层自己摆（如生效日期并进了台账表单），这里不再重复出现 */
  omit?: readonly SpecInfoKey[]
}) {
  const update = (key: SpecInfoKey, next: string) => onChange({ ...value, [key]: next })
  return (
    <div className={styles.formGrid}>
      {SPEC_INFO_FIELDS.filter((field) => !omit.includes(field.key)).map((field) => (
        <div key={field.key} className={field.wide ? styles.spanAll : undefined}>
          <label className={styles.fieldLabel} htmlFor={`spec-info-${field.key}`}>{field.label}</label>
          {field.kind === 'date' ? (
            // 日期框的 id 落在它的输入框上，label 靠它关联
            <DatePicker
              id={`spec-info-${field.key}`}
              style={{ width: '100%' }}
              value={value[field.key] ? dayjs(value[field.key]) : null}
              format={DATE_FORMAT}
              disabled={disabled}
              onChange={(date) => update(field.key, date ? date.format(DATE_FORMAT) : '')}
            />
          ) : field.multiline ? (
            <Input.TextArea
              id={`spec-info-${field.key}`}
              rows={2}
              value={value[field.key]}
              disabled={disabled}
              placeholder={field.list ? '多个用顿号分隔' : undefined}
              onChange={(event) => update(field.key, event.target.value)}
            />
          ) : (
            <Input
              id={`spec-info-${field.key}`}
              value={value[field.key]}
              disabled={disabled}
              placeholder={field.list ? '多个用顿号分隔' : undefined}
              onChange={(event) => update(field.key, event.target.value)}
            />
          )}
        </div>
      ))}
    </div>
  )
}