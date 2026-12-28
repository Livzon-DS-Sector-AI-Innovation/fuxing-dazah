"""HR 模块 HTTP API 入口：聚合各领域子路由，路径与旧版单文件保持一致。

require_hr_basic 挂在主 router 上，对全部 HR 端点生效；include 顺序与旧 api.py 一致
（先各子路由，再按领域拆出的路由文件），同前缀路由的匹配先后不变。"""

from fastapi import Depends

from app.modules.hr.api.annual_training_plans import (
    router as annual_training_plans_router,
)
from app.modules.hr.api.annual_training_summary import (
    router as annual_training_summary_router,
)
from app.modules.hr.api.candidates import router as candidate_router
from app.modules.hr.api.dashboard import router as dashboard_router
from app.modules.hr.api.departments import router as departments_router
from app.modules.hr.api.employee_certificates import (
    router as employee_certificate_router,
)
from app.modules.hr.api.employee_classifications import (
    router as employee_classifications_router,
)
from app.modules.hr.api.employee_info_collection import (
    router as employee_info_collection_router,
)
from app.modules.hr.api.employee_tags import router as employee_tags_router
from app.modules.hr.api.employees import router as employees_router
from app.modules.hr.api.exam_papers import router as exam_papers_router
from app.modules.hr.api.factory_training import router as factory_training_router
from app.modules.hr.api.headcount import router as headcount_router
from app.modules.hr.api.incidents import router as incidents_router
from app.modules.hr.api.interviews import router as interview_router
from app.modules.hr.api.job_requirements import router as job_requirement_router
from app.modules.hr.api.ledger_import import router as ledger_import_router
from app.modules.hr.api.notification_logs import router as notification_logs_router
from app.modules.hr.api.performance import router as performance_router
from app.modules.hr.api.positions import router as positions_router
from app.modules.hr.api.probation import router as probation_router
from app.modules.hr.api.qa_assessments import router as qa_assessments_router
from app.modules.hr.api.question_bank import router as question_bank_router
from app.modules.hr.api.records import router as records_router
from app.modules.hr.api.recruitment_position_info import (
    router as recruitment_position_info_router,
)
from app.modules.hr.api.regularization import router as regularization_router
from app.modules.hr.api.resume_screening import router as resume_screening_router
from app.modules.hr.api.sop_directory import router as sop_directory_router
from app.modules.hr.api.sop_position_catalog import (
    router as sop_position_catalog_router,
)
from app.modules.hr.api.sop_training import router as sop_training_router
from app.modules.hr.api.system_settings import router as system_settings_router
from app.modules.hr.api.training_assessment_exports import (
    router as training_assessment_exports_router,
)
from app.modules.hr.api.training_documents import router as training_documents_router
from app.modules.hr.api.training_downloads import router as training_downloads_router
from app.modules.hr.api.training_ledgers import router as training_ledgers_router
from app.modules.hr.api.training_resources import router as training_resources_router
from app.modules.hr.api.training_templates import router as training_template_router
from app.modules.hr.api.training_varieties import router as training_varieties_router
from app.modules.hr.api.transfers import router as transfers_router
from app.modules.hr.api.turnover_analysis import router as analysis_router
from app.modules.hr.api.user_department_access import router as uda_router
from app.modules.hr.deps import require_hr_basic
from app.modules.hr.employee_sync.routes import router as employee_sync_router
from app.modules.hr.labor_contract.archive_routes import (
    router as labor_contract_archive_router,
)
from app.modules.hr.labor_contract.departure_contract_routes import (
    router as departure_contract_router,
)
from app.modules.hr.labor_contract.receipt_routes import (
    router as labor_contract_receipt_router,
)
from app.modules.hr.labor_contract.renewal_routes import (
    router as labor_contract_renewal_router,
)
from app.modules.hr.labor_contract.routes import router as labor_contract_router
from app.modules.hr.offboarding.certificate_routes import (
    router as departure_certificate_router,
)
from app.modules.hr.offboarding.ledger.routes import router as departure_ledger_router
from app.modules.hr.reminder.routes import router as reminder_router
from app.modules.hr.title_review.routes import router as title_review_router
from app.shared.module_api import create_module_router
from app.shared.module_registry import MODULES_BY_CODE

router = create_module_router(MODULES_BY_CODE["hr"], dependencies=[Depends(require_hr_basic)])

router.include_router(system_settings_router)
router.include_router(uda_router)
router.include_router(candidate_router)
router.include_router(headcount_router)
router.include_router(interview_router)
router.include_router(resume_screening_router)
router.include_router(job_requirement_router)
router.include_router(recruitment_position_info_router)
router.include_router(employee_info_collection_router)
router.include_router(employee_certificate_router)
# 续签的两段路径（/labor-contracts/renewals、/terminations）要排在主 router 前面，
# 否则会被 /labor-contracts/{contract_id} 的 UUID 参数先接走
router.include_router(labor_contract_renewal_router)
router.include_router(labor_contract_router)
router.include_router(labor_contract_archive_router)
router.include_router(labor_contract_receipt_router)
router.include_router(departure_contract_router)
router.include_router(departure_certificate_router)
router.include_router(departure_ledger_router)
router.include_router(probation_router)
router.include_router(regularization_router)
router.include_router(analysis_router)
router.include_router(sop_training_router)
router.include_router(training_template_router)
router.include_router(training_varieties_router)
router.include_router(factory_training_router)
router.include_router(title_review_router)
router.include_router(employee_sync_router)
router.include_router(reminder_router)
# 按领域拆出的路由文件（顺序经路由遮蔽约束校验，与旧版匹配先后一致）
router.include_router(training_downloads_router)
router.include_router(employees_router)
router.include_router(dashboard_router)
router.include_router(departments_router)
router.include_router(positions_router)
router.include_router(records_router)
router.include_router(transfers_router)
router.include_router(employee_tags_router)
router.include_router(employee_classifications_router)
router.include_router(performance_router)
router.include_router(incidents_router)
router.include_router(ledger_import_router)
router.include_router(notification_logs_router)
router.include_router(training_documents_router)
router.include_router(training_ledgers_router)
router.include_router(question_bank_router)
router.include_router(qa_assessments_router)
router.include_router(training_assessment_exports_router)
router.include_router(annual_training_plans_router)
router.include_router(annual_training_summary_router)
router.include_router(training_resources_router)
router.include_router(sop_directory_router)
router.include_router(sop_position_catalog_router)
router.include_router(exam_papers_router)
