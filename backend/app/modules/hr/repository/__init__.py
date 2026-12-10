"""HR 数据访问入口：re-export 各领域 repository。"""

from app.modules.hr.repository.dashboard import DashboardRepository
from app.modules.hr.repository.email_log import EmailLogRepository
from app.modules.hr.repository.employee import EmployeeRepository
from app.modules.hr.repository.employee_classifications import (
    EmployeeClassificationRepository,
)
from app.modules.hr.repository.employee_tags import EmployeeTagRepository
from app.modules.hr.repository.headcount import HeadcountRepository
from app.modules.hr.repository.incidents import IncidentRepository
from app.modules.hr.repository.organization import DepartmentRepository
from app.modules.hr.repository.performance import PerformanceEvaluationRepository
from app.modules.hr.repository.positions import PositionRepository
from app.modules.hr.repository.records import (
    DepartureRecordRepository,
    OffboardingRecordRepository,
    OnboardingRecordRepository,
)
from app.modules.hr.repository.recruitment import (
    CandidateAiEvaluationRepository,
    CandidateAnalysisReportRepository,
    CandidateRepository,
    CandidateReviewRepository,
    CandidateStatusLogRepository,
    InterviewFeedbackRepository,
    InterviewRepository,
    JobRequirementRepository,
    RecruitmentPositionInfoRepository,
)
from app.modules.hr.repository.system_settings import SystemSettingRepository
from app.modules.hr.repository.training import (
    AnnualTrainingPlanItemRepository,
    AnnualTrainingPlanRepository,
    PositionTrainingRepository,
    TrainingLedgerPageRepository,
    TrainingLedgerRepository,
)
from app.modules.hr.repository.transfers import TransferRepository
from app.modules.hr.repository.user_department_access import (
    UserDepartmentAccessRepository,
)

__all__ = [
    "AnnualTrainingPlanItemRepository",
    "AnnualTrainingPlanRepository",
    "CandidateAiEvaluationRepository",
    "CandidateAnalysisReportRepository",
    "CandidateRepository",
    "CandidateReviewRepository",
    "CandidateStatusLogRepository",
    "DashboardRepository",
    "DepartmentRepository",
    "DepartureRecordRepository",
    "EmailLogRepository",
    "EmployeeClassificationRepository",
    "EmployeeRepository",
    "EmployeeTagRepository",
    "HeadcountRepository",
    "IncidentRepository",
    "InterviewFeedbackRepository",
    "InterviewRepository",
    "JobRequirementRepository",
    "OffboardingRecordRepository",
    "OnboardingRecordRepository",
    "PerformanceEvaluationRepository",
    "PositionTrainingRepository",
    "PositionRepository",
    "RecruitmentPositionInfoRepository",
    "SystemSettingRepository",
    "TrainingLedgerPageRepository",
    "TrainingLedgerRepository",
    "TransferRepository",
    "UserDepartmentAccessRepository",
]
