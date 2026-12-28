"""员工档案服务：增删改查、列表筛选、培训名单联动，以及培训基础数据的 Excel 导入（内训师 / SOP 目录 / 年度培训计划）。"""

import asyncio
import re
from collections.abc import Collection, Mapping, Sequence, Set
from datetime import date
from typing import Any
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession, AsyncSessionTransaction

from app.core.exceptions import AppException, DuplicateException, NotFoundException
from app.modules.hr.deps import HrAccessContext
from app.modules.hr.models.employee import Employee
from app.modules.hr.models.training import PositionTraining, TrainingLedger
from app.modules.hr.repository.employee import EmployeeRepository
from app.modules.hr.repository.training import PositionTrainingRepository
from app.modules.hr.schemas.employee import EmployeeCreate, EmployeeUpdate


class EmployeeService:
    def __init__(self, session: AsyncSession) -> None:
        self.repo = EmployeeRepository(session)

    async def get_employee(self, employee_id: UUID) -> Employee:
        employee = await self.repo.get_by_id(employee_id)
        if not employee:
            raise NotFoundException("员工", str(employee_id))
        return employee

    async def get_employee_by_number(self, employee_number: str) -> Employee:
        employee = await self.repo.get_by_employee_number(employee_number)
        if not employee:
            raise NotFoundException("员工", employee_number)
        return employee

    async def _ensure_employees_writable(self) -> None:
        """员工档案同步启用期间档案为只读镜像（后端守卫：防止绕过前端隐藏直接调 API）。

        经 API 手工新建的员工没有 feishu_record_id，永远不会被同步管理，
        其编辑结果也会被下一轮对账覆盖，因此创建/更新/删除一律拒绝。
        """
        from app.modules.hr.employee_sync.config import load_config

        cfg = await load_config(self.repo.session)
        if cfg.is_ready:
            raise AppException(
                status_code=409,
                detail="员工档案同步已启用：档案由飞书多维表格单向维护，"
                       "请在源数据表中新增/修改/删除后等待同步",
            )

    async def create_employee(self, data: EmployeeCreate) -> Employee:
        await self._ensure_employees_writable()
        existing = await self.repo.get_by_employee_number(
            data.employee_number, include_deleted=True
        )
        if existing:
            raise DuplicateException("工号", data.employee_number)

        employee = Employee(**data.model_dump())
        if not employee.department:
            employee.department = "未分类"
        employee.status = "在职"

        result = await self.repo.create(employee)

        # 同时创建入职台账记录
        await self._create_onboarding_record(result)

        # 自动根据岗位创建培训台账
        await self._sync_employee_training(result)

        # 同步进入培训人员名单（复制白名单初值；手动新建的员工也进名单）
        await self._ensure_roster_for_new_employee(result)

        return result

    async def _ensure_roster_for_new_employee(self, employee: Employee) -> None:
        """新员工进入培训名单（软删同工号行复活并刷新初值，避免唯一约束冲突）。"""
        from sqlalchemy import select as _select

        from app.modules.hr.employee_sync.config import (
            DEFAULT_WORK_STATUS,
            ROSTER_INITIAL_FIELDS,
        )
        from app.modules.hr.models import TrainingRosterProfile
        existing_profile = (await self.repo.session.execute(
            _select(TrainingRosterProfile).where(
                TrainingRosterProfile.employee_number == employee.employee_number,
            )
        )).scalar_one_or_none()
        profile = existing_profile or TrainingRosterProfile(
            employee_number=employee.employee_number,
        )
        # 白名单 + level（level 不外显，但 report_level 分级依赖它）
        for attr in ROSTER_INITIAL_FIELDS:
            setattr(profile, attr, getattr(employee, attr, None))
        # 员工状态不复制（档案没有这一列）：新进 / 复活一律回到默认「在岗」
        profile.work_status = DEFAULT_WORK_STATUS
        # review 16：复活行不清掉旧部门的手动顺序号，新部门排序会错位——与
        # employee_sync 的「改体现部门即清空」同一口径（新行本来就是 NULL，无副作用）
        profile.sort_order = None
        if not profile.department:
            profile.department = "未分类"
        if not profile.position:
            profile.position = ""
        if not profile.name:
            profile.name = ""
        profile.is_deleted = False  # 历史软删行复活并刷新初值（工号重现=重新进入名单）
        if existing_profile is None:
            self.repo.session.add(profile)
        await self.repo.session.flush()

    async def _sync_employee_training(self, employee: Employee) -> None:
        """为新员工自动创建培训台账页面和岗位关联的培训记录。"""
        from app.modules.hr.models import TrainingLedgerPage
        # 创建台账页面
        q = select(TrainingLedgerPage).where(
            TrainingLedgerPage.employee_number == employee.employee_number,
            TrainingLedgerPage.is_deleted == False,  # noqa: E712
        )
        r = await self.repo.session.execute(q)
        if not r.scalar_one_or_none():
            self.repo.session.add(TrainingLedgerPage(
                employee_number=employee.employee_number,
                employee_name=employee.name,
            ))

        # 根据岗位导入培训内容（兼容带部门前缀和不带前缀的岗位名）
        if employee.position and employee.department:
            pt_q = select(PositionTraining).where(
                PositionTraining.is_deleted == False,  # noqa: E712
                PositionTraining.department == employee.department,
                or_(
                    PositionTraining.position_name == employee.position,
                    PositionTraining.position_name.endswith(employee.position),
                ),
            )
            pts = (await self.repo.session.execute(pt_q)).scalars().all()
            existing_subjects = set((await self.repo.session.execute(
                select(TrainingLedger.training_subject).where(
                    TrainingLedger.employee_number == employee.employee_number,
                    TrainingLedger.is_deleted == False,  # noqa: E712
                )
            )).scalars().all())
            for pt in pts:
                if pt.training_category in existing_subjects:
                    continue
                existing_subjects.add(pt.training_category)
                self.repo.session.add(TrainingLedger(
                    employee_number=employee.employee_number,
                    training_subject=pt.training_category,
                    training_method=pt.training_method,
                    trainer=pt.trainer,
                    training_date=employee.hire_date or date.today(),
                ))

    async def _create_onboarding_record(self, employee: Employee) -> None:
        """为新员工创建入职台账记录。"""
        from app.modules.hr.models import OnboardingRecord
        record = OnboardingRecord(
            employee_number=employee.employee_number,
            name=employee.name,
            domain_account=employee.domain_account,
            department=employee.department,
            position=employee.position,
            job_category=employee.job_category,
            status_category=employee.status_category,
            is_employed="是",
            hire_date=employee.hire_date,
            education=employee.education,
            school=employee.school,
            major=employee.major,
            phone=employee.phone,
        )
        self.repo.session.add(record)
        await self.repo.session.flush()

    # ── Excel 列名 → 模型字段名 映射 ──
    _UPLOAD_COLUMN_MAP: dict[str, str] = {
        "工号": "employee_number",
        "姓名": "name",
        "域账号": "domain_account",
        "体现部门": "department",
        # 新数据源只有一个「部门」概念：直接落体现部门（权限判定/培训名单
        # NOT NULL/看板分组都吃 department）
        "部门": "department",
        "职位": "position",
        # 新数据源「岗位」是岗位族（会计/采购/IT…），作为职位；职类由「职能分类」承载
        "岗位": "position",
        "体现岗位": "position",
        "职务": "duty",
        "岗位类别": "job_category",
        "级别": "level",
        "职级": "level",
        "证书": "certificates",
        "性别": "gender",
        "籍贯": "native_place",
        "婚姻状况": "marital_status",
        "户籍类型": "household_type",
        "用工性质": "status_category",
        "员工性质": "status_category",
        "人员状态": "status",
        "出生年份": "birth_year",
        "出生月份": "birth_month",
        "出生日": "birth_day",
        "出生年月": "_birth_date",
        "参加工作时间": "work_start_date",
        "入职日期": "hire_date",
        "毕业时间": "graduation_date",
        "公司工龄": "company_tenure",
        "学历": "education",
        "分类": "classification",
        "毕业学校": "school",
        "毕业院校": "school",
        "专业": "major",
        "身份证号": "id_card",
        "身份证号码": "id_card",
        "身份证有效期": "id_card_expiry",
        "现居住地址": "current_address",
        "合同开始日期": "contract_start_date",
        "合同结束日期": "contract_end_date",
        "手机": "phone",
        "紧急联系人": "emergency_contact_name",
        "紧急联系人电话": "emergency_contact_phone",
        "紧急联系人关系": "emergency_contact_relation",
        "调动历史": "transfer_history",
        "报表用职级": "report_grade",
        "离职时间": "departure_date",
        # ── 新数据源（飞书「员工信息表」）列名别名；追加在末尾保证导出列头稳定 ──
        "户口类型": "household_type",
        "出生日期": "_birth_date",
        "司龄": "company_tenure",
        "学习形式": "classification",
        "联系电话": "phone",
        "居住地址": "current_address",
        "紧急联系人-姓名": "emergency_contact_name",
        "紧急联系人-联系电话": "emergency_contact_phone",
        "紧急联系人-关系": "emergency_contact_relation",
        "离职日期": "departure_date",
        "任命与岗位调动": "transfer_history",
        "岗位职级": "report_grade",
        "职能分类": "job_category",
        "员工账号": "feishu_open_id",
        "民族": "ethnicity",
        "离职原因": "departure_reason",
        "学位类型": "degree_type",
        "毕业证书": "graduation_certificate",
        "人力资源分析": "hr_analysis",
        "是否重点岗位": "is_key_position",
        "直属上级": "direct_manager_name",
    }

    # Excel 上传时，以下字段全部以 Excel 为准（Excel 中未出现的字段置空）
    _EXCEL_RESETTABLE_FIELDS: set[str] = {
        "name", "domain_account", "department", "position",
        "job_category", "level",
        "gender", "native_place", "marital_status",
        "household_type", "status_category",
        "birth_year", "birth_month", "birth_day",
        "work_start_date",
        "hire_date", "graduation_date",
        "company_tenure",
        "education", "classification", "school", "major",
        "id_card", "id_card_expiry", "current_address",
        "contract_start_date", "contract_end_date",
        "phone",
        "emergency_contact_name", "emergency_contact_phone",
        "emergency_contact_relation",
        "transfer_history",
        "certificates",
        "duty", "report_grade", "departure_date",
        # 新数据源字段
        "ethnicity", "departure_reason", "degree_type",
        "graduation_certificate", "hr_analysis",
        "is_key_position", "direct_manager_name",
    }

    _DATE_FIELDS: set[str] = {
        "work_start_date",
        "hire_date", "graduation_date", "id_card_expiry",
        "contract_start_date", "contract_end_date",
        "departure_date",
    }

    _INT_FIELDS: set[str] = {
        "birth_year", "birth_month", "birth_day",
    }

    # 常见日期格式（按优先级从高到低排序）
    _DATE_FORMATS: list[str] = [
        "%Y-%m-%d",       # 2024-01-15
        "%Y/%m/%d",       # 2024/01/15
        "%Y.%m.%d",       # 2024.01.15
        "%Y年%m月%d日",    # 2024年01月15日
        "%Y%m%d",         # 20240115
        "%Y-%m-%d %H:%M:%S",       # 2024-01-15 00:00:00
        "%Y/%m/%d %H:%M:%S",       # 2024/01/15 00:00:00
        "%d/%m/%Y",       # 15/01/2024
        "%m/%d/%Y",       # 01/15/2024
    ]

    @staticmethod
    def _parse_date_value(val: object) -> date | None:
        """将各种格式的日期值统一转换为 date 对象。返回 None 表示无法解析。"""
        from datetime import date as date_cls
        from datetime import datetime as datetime_cls

        if isinstance(val, datetime_cls):
            return val.date()
        if isinstance(val, date_cls):
            return val
        if isinstance(val, (int, float)):
            # Excel 日期序列号（以 1899-12-30 为第 0 天）
            try:
                from datetime import timedelta
                excel_epoch = date_cls(1899, 12, 30)
                return excel_epoch + timedelta(days=int(val))
            except (ValueError, OverflowError):
                return None
        if isinstance(val, str):
            val = val.strip()
            if not val:
                return None
            for fmt in EmployeeService._DATE_FORMATS:
                try:
                    return datetime_cls.strptime(val, fmt).date()
                except ValueError:
                    continue
        return None

    async def upload_trainers(
        self, file_bytes: bytes, allowed_departments: Set[str] | None = None,
    ) -> dict[str, Any]:
        """上传内训师 Excel，按姓名+部门 upsert。allowed_departments 非空时仅导入该范围内的部门。"""
        from app.modules.hr.models import HrTrainer
        from app.modules.hr.xlsx_utils import read_first_sheet_rows

        rows = await asyncio.to_thread(read_first_sheet_rows, file_bytes)
        if not rows:
            raise ValueError("文件为空")
        header = [str(c).strip() if c else "" for c in rows[0]]
        col_map = {}
        col_name_map = {"姓名": "name", "部门": "department", "可培训部门": "trainable_departments",
                        "资格范围": "qualification_scope", "认证日期": "certification_date",
                        "确认日期": "confirmation_date", "确认提醒": "confirmation_reminder",
                        "是否一级培训师": "is_level1", "培训管理员": "admin", "备注": "remarks"}
        for idx, h in enumerate(header):
            if h in col_name_map:
                col_map[idx] = col_name_map[h]

        created, updated, skipped, errors = 0, 0, 0, []
        for row_idx, row in enumerate(rows[1:], start=2):
            if all(c is None for c in row):
                continue
            outcome = ""
            try:
                # SQLAlchemy 原生 SAVEPOINT：flush 失败只回滚本行，不毒化整个导入
                async with self.repo.session.begin_nested():
                    data = {}
                    for ci, fn in col_map.items():
                        v = row[ci] if ci < len(row) else None
                        if v is None or (isinstance(v, str) and v.strip() == ""):
                            continue
                        if isinstance(v, str):
                            v = v.strip()
                        if fn in ("certification_date", "confirmation_date", "confirmation_reminder"):
                            parsed = self._parse_date_value(v)
                            if parsed is None:
                                # 非空但无法解析：跳过该列，不能清空已有日期
                                continue
                            v = parsed
                        if fn == "is_level1":
                            # 取值归一化：与页面新增口径一致（是/否），SOP 兜底与列表筛选依赖此口径
                            v = "一级培训师" if v in ("是", "1", "true", "True") else (
                                "-" if v in ("否", "0", "false", "False") else v
                            )
                        data[fn] = v
                    if "name" not in data or "department" not in data:
                        outcome = "error_missing"
                    elif allowed_departments is not None and data.get("department") not in allowed_departments:
                        outcome = "skipped"
                    else:
                        q = select(HrTrainer).where(
                            HrTrainer.name == data["name"],
                            HrTrainer.department == data["department"],
                            HrTrainer.is_deleted == False)  # noqa: E712
                        r = await self.repo.session.execute(q)
                        existing = r.scalar_one_or_none()
                        if existing:
                            for k, v in data.items():
                                setattr(existing, k, v)
                            outcome = "updated"
                        else:
                            self.repo.session.add(HrTrainer(**data))
                            outcome = "created"
                        await self.repo.session.flush()
            except Exception as e:
                errors.append(f"第{row_idx}行: {e}")
                continue
            if outcome == "updated":
                updated += 1
            elif outcome == "created":
                created += 1
            elif outcome == "skipped":
                skipped += 1
            elif outcome == "error_missing":
                errors.append(f"第{row_idx}行: 缺少姓名或部门")
        return {"created": created, "updated": updated, "skipped": skipped, "errors": errors}

    async def upload_sop_catalog(
        self, file_bytes: bytes, allowed_departments: Set[str] | None = None,
        filename: str = "",
    ) -> dict[str, Any]:
        """上传 SOP 目录：Excel(.xlsx) 或 GMP 文件目录 Word(.docx)，按 SOP 编号 + 部门 upsert。

        入平台数据统一 .docx/.xlsx，旧版 .doc/.xls 在入口就被拒（另有明确提示）；
        .docx 分流按文件扩展名判断，部门推导还要用文件名。
        """
        if filename.lower().endswith(".docx"):
            from app.modules.hr.service.sop_catalog_doc_parser import (
                parse_catalog_document,
            )

            entries = await asyncio.to_thread(parse_catalog_document, file_bytes, filename)
            items = [{**e, "row_label": f"第{i}条"} for i, e in enumerate(entries, 1)]
            return await self._import_catalog_rows(items, allowed_departments)

        from app.modules.hr.xlsx_utils import read_first_sheet_rows

        rows = await asyncio.to_thread(read_first_sheet_rows, file_bytes)
        if not rows:
            raise ValueError("文件为空")
        header = [str(c).strip() if c else "" for c in rows[0]]
        col_map = {}
        col_name_map = {"SOP编号": "sop_number", "文件名称": "file_name", "培训类别": "category",
                        "部门": "department", "所属部门": "department", "岗位": "position_name",
                        "体现部门": "department", "SOP名称": "file_name", "文件名": "file_name",
                        "类别": "category", "分类": "category", "培训分类": "category",
                        "职位": "position_name", "岗位名称": "position_name", "培训内容": "file_name"}
        for idx, h in enumerate(header):
            if h in col_name_map:
                col_map[idx] = col_name_map[h]
        items = []
        for row_idx, row in enumerate(rows[1:], start=2):
            if all(c is None for c in row):
                continue
            data = {}
            for ci, fn in col_map.items():
                v = row[ci] if ci < len(row) else None
                if v is None or (isinstance(v, str) and v.strip() == ""):
                    continue
                if isinstance(v, str):
                    v = v.strip()
                data[fn] = v
            items.append({**data, "row_label": f"第{row_idx}行"})
        return await self._import_catalog_rows(items, allowed_departments)

    async def _import_catalog_rows(
        self, items: list[dict[str, Any]], allowed_departments: Set[str] | None,
    ) -> dict[str, Any]:
        """逐条 upsert SOP 目录（Excel 行与 Word 目录解析条目共用）。"""
        from app.modules.hr.models import PositionTraining, SopCatalog

        created, updated, errors = 0, 0, []
        for item in items:
            label = item["row_label"]
            data = {k: v for k, v in item.items() if k != "row_label"}
            row_created = row_updated = 0
            try:
                # SQLAlchemy 原生 SAVEPOINT：flush 失败只回滚本行，不毒化整个导入
                async with self.repo.session.begin_nested():
                    if not data.get("file_name"):
                        errors.append(f"{label}: 缺少文件名称")
                        continue
                    # 行级数据范围：受限用户只导入授权部门
                    if (
                        allowed_departments is not None
                        and data.get("department")
                        and data["department"] not in allowed_departments
                    ):
                        continue

                    # 培训内容可能包含逗号分隔的多个条目，拆分为独立记录
                    raw_names = str(data["file_name"])
                    split_names = [n.strip() for n in raw_names.replace("，", ",").split(",") if n.strip()]
                    # 没有培训类别时，用拆分后的值作为类别
                    has_category = bool(data.get("category"))

                    for name in split_names:
                        row_data = {**data, "file_name": name}
                        if not has_category:
                            row_data["category"] = name
                        # 去重必须带部门：否则相同 SOP 编号会跨部门覆盖别人的目录行
                        if row_data.get("sop_number"):
                            q = select(SopCatalog).where(
                                SopCatalog.sop_number == row_data["sop_number"],
                                SopCatalog.file_name == name,
                                SopCatalog.department == row_data.get("department"),
                                SopCatalog.is_deleted == False)  # noqa: E712
                        else:
                            q = select(SopCatalog).where(
                                SopCatalog.file_name == name,
                                SopCatalog.department == row_data.get("department"),
                                SopCatalog.position_name == row_data.get("position_name"),
                                SopCatalog.is_deleted == False)  # noqa: E712
                        r = await self.repo.session.execute(q)
                        existing = r.scalar_one_or_none()
                        if existing:
                            for k, v in row_data.items():
                                if v is not None:
                                    setattr(existing, k, v)
                            row_updated += 1
                        else:
                            self.repo.session.add(SopCatalog(**row_data))
                            row_created += 1

                        # 同步写入岗位培训关联表（用于入职培训自动匹配），同样去重
                        if row_data.get("position_name") and row_data.get("department"):
                            pt_category = row_data.get("category") or name
                            pt_q = select(PositionTraining).where(
                                PositionTraining.position_name == row_data["position_name"],
                                PositionTraining.department == row_data["department"],
                                PositionTraining.training_category == pt_category,
                                PositionTraining.is_deleted == False)  # noqa: E712
                            pt_r = await self.repo.session.execute(pt_q)
                            pt_existing = pt_r.scalar_one_or_none()
                            if pt_existing:
                                pt_existing.file_name = name
                                pt_existing.sop_number = row_data.get("sop_number")
                                pt_existing.updated_at = func.now()
                            else:
                                self.repo.session.add(PositionTraining(
                                    position_name=row_data["position_name"],
                                    department=row_data["department"],
                                    training_category=pt_category,
                                    sop_number=row_data.get("sop_number"),
                                    file_name=name,
                                ))
                    await self.repo.session.flush()
            except Exception as e:
                errors.append(f"{label}: {e}")
                continue
            created += row_created
            updated += row_updated
        return {"created": created, "updated": updated, "errors": errors}

    async def list_training_positions(self, department: str) -> list[dict[str, Any]]:
        """部门下配置过培训内容的岗位及培训大类（入职培训页选择培训岗位用）。"""
        return await PositionTrainingRepository(self.repo.session).list_by_department(department)

    async def _sync_departments_from_employees(self) -> int:
        """从员工表同步部门：激活已删除的 + 新增不存在的。"""
        from sqlalchemy import text as sql_text
        conn = await self.repo.session.connection()

        # 1. 激活已存在但被软删除的部门
        r1 = await conn.execute(sql_text("""
            UPDATE hr.departments SET is_deleted = false, updated_at = now()
            WHERE code IN (SELECT DISTINCT department FROM hr.employees WHERE is_deleted = false AND department != '')
              AND is_deleted = true
        """))

        # 2. 新增员工表中有但部门表中不存在的部门
        r2 = await conn.execute(sql_text("""
            INSERT INTO hr.departments (id, name, code, created_at)
            SELECT gen_random_uuid(), e.department, e.department, now()
            FROM (SELECT DISTINCT department FROM hr.employees WHERE is_deleted = false AND department != '') e
            WHERE NOT EXISTS (SELECT 1 FROM hr.departments d WHERE d.code = e.department)
        """))
        return (r1.rowcount or 0) + (r2.rowcount or 0)

    async def approve_employee(self, employee_number: str) -> Employee:
        employee = await self.repo.get_by_employee_number(employee_number)
        if not employee:
            raise NotFoundException("员工", employee_number)
        if employee.status != "待审批":
            raise DuplicateException("审批", "该员工已审批完成")

        employee.status = "在职"
        result = await self.repo.update(employee)
        return result

    async def update_employee(self, employee_id: UUID, data: EmployeeUpdate) -> Employee:
        await self._ensure_employees_writable()
        employee = await self.get_employee(employee_id)
        update_data = data.model_dump(exclude_unset=True)

        # 工号/姓名/性别/身份证号为身份标识字段，仅创建时允许填写；
        # 更新接口直接忽略（前端已禁用输入，此处防止绕过界面直接调 API 修改）
        for protected in ("employee_number", "name", "gender", "id_card"):
            update_data.pop(protected, None)

        for field, value in update_data.items():
            setattr(employee, field, value)

        result = await self.repo.update(employee)

        # 动态事实字段即时同步到培训名单（病产假统计/SOP选人/通知名单都走名单口径，
        # 同步未启用时定时对账不会兜底，必须在变更处即时同步）：
        # 人员状态随总表同步；实际部门恒跟随档案部门（2026-12-10 用户口径）
        roster_dynamic: dict[str, str] = {}
        if "status" in update_data:
            roster_dynamic["status"] = employee.status
        if "department" in update_data:
            from app.modules.hr.employee_sync.config import roster_mirrored_value

            roster_dynamic["actual_department"] = roster_mirrored_value(
                "actual_department", employee.department,
            )
        if roster_dynamic:
            from sqlalchemy import update as _update

            from app.modules.hr.models import TrainingRosterProfile
            await self.repo.session.execute(
                _update(TrainingRosterProfile)
                .where(
                    TrainingRosterProfile.employee_number == employee.employee_number,
                    TrainingRosterProfile.is_deleted.is_(False),
                )
                .values(**roster_dynamic)
            )
        # 已设为「跟随档案」的名单字段同样即时跟随：同步未启用时没有定时对账兜底
        # （同步启用期间档案只读，走不到这里）
        from app.modules.hr.employee_sync.config import ROSTER_FOLLOWABLE_FIELDS

        if any(field in ROSTER_FOLLOWABLE_FIELDS for field in update_data):
            from app.modules.hr.employee_sync.service import (
                sync_roster_follow_fields_best_effort,
            )

            await sync_roster_follow_fields_best_effort(
                self.repo.session,
                employee_numbers={employee.employee_number},
            )
        return result

    async def delete_employee(self, employee_id: UUID) -> None:
        await self._ensure_employees_writable()
        employee = await self.repo.get_by_id(employee_id)
        if not employee:
            raise NotFoundException("员工", str(employee_id))
        employee.is_deleted = True
        await self.repo.update(employee)
        # 培训名单同步移出（人员增减语义；不等定时对账兜底）
        from sqlalchemy import update as _update

        from app.modules.hr.models import TrainingRosterProfile
        await self.repo.session.execute(
            _update(TrainingRosterProfile)
            .where(
                TrainingRosterProfile.employee_number == employee.employee_number,
                TrainingRosterProfile.is_deleted.is_(False),
            )
            .values(is_deleted=True)
        )

    async def list_employees(
        self,
        *,
        department: str | None = None,
        status: str | None = None,
        keyword: str | None = None,
        page: int = 1,
        page_size: int = 20,
        sort_by: str = "department",
        sort_order: str = "asc",
        include_uncategorized: bool = False,
        uncategorized_only: bool = False,
        departments: set[str] | None = None,
        visible_employee_numbers: frozenset[str] | None = None,
        restricted_departments: frozenset[str] = frozenset(),
        named_employee_numbers: frozenset[str] = frozenset(),
        # 字段级筛选项（枚举下拉/日期范围/年龄区间等），键名与 repository 对齐
        filters: dict[str, Any] | None = None,
    ) -> tuple[list[Employee], int]:
        return await self.repo.list_employees(
            department=department,
            include_uncategorized=include_uncategorized,
            uncategorized_only=uncategorized_only,
            departments=departments,
            visible_employee_numbers=visible_employee_numbers,
            restricted_departments=restricted_departments,
            named_employee_numbers=named_employee_numbers,
            status=status,
            keyword=keyword,
            page=page,
            page_size=page_size,
            sort_by=sort_by,
            sort_order=sort_order,
            **(filters or {}),
        )

    async def list_employees_in_scope(
        self,
        hr_scope: HrAccessContext,
        *,
        department: str | None = None,
        status: str | None = None,
        keyword: str | None = None,
        page: int = 1,
        page_size: int = 20,
        include_uncategorized: bool = False,
        uncategorized_only: bool = False,
        filters: dict[str, Any] | None = None,
    ) -> tuple[list[Employee], int]:
        """员工列表查询（带数据范围收敛）：员工列表与档案导出共用的范围规则。

        - 非全部权限时强制收敛，忽略前端传入的 department 参数；
        - 单授权部门收敛为 department 前缀筛选，多授权部门走 SQL IN 过滤；
        - 无部门授权（self_only）时按工号前缀搜索，再精确收敛到本人；
        - 授权带品种限定时再按可见工号集收窄（与名单同一规则，见 variety_scope）；
        - 授权带「指定人员」时这些人不受部门范围限制。
        """
        # 数据范围限制：非全部权限时强制收敛，忽略前端传入的 department 参数
        scoped_departments: set[str] | None = None
        if not hr_scope.is_unrestricted:
            if hr_scope.scoped_departments:
                if len(hr_scope.scoped_departments) == 1:
                    department = next(iter(hr_scope.scoped_departments))
                else:
                    # 多部门：SQL 层过滤（先过滤后分页，页内容不再稀疏/为空）
                    scoped_departments = set(hr_scope.scoped_departments)
            else:
                keyword = hr_scope.employee_number
        employees, total = await self.list_employees(
            department=department,
            status=status,
            keyword=keyword,
            page=page,
            page_size=page_size,
            include_uncategorized=include_uncategorized,
            uncategorized_only=uncategorized_only,
            departments=scoped_departments,
            visible_employee_numbers=hr_scope.visible_employee_numbers,
            restricted_departments=frozenset(hr_scope.scoped_varieties),
            named_employee_numbers=hr_scope.named_employee_numbers,
            filters=filters or None,
        )
        if not hr_scope.is_unrestricted and not hr_scope.scoped_departments:
            # self_only：keyword 为前缀匹配，再按工号精确收敛到本人
            employees = [e for e in employees if e.employee_number == hr_scope.employee_number]
            total = len(employees)
        return employees, total

    async def list_employee_varieties(self, department: str) -> list[str]:
        """部门品种列表（去重排序）：签到表二级筛选用，取值见 repository 的名单口径。"""
        rows = await self.repo.list_roster_variety_rows(department)
        varieties: list[str] = []
        for variety, concurrent in rows:
            for raw in (variety, concurrent):
                if not raw:
                    continue
                for v in str(raw).split("、"):
                    v = v.strip()
                    if v and v != "——" and v not in varieties:
                        varieties.append(v)
        return sorted(varieties)

    async def list_filter_options(
        self,
        *,
        departments: set[str] | None = None,
        employee_number: str | None = None,
        visible_employee_numbers: frozenset[str] | None = None,
        restricted_departments: frozenset[str] = frozenset(),
        named_employee_numbers: frozenset[str] = frozenset(),
    ) -> dict[str, list[str]]:
        """筛选下拉选项：聚合各可枚举字段的现有取值（按数据范围收敛，品种限定、指定人员同口径）。"""
        return await self.repo.get_filter_options(
            departments=departments, employee_number=employee_number,
            visible_employee_numbers=visible_employee_numbers,
            restricted_departments=restricted_departments,
            named_employee_numbers=named_employee_numbers,
        )

    # ── 年度培训计划上传 ──

    _PLAN_COLUMN_MAP: dict[str, str] = {
        "年度": "year",
        "年份": "year",
        "部门": "department",
        "体现部门": "department",
        "品种": "variety",
        "月份": "month",
        "培训时间": "month",
        "培训人数": "trainee_count",
        "课时": "duration_hours",
        "培训内容及使用教材": "content_and_textbook",
        "培训内容": "content_and_textbook",
        "培训对象": "target_audience",
        "参加岗位/参加人数": "position_and_count",
        "授课单位及授课人": "position_and_count",
        "授课单位/培训师": "position_and_count",
        "培训方式": "training_method",
        "考核方式": "assessment_method",
        "培训地点": "location",
        "注意事项": "notes",
        "培训学时": "training_hours",
        "培训跟踪": "tracking_status",
        "确认者": "confirmer",
        "确认人": "confirmer",
        "确认人/日期": "_confirmer_date",
        "确认日期": "confirm_date",
        "实施日期": "confirm_date",
        "提醒实施": "confirm_date",
        "培训季度及课时": "_quarter_hours",
        "部门管理员": "confirmer",
        "备注": "remarks",
    }

    # 年度计划「部门」的特殊值：厂级计划对所有部门可见，明细进厂级培训执行页
    _FACTORY_DEPARTMENT = "厂级"
    # 培训对象以上面这些词开头的，是面向全厂的培训（公司全体员工 / 公司全员 / 全体员工 / 全员…）；
    # 带部门名的写法（「仓储部全员」「提炼工程二部全体员工」「部门全体员工」）不以这些词开头，仍是部门级
    _FACTORY_AUDIENCE_PREFIXES = ("公司", "全公司", "全厂", "全体", "全员")

    @classmethod
    def _is_factory_level_row(
        cls, departments: list[str], target_audience: str | None
    ) -> bool:
        """这一行是否归属厂级培训：部门列（体现部门 / 部门）任一写了「厂级」，或培训对象是公司全员类写法。"""
        if any(cls._FACTORY_DEPARTMENT in d for d in departments):
            return True
        audience = "".join(str(target_audience or "").split())
        return audience.startswith(cls._FACTORY_AUDIENCE_PREFIXES)

    @classmethod
    def _scan_plan_scope_violations(
        cls,
        rows: Sequence[Sequence[Any]],
        data_start: int,
        col_map: dict[int, str],
        allowed_departments: Set[str],
        fallback_dept: str | None,
        scoped_varieties: Mapping[str, Collection[str]] | None = None,
    ) -> list[str]:
        """受限用户上传年度计划的整文件预检：返回越权数据行的「第 N 行： 原因」清单。

        部门取值与逐行导入同一口径（部门列最后一个非空值，缺列时回落标题行「部门：xxx」）；
        厂级行、授权外部门行、缺部门行都算越权——整份拒绝，不做行级静默跳过。
        scoped_varieties（部门 → 授权品种集）非空时再校验品种：授权部门带了品种限定的，
        行里的品种必须都在授权品种内；没写品种、或写「——」（没填品种的标记，与
        grant_scopes / variety_scope 同一写法）算部门级内容放行——品种只收窄到具体对象，
        不把整份部门计划拦死（2026-12-25 用户口径）。
        """
        dept_cols = [ci for ci, fn in col_map.items() if fn == "department"]
        audience_cols = [ci for ci, fn in col_map.items() if fn == "target_audience"]
        variety_cols = [ci for ci, fn in col_map.items() if fn == "variety"]
        violations: list[str] = []
        for row_idx, row in enumerate(rows[data_start:], start=data_start + 1):
            if all(c is None for c in row):
                continue
            dept_values = [
                str(row[ci]).strip() for ci in dept_cols
                if ci < len(row) and row[ci] is not None and str(row[ci]).strip()
            ]
            audience = ""
            for ci in audience_cols:
                if ci < len(row) and row[ci] is not None and str(row[ci]).strip():
                    audience = str(row[ci]).strip()
                    break
            dept = dept_values[-1] if dept_values else (fallback_dept or "")
            if not dept:
                violations.append(f"第{row_idx}行: 缺少部门")
            elif cls._is_factory_level_row([*dept_values, dept], audience):
                violations.append(f"第{row_idx}行: 厂级行，仅可由全量范围管理员上传")
            elif dept not in allowed_departments:
                violations.append(f"第{row_idx}行: 部门「{dept}」不在可上传范围")
            elif variety_cols and scoped_varieties:
                granted = scoped_varieties.get(dept)
                if not granted:
                    continue  # 该部门的授权没带品种限定：整部门可传，品种不收窄
                raw = ""
                for ci in variety_cols:
                    if ci < len(row) and row[ci] is not None and str(row[ci]).strip():
                        raw = str(row[ci]).strip()
                        break
                parts = [p.strip() for p in re.split(r"[、，,;；]", raw) if p.strip()]
                outside = next((p for p in parts if p != "——" and p not in granted), None)
                if outside is not None:
                    violations.append(
                        f"第{row_idx}行: 部门「{dept}」品种「{outside}」不在授权品种范围"
                    )
        return violations

    @staticmethod
    def _parse_combined_quarter_hours(raw: str) -> dict[str, Any]:
        """解析导出格式的"培训季度及课时"列：'1月\n8课时' → {month, duration_hours}"""
        result: dict[str, Any] = {}
        if not raw or not raw.strip():
            return result
        parts = [p.strip() for p in raw.replace("\n", " ").split() if p.strip()]
        for part in parts:
            if part.endswith("课时") or part.endswith("学时"):
                try:
                    result["duration_hours"] = float(part.rstrip("课时学时"))
                except ValueError:
                    pass
            elif "月" in part:
                result["month"] = part
            else:
                # 可能是纯数字月份
                try:
                    int(part)
                    result["month"] = f"{part}月"
                except ValueError:
                    pass
        return result

    @staticmethod
    def _parse_combined_confirmer_date(raw: str) -> dict[str, Any]:
        """解析导出格式的"确认人/日期"列：'张三 / 2024-01-15' → {confirmer, confirm_date}"""
        result: dict[str, Any] = {}
        if not raw or not raw.strip():
            return result
        if " / " in raw:
            parts = raw.split(" / ", 1)
            name = parts[0].strip()
            if name:
                result["confirmer"] = name
            date_str = parts[1].strip()
            if date_str:
                parsed = EmployeeService._parse_date_value(date_str)
                if parsed:
                    result["confirm_date"] = parsed
        else:
            # 可能只是确认人名字
            result["confirmer"] = raw.strip()
        return result

    async def upload_annual_plan(
        self, file_bytes: bytes, *,
        allowed_departments: Set[str] | None = None,
        uploader_id: UUID | None = None,
        hr_scope: HrAccessContext | None = None,
        filename: str | None = None,
        scoped_varieties: Mapping[str, Collection[str]] | None = None,
    ) -> dict[str, Any]:
        """从 Excel（.xlsx）或 Word 模板（.doc / .docx，2026-12-25 起）批量导入年度培训计划，
        按年度+部门自动分类。Word 走 annual_plan_word 解析成同一形态的行矩阵，后续同管线。

        支持两种 Excel 布局：
        1. 系统导出格式：标题行 → 部门行 → 表头行 → 数据行
        2. 自定义格式：第一行直接为表头，需包含「年度」「部门」列
        Word 支持两类 QA 表单：TEM.01.1101.004「年度培训计划（年）」（部门归属取抬头
        「制定部门」）与 TEM.01.1107.003「年厂级培训计划/实施表」（整份归厂级）。

        厂级行归入「厂级」计划：部门列（体现部门 / 部门）写了「厂级」，或培训对象是
        公司全员类写法（见 _is_factory_level_row）时，这一行不按「部门」列（主办部门）归，
        整行进同年度的「厂级」计划。

        allowed_departments 非 None 时为受限用户上传，整文件预检（_scan_plan_scope_violations，
        品种限定经 scoped_varieties 传入）：出现越权部门行 / 越权品种行 / 厂级行 / 缺部门行时
        整份 422 拒绝，不做行级静默跳过；Word 文件先做文件级预检（厂级文件 / 抬头制定部门越权
        直接整份拒绝，报错比逐行清单直白）。
        计划按「自己名下」（created_by=uploader_id）取/建，与全量用户传的同名计划互不混淆。
        uploader_id 落到新建计划的 created_by 上（全量用户也写，用于上传人展示与可见性）。
        每行使用独立 SAVEPOINT，单行失败不影响其他行。
        命中已有明细的行会把 培训主题 / 一级培训日期 / 授课人 按明细带到已发起的执行批次
        （口径同页面编辑，要批次管理权限；hr_scope 不传=服务层直接调用，视为没有权限、不动批次）。
        各行的同步结果汇总进返回值的 batch_sync：哪些项没带过去（及原因）要让上传的人看得到。
        """
        from app.modules.hr.models import AnnualTrainingPlan, AnnualTrainingPlanItem
        from app.modules.hr.service.factory_training import (
            sync_linked_batch_from_plan_item,
        )
        from app.modules.hr.xlsx_utils import read_first_sheet_rows

        # factory_training 是函数内导入：避免与厂级培训服务互相顶层导入（命中已有明细时要同步执行批次）
        rows: Sequence[Sequence[Any]]
        if filename and filename.lower().endswith((".doc", ".docx")):
            from app.modules.hr.service.annual_plan_word import parse_annual_plan_word

            word_plan = await asyncio.to_thread(parse_annual_plan_word, file_bytes, filename)
            if allowed_departments is not None:
                # Word 文件级预检：整份文件只有一份数据（抬头一个部门 / 整份厂级），比逐行清单报错直白
                if word_plan.kind == "factory":
                    raise HTTPException(422, "厂级培训计划/实施表仅可由全量范围管理员上传")
                if word_plan.plan_dept not in allowed_departments:
                    raise HTTPException(
                        422,
                        f"上传中止：文档抬头制定部门「{word_plan.plan_dept}」不在可上传范围，"
                        "仅可上传授权部门的计划内容",
                    )
            rows = word_plan.rows
        else:
            rows = await asyncio.to_thread(read_first_sheet_rows, file_bytes)
        if not rows:
            raise ValueError("文件为空")

        # ── 智能识别表头行：跳过标题行（如 "2026 年培训计划"、"部门：xxx"）──
        header_row_idx = 0
        col_map: dict[int, str] = {}
        for i, row in enumerate(rows):
            candidate = [str(c).strip() if c else "" for c in row]
            mapping = {idx: self._PLAN_COLUMN_MAP[h] for idx, h in enumerate(candidate) if h in self._PLAN_COLUMN_MAP}
            if len(mapping) >= 2:  # 至少有 2 列能匹配才认为是表头行
                header_row_idx = i
                col_map = mapping
                break

        if not col_map:
            raise ValueError(
                "未识别到有效的表头列。支持的列名：年度/年份、部门、月份、培训人数、课时、"
                "培训内容及使用教材、培训对象、参加岗位/参加人数、授课单位及授课人、"
                "培训方式/考核方式、培训跟踪、确认人/确认者/确认人及日期、备注、培训季度及课时"
            )

        has_year_col = "year" in col_map.values()
        has_dept_col = "department" in col_map.values()

        # 如果表头行不含「年度」或「部门」列，尝试从标题行提取缺失的字段
        plan_year: int | None = None
        plan_dept: str | None = None
        if not has_year_col or not has_dept_col:
            for i in range(header_row_idx):
                cell_text = " ".join(
                    [str(c).strip() for c in rows[i] if c is not None]
                ).strip()
                import re
                if not has_year_col:
                    year_match = re.search(r"(\d{4})\s*年", cell_text)
                    if year_match:
                        plan_year = int(year_match.group(1))
                if not has_dept_col:
                    dept_match = re.search(r"部门[：:]\s*(.+)", cell_text)
                    if dept_match:
                        plan_dept = dept_match.group(1).strip()
            if not has_year_col and plan_year is None:
                plan_year = date.today().year
            if not has_dept_col and plan_dept is None:
                raise ValueError(
                    "Excel 表头缺少「部门」列，且标题行未找到「部门：xxx」。"
                    "请在 Excel 中添加「部门」列，或在标题行写明「部门：xxx」"
                )

        # ── 受限用户整文件预检：出现越权行时在落库前整份拒绝 ──
        data_start = header_row_idx + 1
        if allowed_departments is not None:
            violations = self._scan_plan_scope_violations(
                rows, data_start, col_map, allowed_departments, plan_dept,
                scoped_varieties=scoped_varieties,
            )
            if violations:
                shown = violations[:10]
                more = f"…等共 {len(violations)} 行越权" if len(violations) > 10 else ""
                raise HTTPException(
                    422,
                    "上传中止："
                    + "；".join(shown)
                    + more
                    + "。仅可上传授权部门的计划内容，厂级行由全量范围管理员上传，请修改文件后重传",
                )

        # ── 逐行解析数据（用 begin_nested 做行级 SAVEPOINT 隔离）──
        plan_cache: dict[tuple[int, str], AnnualTrainingPlan] = {}
        created, updated, errors = 0, 0, []
        factory_level, moved_to_factory = 0, 0
        # 各命中已有明细的行带到执行批次的结果：(Excel 行号, 同步结果)；行级 SAVEPOINT 提交成功才算
        batch_syncs: list[tuple[int, dict[str, Any]]] = []
        skip_fields = {"year", "department", "_quarter_hours", "_confirmer_date", "variety"}
        # 受限用户按「自己名下」取/建计划（独立计划形态：与全量用户传的同名计划互不混淆）
        owner_filter = uploader_id if allowed_departments is not None else None

        async def _load_plan(
            y: int, name: str, *, create: bool = False
        ) -> AnnualTrainingPlan | None:
            """按年度+部门取计划；受限用户只取自己创建的；create=True 时没有就新建（调用处已在行级 SAVEPOINT 内）。

            独立计划形态下同 (年度, 部门) 可能并存多份（全量用户一份 + 各部门用户各自一份）。
            全量用户的合并优先级：存量（无上传人）计划 → 自己名下；都没有则新建自己名下的
            一份，不把行并进别人报送的计划——各上传人的桶保持纯净，重传恒合并进同一份。
            """
            cached = plan_cache.get((y, name))
            if cached is not None:
                return cached
            conditions: list[Any] = [
                AnnualTrainingPlan.year == y,
                AnnualTrainingPlan.department == name,
                AnnualTrainingPlan.is_deleted == False,  # noqa: E712
            ]
            if owner_filter is not None:
                conditions.append(AnnualTrainingPlan.created_by == owner_filter)
            candidates = (await self.repo.session.execute(
                select(AnnualTrainingPlan)
                .where(*conditions)
                .order_by(AnnualTrainingPlan.created_at)
            )).scalars().all()
            found: AnnualTrainingPlan | None = None
            if owner_filter is not None:
                found = candidates[0] if candidates else None
            elif name == "厂级":
                # review 2nd-2：「厂级」是全厂唯一一份——存量（无上传人）优先，
                # 否则只要有就用那一份，不按上传人分桶（防同年度冒出多张厂级计划）
                found = next((c for c in candidates if c.created_by is None), None)
                if found is None:
                    found = candidates[0] if candidates else None
            else:
                found = next((c for c in candidates if c.created_by is None), None)
                if found is None and uploader_id is not None:
                    found = next(
                        (c for c in candidates if c.created_by == uploader_id), None
                    )
            if found is None and create:
                found = AnnualTrainingPlan(
                    year=y, department=name, status="草稿", created_by=uploader_id,
                )
                self.repo.session.add(found)
                await self.repo.session.flush()
            if found is not None:
                plan_cache[(y, name)] = found
            return found

        def _same_text(column: Any, value: Any) -> Any:
            """缺失值入库是 NULL，不能拿空串去比较，否则重传会不断新增重复行。"""
            return column == value if value else column.is_(None)

        for row_idx, row in enumerate(rows[data_start:], start=data_start + 1):
            if all(c is None for c in row):
                continue

            # ── 先解析数据（无 DB 操作），做预校验 ──
            data: dict[str, Any] = {}
            # 部门列可能不止一个（体现部门 / 部门），任一写「厂级」整行就归厂级
            dept_values: list[str] = []
            parse_error = ""
            for ci, fn in col_map.items():
                v = row[ci] if ci < len(row) else None
                if v is None or (isinstance(v, str) and v.strip() == ""):
                    continue
                if isinstance(v, str):
                    v = v.strip()

                # 处理组合列
                if fn == "_quarter_hours":
                    combined = self._parse_combined_quarter_hours(str(v))
                    data.update(combined)
                    continue
                if fn == "_confirmer_date":
                    combined = self._parse_combined_confirmer_date(str(v))
                    data.update(combined)
                    continue

                if fn == "month" and isinstance(v, str) and len(v) > 16:
                    v = v[:16]
                if fn in ("year", "trainee_count"):
                    try:
                        v = int(float(str(v)))
                    except (ValueError, TypeError):
                        parse_error = "年度格式不正确" if fn == "year" else "培训人数格式不正确"
                        break
                if fn in ("duration_hours", "training_hours"):
                    try:
                        s = str(v).strip().rstrip('hH小时课时')
                        v = float(s)
                    except (ValueError, TypeError):
                        continue
                if fn == "confirm_date":
                    parsed = self._parse_date_value(v)
                    if parsed:
                        v = parsed
                    else:
                        continue
                data[fn] = v
                if fn == "department":
                    dept_values.append(str(v))

            if parse_error:
                errors.append(f"第{row_idx}行: {parse_error}")
                continue

            # 预校验：必须有部门和有效数据（受限用户的越权行已在落库前整文件拒绝，此处不再行级过滤）
            dept = data.get("department", "") or plan_dept or ""
            year = data.get("year") or plan_year or date.today().year
            if not dept:
                errors.append(f"第{row_idx}行: 缺少部门")
                continue

            item_data = {k: v for k, v in data.items() if k not in skip_fields}
            if not item_data:
                errors.append(f"第{row_idx}行: 无有效数据")
                continue

            # 厂级行不按主办部门归，整行进「厂级」计划
            is_factory = self._is_factory_level_row(
                [*dept_values, dept], item_data.get("target_audience")
            )
            plan_name = self._FACTORY_DEPARTMENT if is_factory else dept

            cache_key = (int(year), str(plan_name))

            # ── DB 操作放在嵌套事务内，单行失败不影响其他行 ──
            nested: AsyncSessionTransaction | None = None
            try:
                nested = await self.repo.session.begin_nested()

                # 找或创建年度计划
                plan = await _load_plan(int(year), str(plan_name), create=True)
                if plan is None:
                    raise RuntimeError("年度计划创建失败")

                # 添加计划项（去重：同计划+同内容+同月份视为重复，跳过）
                content = item_data.get("content_and_textbook")
                month_val = item_data.get("month")
                audience = item_data.get("target_audience")
                existing_item = (await self.repo.session.execute(
                    select(AnnualTrainingPlanItem).where(
                        AnnualTrainingPlanItem.plan_id == plan.id,
                        _same_text(AnnualTrainingPlanItem.content_and_textbook, content),
                        _same_text(AnnualTrainingPlanItem.month, month_val),
                        AnnualTrainingPlanItem.is_deleted == False,  # noqa: E712
                    )
                )).scalar_one_or_none()

                moved = False
                row_sync: dict[str, Any] | None = None
                if existing_item is None and is_factory and dept != self._FACTORY_DEPARTMENT:
                    # 厂级归类上线前，厂级行按主办部门归错过：同年度、同内容、同月份、同培训对象的
                    # 那一条挪进厂级计划（明细 ID 不变，已关联的培训执行批次不断），不另起新行
                    legacy_plan = await _load_plan(int(year), str(dept))
                    legacy_item = None
                    if legacy_plan is not None:
                        legacy_item = (await self.repo.session.execute(
                            select(AnnualTrainingPlanItem).where(
                                AnnualTrainingPlanItem.plan_id == legacy_plan.id,
                                _same_text(AnnualTrainingPlanItem.content_and_textbook, content),
                                _same_text(AnnualTrainingPlanItem.month, month_val),
                                _same_text(AnnualTrainingPlanItem.target_audience, audience),
                                AnnualTrainingPlanItem.is_deleted == False,  # noqa: E712
                            )
                        )).scalar_one_or_none()
                    if legacy_item is not None:
                        legacy_item.plan_id = plan.id
                        existing_item = legacy_item
                        moved = True

                if existing_item:
                    for k, v in item_data.items():
                        setattr(existing_item, k, v)
                else:
                    self.repo.session.add(
                        AnnualTrainingPlanItem(plan_id=plan.id, **item_data)
                    )
                await self.repo.session.flush()
                if existing_item and hr_scope is not None:
                    # 培训主题 / 一级培训日期 / 授课人 按这次重传后的明细带到已发起的执行批次；
                    # 没发起过执行返回 None、什么都不做
                    row_sync = await sync_linked_batch_from_plan_item(
                        self.repo.session, existing_item, hr_scope,
                    )
                await nested.commit()

                # 行级 SAVEPOINT 提交成功后再计数：中途失败的行只计入 errors
                if existing_item:
                    updated += 1
                else:
                    created += 1
                if row_sync is not None:
                    batch_syncs.append((row_idx, row_sync))
                factory_level += int(is_factory)
                moved_to_factory += int(moved)
            except Exception as e:
                assert nested is not None  # SAVEPOINT 未建立时无事务可回滚，与原行为一致向上抛
                await nested.rollback()
                # 清除可能已失效的缓存（plan 在本次嵌套事务中新建但被回滚了）
                plan_cache.pop(cache_key, None)
                errors.append(f"第{row_idx}行: {e}")

        return {
            "created": created,
            "updated": updated,
            "errors": errors,
            # 归入厂级计划的行数，其中由主办部门计划挪进来的行数（重传归类规则上线前传过的文件时才有）
            "factory_level": factory_level,
            "moved_to_factory": moved_to_factory,
            # 带到培训执行的汇总：synced_rows = 有项目同步过去的明细数（一场培训一条明细）；
            # skipped = 没带过去的项（Excel 行号 + 字段 + 原因），如日期晚于已登记的二级场次、
            # 没有执行批次管理权限
            "batch_sync": {
                "synced_rows": sum(1 for _, s in batch_syncs if s["synced"]),
                "skipped": [
                    {"row": row, **item} for row, s in batch_syncs for item in s["skipped"]
                ],
            },
        }
