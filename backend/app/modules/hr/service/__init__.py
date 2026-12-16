"""HR 业务服务入口：re-export 各领域 service 类。

函数式的服务模块（证件库、台账导入、转正资料、信息收集等）按模块路径取用，
例如 ``from app.modules.hr.service import regularization``——其中多个模块有同名函数
（``register_feishu_callbacks`` 等），不在此处平铺。
"""

from app.modules.hr.service.candidate_analysis import (
    INTERVIEW_SUMMARY_HEADER,
    CandidateAnalysisService,
)
from app.modules.hr.service.candidate_review import CandidateReviewService
from app.modules.hr.service.dashboard import DashboardService
from app.modules.hr.service.department import DepartmentService
from app.modules.hr.service.employee import EmployeeService
from app.modules.hr.service.employee_classifications import (
    EmployeeClassificationService,
)
from app.modules.hr.service.employee_export import EmployeeExportService
from app.modules.hr.service.employee_tags import EmployeeTagService
from app.modules.hr.service.headcount import HeadcountService
from app.modules.hr.service.incidents import IncidentService
from app.modules.hr.service.interview import InterviewService
from app.modules.hr.service.performance import PerformanceEvaluationService
from app.modules.hr.service.positions import PositionService
from app.modules.hr.service.records import (
    DepartureRecordService,
    OffboardingRecordService,
    OnboardingRecordService,
)
from app.modules.hr.service.recruitment import (
    CandidateService,
    InterviewFeedbackService,
    JobRequirementService,
    OnboardingTaskService,
    RecruitmentPositionInfoService,
    RecruitmentStatsService,
)
from app.modules.hr.service.resume_screening import ResumeScreeningService
from app.modules.hr.service.system_settings import SystemSettingService
from app.modules.hr.service.termination_certificate import (
    TerminationCertificateService,
)
from app.modules.hr.service.training import (
    AnnualTrainingPlanItemService,
    AnnualTrainingPlanService,
    TrainingLedgerPageService,
    TrainingLedgerService,
)
from app.modules.hr.service.transfers import TransferService
from app.modules.hr.service.turnover_analysis import TurnoverAnalysisService
from app.modules.hr.service.user_department_access import (
    UserDepartmentAccessService,
)

__all__ = [
    "AnnualTrainingPlanItemService",
    "AnnualTrainingPlanService",
    "CandidateAnalysisService",
    "CandidateReviewService",
    "CandidateService",
    "DashboardService",
    "DepartmentService",
    "DepartureRecordService",
    "EmployeeClassificationService",
    "EmployeeExportService",
    "EmployeeService",
    "EmployeeTagService",
    "HeadcountService",
    "INTERVIEW_SUMMARY_HEADER",
    "IncidentService",
    "InterviewFeedbackService",
    "InterviewService",
    "JobRequirementService",
    "OffboardingRecordService",
    "OnboardingRecordService",
    "OnboardingTaskService",
    "PerformanceEvaluationService",
    "PositionService",
    "RecruitmentPositionInfoService",
    "RecruitmentStatsService",
    "ResumeScreeningService",
    "SystemSettingService",
    "TerminationCertificateService",
    "TrainingLedgerPageService",
    "TrainingLedgerService",
    "TransferService",
    "TurnoverAnalysisService",
    "UserDepartmentAccessService",
]
