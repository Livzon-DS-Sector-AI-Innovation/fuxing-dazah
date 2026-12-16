'use client'

import { useEffect, useState } from 'react'
import { App, Button, Card, Form, InputNumber, Select, Spin } from 'antd'
import { SaveOutlined } from '@ant-design/icons'
import { useRouter, useSearchParams } from 'next/navigation'
import { createAnnualTrainingPlan, fetchDepartmentsAction } from '@/actions/hr'
import { sortTrainingDepartments } from '@/lib/hr'

export default function AnnualPlanForm() {
  const { message } = App.useApp()
  const router = useRouter()
  const searchParams = useSearchParams()
  // 从计划列表的「厂级培训」卡片进来时带着列表上选的年份；直接打开本页默认当前年份
  const initialYear = Number(searchParams.get('year')) || new Date().getFullYear()
  const initialDepartment = searchParams.get('department') || undefined
  const [form] = Form.useForm()
  const [departments, setDepartments] = useState<string[]>([])
  const [loading, setLoading] = useState(false)
  const [submitting, setSubmitting] = useState(false)

  useEffect(() => {
    setLoading(true)
    fetchDepartmentsAction({ page_size: 200 })
      .then((res) => {
        // 部门取部门表，下拉顺序与其它培训下拉一致（「厂级」选项在后面单独追加）
        setDepartments(sortTrainingDepartments((res.data || []).map((d: any) => d.name)))
      })
      .catch(() => {
        message.error('加载部门列表失败')
      })
      .finally(() => setLoading(false))
  }, [])

  const handleSubmit = async (values: { year: number; department: string }) => {
    setSubmitting(true)
    try {
      const r = await createAnnualTrainingPlan({
        year: values.year,
        department: values.department,
        status: '草稿' })
      if (!r.ok) {
        // 同年度同部门已经有一份计划时后端会拦下来：把这句提示给用户看，人留在表单上
        message.error(r.error)
        return
      }
      message.success('年度培训计划创建成功')
      const planId = r.data?.id
      if (planId) {
        router.push(`/hr/training/annual-plan?id=${planId}`)
      } else {
        router.push('/hr/training/annual-plan')
      }
    } catch (err: any) {
      message.error(err.message || '创建失败')
    } finally {
      setSubmitting(false)
    }
  }

  if (loading) {
    return (
      <div className="flex items-center justify-center py-20">
        <Spin size="large" description="加载中..." />
      </div>
    )
  }

  return (
    <Card className="max-w-xl">
      <Form
        form={form}
        layout="vertical"
        onFinish={handleSubmit}
        initialValues={{ year: initialYear, department: initialDepartment }}
      >
        <Form.Item
          label="年度"
          name="year"
          rules={[{ required: true, message: '请输入年度' }]}
        >
          <InputNumber style={{ width: '100%' }} min={2000} max={2100} />
        </Form.Item>

        <Form.Item
          label="部门"
          name="department"
          rules={[{ required: true, message: '请选择部门' }]}
        >
          <Select
            showSearch
            placeholder="选择部门"
            options={[...departments.map((d) => ({ label: d, value: d })), { label: '厂级', value: '厂级' }]}
            filterOption={(input, option) =>
              (option?.label ?? '').toLowerCase().includes(input.toLowerCase())
            }
          />
        </Form.Item>

        <Form.Item className="mb-0">
          <Button
            type="primary"
            htmlType="submit"
            icon={<SaveOutlined />}
            loading={submitting}
          >
            创建计划
          </Button>
        </Form.Item>
      </Form>
    </Card>
  )
}
