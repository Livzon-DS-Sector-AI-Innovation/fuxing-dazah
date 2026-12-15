'use client'

import { useMemo, useState } from 'react'
import { useRouter } from 'next/navigation'
import {
  Alert,
  Button,
  Card,
  Form,
  Input,
  Modal,
  Popconfirm,
  Radio,
  Select,
  Space,
  Spin,
  Tag,
  Grid,
  Typography,
  message,
} from 'antd'
import { ArrowDownOutlined, ArrowUpOutlined, DeleteOutlined, SwapOutlined } from '@ant-design/icons'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import {
  addLearnLesson,
  createLearnCourse,
  deleteLearnCourse,
  deleteLearnLesson,
  fetchLearnCourse,
  publishLearnCourse,
  reprocessLearnMedia,
  reorderLearnLessons,
  unpublishLearnCourse,
  updateLearnCourse,
  updateLearnLesson,
} from '@/lib/api/safety-learn'
import type { LearnLesson, LearnLevelTag, LearnMedia } from '@/types/safety'
import {
  LEARN_LEVEL_LABELS,
  LearnCourseStatusTag,
  LearnMediaStatusTag,
  MEDIA_TERMINAL_STATUSES,
  learnCoursePublishBlockReason,
} from './shared'
import { MediaPicker } from './MediaPicker'

const { useBreakpoint } = Grid
const { TextArea } = Input

interface Props {
  /** 空表示新建（先填信息，保存后跳到编辑页） */
  courseId?: string
}

interface CourseFormValues {
  title: string
  level_tag: LearnLevelTag
  is_required: boolean
  description?: string | null
}

