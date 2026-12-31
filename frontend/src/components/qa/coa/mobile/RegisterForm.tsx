'use client'

import { useId, useState } from 'react'
import type { FormEvent } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { App, Button, Input, Select } from 'antd'
import { ExclamationCircleFilled } from '@ant-design/icons'
import { createCoaReport, fetchCoaStandardDetail, fetchCoaStandards } from '@/lib/api/qa'
import type { CoaReport, CoaReportInput, CoaStandard } from '@/types/qa'
import {
  buildRegisterInput,
  customFieldsOf,
  matchStandard,
  methodSetOf,
  standardPickOptions,
} from './coaMobileModel'
import type { StandardOption } from './coaMobileModel'
import styles from './coaMobile.module.css'

/**
 * 接单员登记一份 COA（移动端）：知道批号和执行标准就够了——选标准、填批次信息，结果留空等检验员录。
 * 执行标准一个搜索框跨全部启用标准（按编号、SOP 号、名称、客户），该批号已登记的标准置灰。
 */
export function RegisterForm({
  batchNo,
  registeredStandardIds,
  onRegistered,
}: {
  batchNo: string
  registeredStandardIds: ReadonlySet<string>
  /** 登记成功：父组件刷新登记清单并切回检验结果 */
  onRegistered: (report: CoaReport) => void
}) {
  const { message } = App.useApp()
  const queryClient = useQueryClient()
  const id = useId()
  const [standardId, setStandardId] = useState<string>()
  const [serialNo, setSerialNo] = useState('')
  const [values, setValues] = useState<Record<string, string>>({})

  // 父组件按页签挂载本组件，所以只在打开「登记」时才拉；一次拉全部启用标准，会话内缓存
  const standardsQuery = useQuery({
    queryKey: ['qa', 'coa', 'standards', 'active'],
    queryFn: () => fetchCoaStandards(undefined, true),
    staleTime: 5 * 60_000,
  })
  const detailQuery = useQuery({
    queryKey: ['qa', 'coa', 'standard', standardId],
    queryFn: () => fetchCoaStandardDetail(standardId ?? ''),
    enabled: standardId !== undefined,
  })
  const options = standardPickOptions(standardsQuery.data ?? [], registeredStandardIds)
  const selected = options.find((option) => option.value === standardId)?.standard
  const selectedOption = options.find((option) => option.value === standardId)
  const fields = customFieldsOf(detailQuery.data?.batch_fields ?? [])
  const items = detailQuery.data?.items ?? []
  // 选中标准后把它挂的检验方法列出来：详情里带了各项目的方法编号，不必再请求
  const methodSet = detailQuery.data ? methodSetOf(items) : null
  const detailLoading = standardId !== undefined && detailQuery.isPending

  const register = useMutation({
    mutationFn: (args: { payload: CoaReportInput; code: string }) => createCoaReport(args.payload),
    // 等登记清单刷新后再切回「检验结果」：立刻切的话检索结果还是旧的，会先闪一下「还没有登记 COA」
    onSuccess: async (report, args) => {
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: ['qa', 'coa', 'report-search', batchNo] }),
        queryClient.invalidateQueries({ queryKey: ['qa', 'coa', 'method-items', batchNo] }),
      ])
      message.success(`已登记 ${args.code}`)
      onRegistered(report)
    },
    onError: (error) =>
      message.error(error instanceof Error ? error.message : '登记失败，请稍后重试'),
  })

  const handleSubmit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    // 必填字段没填：浏览器把焦点送到第一个出错的字段，:user-invalid 同时让它标红
    if (!event.currentTarget.reportValidity()) return
    if (!selected) {
      message.warning('先选择执行标准')
      return
    }
    if (selectedOption?.disabled) {
      message.warning('这个批号已经登记过这个标准')
      return
    }
    if (detailLoading || detailQuery.isError) return
    register.mutate({
      payload: buildRegisterInput({ standard: selected, batchNo, serialNo, fields, values }),
      code: selected.code,
    })
  }

  // 编号已经在主行显示了：描述里不再重复同一个编号
  const describe = (standard: CoaStandard) =>
    [standard.execution_standard, standard.name, standard.customer].filter(
      (part, index, parts): part is string =>
        Boolean(part) && part !== standard.code && parts.indexOf(part) === index,
    ).join('，')

  const submitDisabled =
    !selected ||
    selectedOption?.disabled === true ||
    detailLoading ||
    detailQuery.isError

  return (
    <form className={styles.form} onSubmit={handleSubmit} aria-label="登记 COA">
      <div className={styles.formCard}>
        <div className={styles.formBatch}>
          <span className={styles.formBatchLabel}>批号</span>
          <span className={styles.formBatchValue}>{batchNo}</span>
        </div>

        <div className={styles.field}>
          <label
            className={`${styles.fieldLabel} ${styles.fieldRequired}`}
            htmlFor={`${id}-standard`}
          >
            执行标准
          </label>
          <div className={styles.fieldControl}>
            <Select<string, StandardOption>
              id={`${id}-standard`}
              className={styles.control}
              showSearch={{
                filterOption: (input, option) =>
                  option !== undefined && matchStandard(option, input),
              }}
              placeholder="搜模板编号、SOP 号或客户"
              options={options}
              value={standardId}
              onChange={(value) => setStandardId(value)}
              loading={standardsQuery.isFetching}
              disabled={register.isPending}
              aria-required="true"
              notFoundContent={
                standardsQuery.isError
                  ? '标准列表没加载出来'
                  : standardsQuery.isPending
                    ? '正在读取标准…'
                    : options.length === 0
                      ? '没有启用中的客户标准'
                      : '没有匹配的标准'
              }
              optionRender={(option) => (
                <div
                  className={`${styles.standardOption} ${
                    option.data.disabled ? styles.standardOptionRegisteredOption : ''
                  }`}
                >
                  <div className={styles.standardOptionMain}>
                    <span className={styles.standardOptionCode}>{option.data.label}</span>
                    {option.data.disabled && (
                      <span className={styles.standardOptionRegistered}>已登记</span>
                    )}
                  </div>
                  <div className={styles.standardOptionSub}>{describe(option.data.standard)}</div>
                </div>
              )}
            />
          </div>
          {standardsQuery.isError && (
            <div className={styles.inlineAlert} role="alert">
              <ExclamationCircleFilled aria-hidden="true" />
              <span>标准列表没加载出来。</span>
              <Button size="small" onClick={() => void standardsQuery.refetch()}>
                重试
              </Button>
            </div>
          )}
          {standardsQuery.isSuccess && options.length === 0 && (
            <p className={styles.fieldHint}>
              没有启用中的客户标准，请先在电脑端启用或新建标准。
            </p>
          )}
          {selected && (
            <div className={styles.selectedStandard}>
              <span className={styles.selectedStandardCode}>{selected.code}</span>
              <span className={styles.selectedStandardText}>{describe(selected)}</span>
            </div>
          )}
          {methodSet && methodSet.methods.length > 0 && (
            <div className={styles.methodSet}>
              <p className={styles.methodSetLabel} id={`${id}-methods`}>
                {methodSet.methods.length} 个检验方法
              </p>
              <ul className={styles.methodList} aria-labelledby={`${id}-methods`}>
                {methodSet.methods.map((label) => (
                  <li key={label} className={`${styles.methodChip} ${styles.methodChipDense}`}>
                    {label}
                  </li>
                ))}
              </ul>
              {methodSet.untagged > 0 && (
                <p className={styles.fieldHint}>
                  另有 {methodSet.untagged} 个项目未标注检验方法
                </p>
              )}
            </div>
          )}
          {methodSet && items.length > 0 && methodSet.methods.length === 0 && (
            <p className={styles.fieldHint}>还没有标注检验方法，可在电脑端的客户标准里补上。</p>
          )}
        </div>

        <div className={styles.field}>
          <label className={styles.fieldLabel} htmlFor={`${id}-serial`}>
            流水号
            <span className={styles.fieldOptional}>选填</span>
          </label>
          <div className={styles.fieldControl}>
            <Input
              id={`${id}-serial`}
              className={styles.control}
              value={serialNo}
              onChange={(event) => setSerialNo(event.target.value)}
              inputMode="numeric"
              enterKeyHint="next"
              autoComplete="off"
              maxLength={32}
              placeholder="出具前生成，可不填"
              disabled={register.isPending}
            />
          </div>
        </div>

        {detailLoading && (
          <p className={styles.formStatus} role="status">
            正在读取模板信息…
          </p>
        )}
        {detailQuery.isError && (
          <div className={styles.inlineAlert} role="alert">
            <ExclamationCircleFilled aria-hidden="true" />
            <span>模板字段没读出来，暂时不能登记。</span>
            <Button size="small" onClick={() => void detailQuery.refetch()}>
              重试
            </Button>
          </div>
        )}

        {fields.length > 0 && (
          <h2 className={styles.formGroupLabel}>批次信息</h2>
        )}
        {fields.map((field) => (
          <div className={styles.field} key={field.key}>
            <label
              className={`${styles.fieldLabel} ${field.required ? styles.fieldRequired : ''}`}
              htmlFor={`${id}-${field.key}`}
            >
              {field.label_cn}
            </label>
            <div className={styles.fieldControl}>
              {field.field_type === 'date' ? (
                <input
                  id={`${id}-${field.key}`}
                  className={styles.nativeDate}
                  type="date"
                  required={field.required}
                  value={values[field.key] ?? ''}
                  onChange={(event) =>
                    setValues((current) => ({ ...current, [field.key]: event.target.value }))
                  }
                  disabled={register.isPending}
                />
              ) : (
                <Input
                  id={`${id}-${field.key}`}
                  className={styles.control}
                  value={values[field.key] ?? ''}
                  onChange={(event) =>
                    setValues((current) => ({ ...current, [field.key]: event.target.value }))
                  }
                  required={field.required}
                  autoComplete="off"
                  enterKeyHint="next"
                  maxLength={100}
                  disabled={register.isPending}
                />
              )}
              {field.required && (
                <p className={styles.fieldError} id={`${id}-${field.key}-error`}>
                  {field.label_cn}必填
                </p>
              )}
            </div>
          </div>
        ))}
      </div>

      <footer className={`${styles.actionBar} ${styles.formFooter}`}>
        <span className={styles.formFooterHint}>
          {selected ? '登记后即可填写检验结果' : '先选择执行标准'}
        </span>
        <Button
          className={styles.footerButton}
          type="primary"
          size="large"
          htmlType="submit"
          loading={register.isPending}
          disabled={submitDisabled}
        >
          登记 COA
        </Button>
      </footer>
    </form>
  )
}
