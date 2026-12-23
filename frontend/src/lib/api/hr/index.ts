// hr 模块浏览器直连后端的统一出口（消费方一律从 '@/lib/api/hr' 导入）。
//
// 过渡期约定：这里收「请求体带文件的上传」和劳动合同续签这类新的写请求——前者原先走 Server Action，
// 受 action 请求体上限约束；其余接口仍在 actions/hr。新增请求一律写在本目录，actions/hr 只减不增。
export * from './employeeCertificates'
export * from './laborContractArchive'
export * from './laborContractReceipt'
export * from './laborContractRenewal'
export * from './ledgerImport'
export * from './departureCertificate'
export * from './training'
export * from './varieties'
export * from './assessments'
export * from './recruitment'
export * from './regularizationFiles'
export * from './deptAccess'
export * from './fullScores'
export * from './questionBank'