/** 编辑页：课程信息 + 小节列表（排序/改标题/换媒体/删除）+ 添加小节（选已有媒体或上传） */
export function LearnCourseEditor({ courseId }: Props) {
  const router = useRouter()
  const queryClient = useQueryClient()
  const [form] = Form.useForm<CourseFormValues>()
  const [messageApi, messageContext] = message.useMessage()
  const [modalApi, modalContextHolder] = Modal.useModal()
  const screens = useBreakpoint()
  const isMobile = !screens.md

  const [pickerOpen, setPickerOpen] = useState(false)
  const [pickerTarget, setPickerTarget] = useState<{ lessonId?: string; lessonType: 'video' | 'doc' } | null>(null)
  const [addModalOpen, setAddModalOpen] = useState(false)
  const [addForm] = Form.useForm<{ title: string; lesson_type: 'video' | 'doc'; media_id?: string }>()
  const [pendingOrder, setPendingOrder] = useState<LearnLesson[] | null>(null)
  const [pickedMedia, setPickedMedia] = useState<{ id: string; filename: string } | null>(null)

  const courseQuery = useQuery({
    queryKey: ['safety', 'learn', 'course', courseId],
    queryFn: () => fetchLearnCourse(courseId as string),
    enabled: courseId !== undefined,
    // 有小节的媒体还没到终态就每 2 秒轮询，全部到齐即停
    refetchInterval: (queryInstance) => {
      const lessons = queryInstance.state.data?.lessons ?? []
      const busy = lessons.some(
        (lesson) => lesson.media_status !== null && !MEDIA_TERMINAL_STATUSES.has(lesson.media_status),
      )
      return busy ? 2000 : false
    },
  })

  const course = courseQuery.data

  const createMutation = useMutation({
    mutationFn: (values: CourseFormValues) => createLearnCourse(values),
    onSuccess: (created) => {
      messageApi.success('课程已创建，可以编排小节了')
      queryClient.invalidateQueries({ queryKey: ['safety', 'learn', 'courses'] })
      router.replace(`/safety/learn/courses/${created.id}`)
    },
    onError: (error) => messageApi.error((error as Error).message),
  })
  const updateMutation = useMutation({
    mutationFn: (values: CourseFormValues) =>
      updateLearnCourse(courseId as string, values),
    onSuccess: () => {
      messageApi.success('已保存')
      queryClient.invalidateQueries({ queryKey: ['safety', 'learn', 'course', courseId] })
      queryClient.invalidateQueries({ queryKey: ['safety', 'learn', 'courses'] })
    },
    onError: (error) => messageApi.error((error as Error).message),
  })
  const publishMutation = useMutation({
    mutationFn: () => publishLearnCourse(courseId as string),
    onSuccess: () => {
      messageApi.success('已发布')
      invalidateCourse()
    },
    onError: (error) => messageApi.error((error as Error).message),
  })
  const unpublishMutation = useMutation({
    mutationFn: () => unpublishLearnCourse(courseId as string),
    onSuccess: () => {
      messageApi.success('已下架')
      invalidateCourse()
    },
    onError: (error) => messageApi.error((error as Error).message),
  })
  const deleteMutation = useMutation({
    mutationFn: () => deleteLearnCourse(courseId as string),
    onSuccess: () => {
      messageApi.success('已删除')
      queryClient.invalidateQueries({ queryKey: ['safety', 'learn', 'courses'] })
      router.push('/safety/learn/courses')
    },
    onError: (error) => messageApi.error((error as Error).message),
  })
  const addLessonMutation = useMutation({
    mutationFn: (values: { title: string; lesson_type: 'video' | 'doc'; media_id?: string | null }) =>
      addLearnLesson(courseId as string, values),
    onSuccess: () => {
      messageApi.success('小节已添加')
      invalidateCourse()
    },
    onError: (error) => messageApi.error((error as Error).message),
  })
  const updateLessonMutation = useMutation({
    mutationFn: ({ lessonId, values }: { lessonId: string; values: { title?: string; media_id?: string } }) =>
      updateLearnLesson(lessonId, values),
    onSuccess: invalidateCourse,
    onError: (error) => messageApi.error((error as Error).message),
  })
  const deleteLessonMutation = useMutation({
    mutationFn: (lessonId: string) => deleteLearnLesson(lessonId),
    onSuccess: () => {
      messageApi.success('小节已删除')
      invalidateCourse()
    },
    onError: (error) => messageApi.error((error as Error).message),
  })
  const reorderMutation = useMutation({
    mutationFn: (ids: string[]) => reorderLearnLessons(courseId as string, ids),
    onSuccess: () => {
      setPendingOrder(null)
      invalidateCourse()
    },
    onError: (error) => {
      // 排序失败回滚：界面不能停在没生效的顺序上（L1 验收 P2-3）
      setPendingOrder(null)
      messageApi.error((error as Error).message)
    },
  })

  function invalidateCourse() {
    queryClient.invalidateQueries({ queryKey: ['safety', 'learn', 'course', courseId] })
    queryClient.invalidateQueries({ queryKey: ['safety', 'learn', 'courses'] })
  }

  const lessons = useMemo(() => pendingOrder ?? course?.lessons ?? [], [pendingOrder, course])

  function moveLesson(index: number, delta: -1 | 1) {
    if (!course) return
    const next = [...lessons]
    const target = index + delta
    if (target < 0 || target >= next.length) return
    ;[next[index], next[target]] = [next[target], next[index]]
    setPendingOrder(next)
    reorderMutation.mutate(next.map((lesson) => lesson.id))
  }

  function saveCourse(values: CourseFormValues) {
    if (courseId === undefined) createMutation.mutate(values)
    else updateMutation.mutate(values)
  }

  function openPicker(lessonType: 'video' | 'doc', lessonId?: string) {
    setPickerTarget({ lessonType, lessonId })
    setPickerOpen(true)
  }

  function handlePicked(media: LearnMedia) {
    if (pickerTarget === null) return
    if (pickerTarget.lessonId !== undefined) {
      modalApi.confirm({
        title: '换媒体确认',
        content: '学员将需要重新学习这一节（小节版本会加一）。确认更换？',
        onOk: () => {
          updateLessonMutation.mutate({
            lessonId: pickerTarget.lessonId as string,
            values: { media_id: media.id },
          })
        },
      })
    } else {
      addForm.setFieldsValue({ media_id: media.id })
      setPickedMedia({ id: media.id, filename: media.original_filename })
    }
  }

  const hasBusyMedia = (course?.lessons ?? []).some(
    (lesson) => lesson.media_status !== null && !MEDIA_TERMINAL_STATUSES.has(lesson.media_status),
  )
  const publishReason = course !== undefined ? learnCoursePublishBlockReason(course) : '加载中'
  const publishDisabled = publishReason !== null
  const reprocessMutation = useMutation({
    mutationFn: (mediaId: string) => reprocessLearnMedia(mediaId),
    onSuccess: () => {
      messageApi.success('已安排重新处理')
      invalidateCourse()
    },
    onError: (error) => messageApi.error((error as Error).message),
  })

  if (courseId !== undefined && courseQuery.isLoading) {
    return <Spin style={{ display: 'block', margin: '80px auto' }} />
  }
  if (courseId !== undefined && courseQuery.isError) {
    return (
      <Alert
        type="error"
        showIcon
        title={`课程加载失败：${(courseQuery.error as Error).message}`}
        style={{ marginTop: 24 }}
      />
    )
  }

  const lessonCard = (lesson: LearnLesson, index: number) => (
    <Card
      key={lesson.id}
      size="small"
      style={{ marginBottom: 12, borderRadius: 12 }}
      styles={{ body: { padding: 16 } }}
    >
      <div
        style={{
          display: 'flex',
          justifyContent: 'space-between',
          flexWrap: 'wrap',
          gap: 8,
          alignItems: 'center',
        }}
      >
        <Space wrap>
          <Tag>{index + 1}</Tag>
          {/* 标题行内编辑（spec 编辑页结构）：改标题不加版本号 */}
          <Typography.Text
            strong
            editable={{
              tooltip: '点击编辑标题',
              onChange: (value) => {
                const title = value.trim()
                if (!title || title === lesson.title) return
                updateLessonMutation.mutate({ lessonId: lesson.id, values: { title } })
              },
            }}
          >
            {lesson.title}
          </Typography.Text>
          <Tag color={lesson.lesson_type === 'video' ? 'geekblue' : 'cyan'}>
            {lesson.lesson_type === 'video' ? '视频' : '教材'}
          </Tag>
          <LearnMediaStatusTag status={lesson.media_status} />
          <span style={{ color: '#787671', fontSize: 12 }}>版本 v{lesson.version}</span>
        </Space>
        <Space>
          <Button
            size="middle"
            icon={<ArrowUpOutlined />}
            style={{ height: 40 }}
            disabled={index === 0 || reorderMutation.isPending}
            onClick={() => moveLesson(index, -1)}
          />
          <Button
            size="middle"
            icon={<ArrowDownOutlined />}
            style={{ height: 40 }}
            disabled={index === lessons.length - 1 || reorderMutation.isPending}
            onClick={() => moveLesson(index, 1)}
          />
          <Button size="middle" icon={<SwapOutlined />} style={{ height: 40 }} onClick={() => openPicker(lesson.lesson_type, lesson.id)}>
            换媒体
          </Button>
          {lesson.media_status === 'failed' && lesson.media_id !== null && (
            <Button
              size="middle"
              style={{ height: 40 }}
              loading={reprocessMutation.isPending}
              onClick={() => reprocessMutation.mutate(lesson.media_id as string)}
            >
              重新处理
            </Button>
          )}
          <Popconfirm
            title="删除这一节？已发布课程删除直接生效。"
            onConfirm={() => deleteLessonMutation.mutate(lesson.id)}
          >
            <Button size="middle" danger icon={<DeleteOutlined />} style={{ height: 40 }} />
          </Popconfirm>
        </Space>
      </div>
      <div style={{ color: '#787671', marginTop: 8, fontSize: 13 }}>
        {lesson.media_filename ?? '未挂媒体——点「换媒体」选择或上传'}
      </div>
    </Card>
  )

  return (
    <div style={{ maxWidth: 860, margin: '0 auto' }}>
      {messageContext}
      <div
        style={{
          display: 'flex',
          justifyContent: 'space-between',
          flexWrap: 'wrap',
          gap: 12,
          alignItems: 'center',
          marginBottom: 16,
        }}
      >
        <div>
          <h1 style={{ fontSize: 24, fontWeight: 600, margin: 0 }}>
            {course?.title ?? '新建课程'}
          </h1>
          {course && (
            <span style={{ display: 'inline-flex', gap: 8, marginTop: 4 }}>
              <LearnCourseStatusTag status={course.status} />
            </span>
          )}
        </div>
        <Space>
          {course && course.status === 'published' ? (
            <Popconfirm
              title="下架后学员不能再打开这门课，确定下架？"
              onConfirm={() => unpublishMutation.mutate()}
            >
              <Button danger style={{ height: 40 }}>下架</Button>
            </Popconfirm>
          ) : null}
          {course && course.status !== 'published' ? (
            <>
              <Popconfirm
                title="删除课程会连带删除小节并释放媒体，确定删除？"
                onConfirm={() => deleteMutation.mutate()}
              >
                <Button danger style={{ height: 40 }}>删除</Button>
              </Popconfirm>
              <TooltipIfBlocked blocked={publishReason ?? false}>
                <Button
                  type="primary"
                  style={{ height: 40, minWidth: 96 }}
                  disabled={publishDisabled}
                  loading={publishMutation.isPending}
                  onClick={() => publishMutation.mutate()}
                >
                  发布
                </Button>
              </TooltipIfBlocked>
            </>
          ) : null}
        </Space>
      </div>

      <Card title="课程信息" style={{ marginBottom: 16, borderRadius: 12 }}>
        <Form<CourseFormValues>
          form={form}
          layout={isMobile ? 'vertical' : 'horizontal'}
          labelCol={isMobile ? undefined : { span: 4 }}
          wrapperCol={isMobile ? undefined : { span: 16 }}
          initialValues={{
            title: course?.title,
            level_tag: course?.level_tag ?? 'company',
            is_required: course?.is_required ?? true,
            description: course?.description,
          }}
          onFinish={(values) => saveCourse(values)}
          key={course?.id ?? 'new'}
        >
          <Form.Item
            name="title"
            label="课程名称"
            rules={[{ required: true, message: '请输入课程名称' }]}
          >
            <Input placeholder="如：入厂安全须知" maxLength={128} />
          </Form.Item>
          <Form.Item name="level_tag" label="级次">
            <Select
              options={(Object.keys(LEARN_LEVEL_LABELS) as LearnLevelTag[]).map((level) => ({
                value: level,
                label: LEARN_LEVEL_LABELS[level].label,
              }))}
            />
          </Form.Item>
          <Form.Item name="is_required" label="性质">
            <Radio.Group>
              <Radio value={true}>必修</Radio>
              <Radio value={false}>选修</Radio>
            </Radio.Group>
          </Form.Item>
          <Form.Item name="description" label="简介">
            <TextArea rows={3} placeholder="这门课讲什么（可空）" />
          </Form.Item>
          <Form.Item wrapperCol={isMobile ? undefined : { offset: 4, span: 16 }}>
            <Button
              type="primary"
              htmlType="submit"
              style={{ height: 40, minWidth: 120 }}
              loading={createMutation.isPending || updateMutation.isPending}
            >
              {courseId === undefined ? '创建课程' : '保存'}
            </Button>
            {courseId === undefined && (
              <span style={{ color: '#787671', marginLeft: 12 }}>创建后就可以编排小节、上传媒体</span>
            )}
          </Form.Item>
        </Form>
      </Card>

      <Card
        title="小节"
        extra={
          courseId !== undefined && (
            <Button
              type="primary"
              onClick={() => {
                addForm.resetFields()
                setPickedMedia(null) // 「已选」标签不跨弹窗残留（L1 验收 P2-4）
                setAddModalOpen(true)
              }}
              style={{ height: 44 }}
            >
              添加小节
            </Button>
          )
        }
        style={{ borderRadius: 12 }}
      >
        {courseId === undefined ? (
          <div style={{ color: '#787671' }}>先点「创建课程」，再回来编排小节。</div>
        ) : (
          <>
            {isMobile && (
              <Alert
                type="info"
                showIcon
                title="手机上可以看小节和状态；上传、换媒体这类重操作建议在电脑上做。"
                style={{ marginBottom: 12 }}
              />
            )}
            {lessons.map((lesson, index) => lessonCard(lesson, index))}
            {lessons.length === 0 && (
              <div style={{ color: '#787671' }}>还没有小节。一个视频或一份教材就是一个小节。</div>
            )}
            {hasBusyMedia && (
              <Alert
                type="info"
                showIcon
                title="有媒体还在转码，页面会自动刷新状态；全部就绪后才能发布。"
                style={{ marginTop: 8 }}
              />
            )}
          </>
        )}
      </Card>

      {/* 添加小节 */}
      <Modal
        title="添加小节"
        width={isMobile ? 'calc(100% - 16px)' : 520}
        open={addModalOpen}
        onCancel={() => setAddModalOpen(false)}
        onOk={() =>
          addForm
            .validateFields()
            .then((values) => {
              addLessonMutation.mutate(
                {
                  title: values.title,
                  lesson_type: values.lesson_type,
                  media_id: values.media_id ?? null,
                },
                {
                  onSuccess: () => setAddModalOpen(false),
                },
              )
            })
        }
        okText="添加"
        okButtonProps={{ loading: addLessonMutation.isPending }}
      >
        <Form form={addForm} layout="vertical">
          <Form.Item
            name="title"
            label="小节标题"
            rules={[{ required: true, message: '请输入小节标题' }]}
          >
            <Input placeholder="如：灭火器的使用" maxLength={128} />
          </Form.Item>
          <Form.Item name="lesson_type" label="类型" initialValue="video">
            <Radio.Group>
              <Radio value="video">视频</Radio>
              <Radio value="doc">教材（PDF/图片）</Radio>
            </Radio.Group>
          </Form.Item>
          <Form.Item name="media_id" label="媒体（可先留空，建完再挂）">
            <Space>
              <Button onClick={() => openPicker(addForm.getFieldValue('lesson_type') ?? 'video')}>
                选已有媒体 / 上传
              </Button>
              {pickedMedia && <Tag color="green">已选：{pickedMedia.filename}</Tag>}
            </Space>
          </Form.Item>
        </Form>
      </Modal>

      {/* 选已有媒体 / 上传 */}
      <MediaPicker
        lessonType={pickerTarget?.lessonType ?? 'video'}
        open={pickerOpen}
        onClose={() => setPickerOpen(false)}
        onSelect={handlePicked}
      />
      {modalContextHolder}
    </div>
  )
}

/** 发布按钮被置灰时给原因 */
function TooltipIfBlocked({ blocked, children }: { blocked: boolean | string; children: React.ReactNode }) {
  if (typeof blocked !== 'string') return <>{children}</>
  return (
    <span title={blocked} style={{ display: 'inline-block' }}>
      {children}
    </span>
  )
}
