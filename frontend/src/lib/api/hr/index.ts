// hr 模块浏览器直连后端的统一出口（消费方一律从 '@/lib/api/hr' 导入）。
//
// 过渡期约定：这里目前只收「请求体带文件的上传」——它们原先走 Server Action，受 action 请求体
// 上限约束；其余接口仍在 actions/hr。新增请求一律写在本目录，actions/hr 只减不增。
export * from './employeeCertificates'
export * from './laborContractArchive'
export * from './ledgerImport'
export * from './offboarding'
export * from './training'
export * from './assessments'
export * from './recruitment'
export * from './regularizationFiles'
export * from './deptAccess'
export * from './fullScores'
export * from './questionBank'
