// 仓储域 API 客户端（2026-11-30 从 lib/api/warehouse-*.ts 平铺收敛为域子目录，
// 仿 qa 域先例）。消费方从 '@/lib/api/warehouse' 统一导入。
export * from './warehouse'
export * from './hardware'
export * from './intelligence'
export * from './precursor'
export * from './quick-register'
export * from './quick-register-actions'
