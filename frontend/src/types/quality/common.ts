// Quality 模块类型：通用

/** Server Action 的结构化返回：成功带 data，失败带可直接展示的原因。
 *  生产构建下 action 抛出的错误会被脱敏成通用文案，所以一律返回结果、不 throw。 */
export type ActionResult<T> = { success: true; data: T } | { success: false; error: string }
