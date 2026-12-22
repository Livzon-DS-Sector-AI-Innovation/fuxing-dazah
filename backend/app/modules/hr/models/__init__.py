"""HR ORM 模型入口：re-export 全部模型（alembic 经本文件取元数据）。"""

from app.modules.hr.models.certificate import (
    CertificateRequirement,
    EmployeeCertificate,
)
from app.modules.hr.models.employee import (
    Employee,
    EmployeeClassification,
    EmployeeTag,
    TransferRecord,
)
from app.modules.hr.models.employee_info_collection import EmployeeInfoCollection
from app.modules.hr.models.incident import HrIncidentRecord
from app.modules.hr.models.organization import HeadcountPlan, HrDepartment, HrPosition
from app.modules.hr.models.performance import (
    MonthlyPerformanceEvaluation,
    PerformanceCategory,
    PerformanceCategoryScore,
    PerformanceDeptWeight,
    PerformanceEvaluationItem,
)
from app.modules.hr.models.probation import ProbationRemindLog
from app.modules.hr.models.records import (
    DepartureRecord,
    OffboardingRecord,
    OnboardingRecord,
)
from app.modules.hr.models.recruitment import (
    Candidate,
    CandidateAiEvaluation,
    CandidateAnalysisReport,
    CandidateReview,
    CandidateStatusLog,
    Interview,
    InterviewFeedback,
    InterviewStatusLog,
    JobRequirement,
    OnboardingTask,
    ResumeScreeningResult,
)
from app.modules.hr.models.regularization import RegularizationFile
from app.modules.hr.models.settings import (
    EmailLog,
    HrUserDepartmentAccess,
    SystemSetting,
)
from app.modules.hr.models.sop_directory import (
    SopDocument,
    SopObsoleteDocument,
    SopPosition,
    SopPositionSection,
    SopSection,
    SopSectionItem,
)
from app.modules.hr.models.sop_position_catalog import (
    SopPositionCatalog,
    SopPositionCatalogItem,
)
from app.modules.hr.models.training import (
    AnnualTrainingPlan,
    AnnualTrainingPlanItem,
    DeptTrainingPersonnel,
    ExamPaper,
    FactoryTrainingBatch,
    FactoryTrainingDeptRecord,
    HrTrainer,
    PositionTraining,
    QaAssessment,
    QaAssessmentScore,
    QaScoreBlock,
    QuestionBank,
    SopCatalog,
    SopTrainingEntry,
    SopTrainingMaster,
    SopTrainingRecord,
    TrainingExportTemplateVersion,
    TrainingLedger,
    TrainingLedgerPage,
    TrainingRosterProfile,
    TrainingVariety,
)

# 职称评审子包模型注册到同一 metadata（alembic env 只 import 本文件）
from app.modules.hr.title_review import models as title_review_models  # noqa: F401

__all__ = [
    "AnnualTrainingPlan",
    "AnnualTrainingPlanItem",
    "Candidate",
    "CandidateAiEvaluation",
    "CandidateAnalysisReport",
    "CandidateReview",
    "CandidateStatusLog",
    "CertificateRequirement",
    "DepartureRecord",
    "DeptTrainingPersonnel",
    "EmailLog",
    "Employee",
    "EmployeeCertificate",
    "EmployeeClassification",
    "EmployeeInfoCollection",
    "EmployeeTag",
    "ExamPaper",
    "FactoryTrainingBatch",
    "FactoryTrainingDeptRecord",
    "HeadcountPlan",
    "HrDepartment",
    "HrIncidentRecord",
    "HrPosition",
    "HrTrainer",
    "HrUserDepartmentAccess",
    "Interview",
    "InterviewFeedback",
    "InterviewStatusLog",
    "JobRequirement",
    "MonthlyPerformanceEvaluation",
    "OffboardingRecord",
    "OnboardingRecord",
    "OnboardingTask",
    "PerformanceCategory",
    "PerformanceCategoryScore",
    "PerformanceDeptWeight",
    "PerformanceEvaluationItem",
    "PositionTraining",
    "ProbationRemindLog",
    "QaAssessment",
    "QaAssessmentScore",
    "QaScoreBlock",
    "QuestionBank",
    "RegularizationFile",
    "ResumeScreeningResult",
    "SopCatalog",
    "SopDocument",
    "SopObsoleteDocument",
    "SopPosition",
    "SopPositionCatalog",
    "SopPositionCatalogItem",
    "SopPositionSection",
    "SopSection",
    "SopSectionItem",
    "SopTrainingEntry",
    "SopTrainingMaster",
    "SopTrainingRecord",
    "SystemSetting",
    "TrainingExportTemplateVersion",
    "TrainingLedger",
    "TrainingLedgerPage",
    "TrainingRosterProfile",
    "TrainingVariety",
    "TransferRecord",
]
