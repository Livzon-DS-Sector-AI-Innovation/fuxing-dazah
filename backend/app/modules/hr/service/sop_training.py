"""SOP 培训业务逻辑：文件登记表 + 各部二级表。

登记表（对齐 010版 Excel 模板）：每年一张，每行一个培训文件，按年归档、颜色标注、可导出。
提交登记时按「培训涉及部门」自动生成各部二级表记录，并飞书卡片通知各部门培训管理员。
二级表：培训管理员选择自定义分类人员后生成培训材料（生成即完成，自动带出部门当前培训师）；
支持多条 SOP 同场合并生成一套培训材料。

HTTP 层（路由、依赖注入、响应构造）见 api/sop_training.py，本模块由其纯搬迁而来。
"""
import json
import logging
import re
import zipfile
from collections.abc import Sequence
from datetime import UTC, date, datetime
from io import BytesIO
from typing import Any, TypedDict
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import ColumnElement, and_, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.hr.deps import HrAccessContext
from app.modules.hr.docx_dates import format_doc_date
from app.modules.hr.employee_sync.variety_scope import (
    mask_person_rows,
    preserve_invisible_rows,
)
from app.modules.hr.models import SopTrainingEntry, SopTrainingRecord, TrainingLedger
from app.modules.hr.service import classification_people
from app.modules.hr.service.absence_document_generator import generate_absence_list
from app.modules.hr.service.assessment_questions import (
    format_score,
    score_number,
    unscored_questions,
)
from app.modules.hr.service.qa_auto_scores import (
    ensure_stored_score_rows,
    lock_score_row,
    lock_score_rows,
    merge_stored_score_rows,
    narrowed_score_rows_for,
    stored_scores_for,
)
from app.modules.hr.service.training_attendees import (
    LeaveCounts,
    absent_department_members,
    absent_trainees,
    attendee_sql,
    on_duty_trainees,
    query_leave_counts,
    query_scoped_leave_counts,
)
from app.modules.hr.service.training_department_order import (
    training_department_order_sql,
)
from app.modules.hr.service.training_ledgers import existing_ledger_numbers
from app.modules.hr.service.training_time_text import (
    TrainingTimeValueError,
    clean_time_of_day,
    face_time_text,
    self_study_range_text,
    validate_time_pair,
)
from app.modules.hr.session_claims import (
    claim_new_session,
    record_claim_visible,
    records_claim_visible,
)

logger = logging.getLogger(__name__)


# ─── 工具函数 ───


def _ensure_entry_in_scope(hr_scope: HrAccessContext, entry: SopTrainingEntry) -> None:
    """二级表记录数据范围校验：记录按部门归属，越界抛 403。"""
    if hr_scope.is_unrestricted:
        return
    if not hr_scope.scoped_departments:
        raise HTTPException(403, "数据范围限制：仅可访问本人相关数据")
    if entry.department not in hr_scope.scoped_departments:
        raise HTTPException(403, f"数据范围限制：仅可操作授权部门记录（{entry.department}）")


def _entry_is_placeholder(e: SopTrainingEntry) -> bool:
    """条目是不是还没登记过的空壳（2026-12-24 认领口径，同厂级场次）：没排人、没排
    日期/完成时间/培训师、没起场次名、还没生成材料。空壳对所有人公共可见，谁先排上
    内容就归谁（认领）；已生成材料（状态已生成）不算空壳。"""
    return not (
        (e.manual_personnel if isinstance(e.manual_personnel, list) else [])
        or _json_loads(e.personnel)
        or e.training_date
        or e.complete_time
        or e.trainer
        or (e.session_name or "").strip()
        or e.generated_at
    )


async def _entry_session_visible(
    session: AsyncSession, hr_scope: HrAccessContext, e: SopTrainingEntry,
) -> bool:
    """条目（场次）对当前用户是否可见（2026-12-24 认领口径，同厂级场次，取代 12-22 的
    品种屏蔽）：公共条目（空壳/全量账号登记的/存量无归属的）与本人认领的可见，
    其他受限管理员认领的不可见；认领人账号已软删的视为公共。"""
    return await record_claim_visible(session, hr_scope, e)


async def _ensure_entry_session_visible(
    session: AsyncSession, hr_scope: HrAccessContext, e: SopTrainingEntry,
) -> None:
    """直达接口（条目编辑/删除/题目/满分/写台账/材料）的场次可见性守卫：其他受限
    管理员认领的条目 403。

    与 _ensure_entry_in_scope 部门守卫配套——部门过了但条目是别的管理员登记的同样碰不得。"""
    if not await _entry_session_visible(session, hr_scope, e):
        raise HTTPException(403, "该场次由其他培训管理员登记，不在您的可见范围内")


def _json_loads(raw: Any) -> list[Any]:
    """解析 JSON 数组字段，兼容 list 与 str。"""
    if not raw:
        return []
    if isinstance(raw, list):
        return raw
    try:
        val = json.loads(raw)
        return val if isinstance(val, list) else []
    except Exception:
        return []


def is_record_creator(hr_scope: HrAccessContext, record: SopTrainingRecord) -> bool:
    """当前用户是不是这条登记的创建人（2026-12-24「A 不可以修改 B 创建的登记」）。

    creator_user_id 优先（同名多账号靠它区分）；存量行没有值时按 created_by 姓名兜底比对
    ——姓名对不上同名账号时按非创建人处理（fail-closed，创建人仍可用全量账号处理）。
    """
    if record.creator_user_id is not None:
        return record.creator_user_id == hr_scope.user.id
    return bool(record.created_by) and record.created_by == (hr_scope.user.name or "")


def _sop_trainee_group(initiator: str, involved: list[Any]) -> str:
    """培训对象群体词（四份材料统一，2026-12-24 用户口径）：「全体员工及「参训部门」培训师」。

    参训部门 = involved 去掉发起部门（发起部门的人已含在「全体员工」里，避免
    「QA全体员工及QA、QC培训师」的冗余）；没有其他参训部门时只写「全体员工」。
    材料生成器拼成「{发起部门}」+ 群体词；前端 SopRecordFormModal 的自动填充是同一
    写法（sopTraineeText），改这里要同步改。
    """
    others: list[str] = []
    for d in involved:
        name = str(d).strip()
        if name and name != initiator and name not in others:
            others.append(name)
    if not others:
        return "全体员工"
    return f"全体员工及「{'、'.join(others)}」培训师"


def _sop_trainee_target(initiator: str, involved: list[Any]) -> str:
    """登记表 trainees 字段的兜底全文：「发起部门」全体员工及「参训部门」培训师。"""
    return f"「{initiator}」{_sop_trainee_group(initiator, involved)}"


async def _lookup_level1_trainer(session: AsyncSession, department: str) -> str | None:
    """查找部门的一级培训师（当前培训师）。

    口径统一：优先取部门培训人员配置表 dept_training_personnel.level1_trainer；
    未配置时兜底取内训师台账 trainers 中 is_level1 的该部门培训师。
    """
    from app.modules.hr.models import DeptTrainingPersonnel, HrTrainer
    result = (await session.execute(
        select(DeptTrainingPersonnel).where(
            DeptTrainingPersonnel.is_deleted == False,  # noqa: E712
            DeptTrainingPersonnel.display_department == department,
        )
    )).scalars().first()
    if result and result.level1_trainer:
        return result.level1_trainer
    trainer = (await session.execute(
        select(HrTrainer).where(
            HrTrainer.is_deleted == False,  # noqa: E712
            HrTrainer.department == department,
            # 「一级培训师」是页面新增/Excel 归一化后的取值；是/1/true 兼容历史存量值
            HrTrainer.is_level1.in_(["一级培训师", "是", "1", "true", "True"]),
        ).order_by(HrTrainer.created_at.asc())
    )).scalars().first()
    return trainer.name if trainer else None


async def _lookup_person_department(session: AsyncSession, name: str, fallback: str) -> str:
    """按姓名查培训人员名单的体现部门（同名取发起部门优先），查不到回落 fallback。

    考核人签到行的部门列用（2026-12-29）：默认考核人就是发起部门一级培训师，
    回落口径与默认带出一致；名单外手输的考核人查不到时也写发起部门。
    """
    from app.modules.hr.models import TrainingRosterProfile
    rows = (await session.execute(
        select(TrainingRosterProfile).where(
            TrainingRosterProfile.is_deleted == False,  # noqa: E712
            TrainingRosterProfile.name == name,
        )
    )).scalars().all()
    for p in rows:
        if p.department == fallback:
            return fallback
    return rows[0].department if rows else fallback


async def _resolve_training_admins(
    session: AsyncSession, record: SopTrainingRecord, departments: list[str]
) -> list[str]:
    """解析涉及部门的培训管理员姓名（去重、排序）。"""
    from app.modules.hr.models import DeptTrainingPersonnel

    if not departments:
        return []
    result = (await session.execute(
        select(DeptTrainingPersonnel).where(
            DeptTrainingPersonnel.is_deleted == False,  # noqa: E712
            DeptTrainingPersonnel.display_department.in_(departments),
        )
    )).scalars().all()
    admins: set[str] = set()
    for r in result:
        if r.training_admin:
            for a in r.training_admin.split(","):
                a = a.strip()
                if a:
                    admins.add(a)
    return sorted(admins)


async def _notify_training_admins(
    session: AsyncSession, record: SopTrainingRecord, departments: list[str]
) -> list[str]:
    """发送飞书卡片通知各涉及部门的培训管理员，返回实际通知到的姓名列表。"""
    try:
        admins = await _resolve_training_admins(session, record, departments)
        if not admins:
            return []

        from app.core.config import get_settings
        from app.modules.hr.feishu_review_service import _lookup_open_id, _send_card
        dept_text = "、".join(departments)
        elements: list[dict[str, Any]] = [
            {"tag": "div", "text": {"tag": "lark_md", "content": (
                f"**文件**：{record.file_name}\n"
                f"**涉及部门**：{dept_text}\n"
                f"**发起部门**：{record.initiator_department or '-'}\n请在系统中查看并处理"
            )}},
        ]
        # 深链直达二级表页面（进入后按数据范围只显示本人相关部门内容）
        frontend_url = (get_settings().FRONTEND_URL or "").rstrip("/")
        if frontend_url:
            elements.append({"tag": "action", "actions": [{
                "tag": "button",
                "text": {"tag": "plain_text", "content": "查看培训内容"},
                "type": "primary",
                "url": f"{frontend_url}/hr/training/sop-secondary",
            }]})
        card = {
            "header": {"title": {"tag": "plain_text", "content": "📋 新的SOP培训文件登记"}, "template": "blue"},
            "elements": elements,
        }
        import asyncio

        async def _send_one(name: str) -> str | None:
            oid = await _lookup_open_id(name)
            if not oid:
                return None
            await _send_card(oid, card)
            return name

        # 并发发送，避免提交流程被多个外部请求串行阻塞
        results = await asyncio.gather(*(_send_one(n) for n in admins))
        return [n for n in results if n]
    except Exception:
        logger.exception("通知培训管理员失败: record_id=%s", getattr(record, "id", None))  # 记录失败，便于排查
        return []


async def _sync_entries(session: AsyncSession, record: SopTrainingRecord) -> None:
    """按登记记录的培训涉及部门同步二级表：新增缺失部门，移除已取消且未生成材料的部门。

    移除只动没人认领过的条目（2026-12-24 认领口径）：管理员排了日期/人员还没生成材料的
    条目是别人的登记，登记改涉及部门不能顺手清掉。"""
    related = _json_loads(record.involved_departments)
    related = list(dict.fromkeys(str(d).strip() for d in related if str(d).strip()))
    existing_rows = (await session.execute(
        select(SopTrainingEntry).where(
            SopTrainingEntry.is_deleted == False,  # noqa: E712
            SopTrainingEntry.record_id == str(record.id),
        )
    )).scalars().all()
    existing_depts = {e.department for e in existing_rows}
    for dept in related:
        if dept not in existing_depts:
            session.add(SopTrainingEntry(record_id=str(record.id), department=dept))
    for e in existing_rows:
        if e.department not in related and e.status != "已生成" and e.created_by is None:
            e.is_deleted = True


def _record_dict(r: SopTrainingRecord, hr_scope: HrAccessContext | None = None) -> dict[str, Any]:
    return {
        "id": str(r.id),
        "year": r.year,
        "training_date": r.training_date,
        "file_name": r.file_name,
        "file_no": r.file_no,
        "effective_date": r.effective_date,
        "method": r.method,
        "complete_time": r.complete_time,
        "trainer": r.trainer,
        # 考核人（2026-12-29）：问答考核时印在签到表上；编辑弹窗回显 + 默认带出用
        "assessor": r.assessor,
        "trainees": r.trainees,
        "involved_departments": _json_loads(r.involved_departments),
        "change_note": r.change_note,
        "color": r.color,
        "status": r.status,
        "assessment_method": r.assessment_method,
        "assessment_questions": r.assessment_questions,
        "training_purpose": r.training_purpose,
        "files": _record_files(r),
        "initiator_department": r.initiator_department,
        # 「满分设置」：总表全套材料问答记录表上恒满分的人
        "full_score_names": r.full_score_names or [],
        "created_by": r.created_by,
        # 编辑/删除/转培训/转训通知按钮的显示依据（2026-12-24）：创建人本人或全量数据权限
        "can_manage": bool(
            hr_scope is None or hr_scope.is_unrestricted or is_record_creator(hr_scope, r)
        ),
        "created_at": str(r.created_at),
        "updated_at": str(r.updated_at),
    }


# ─── 变更类型（登记表颜色标注） ───

# 变更类型可多选（2026-12-29）：库里以「；」连接存储，按固定顺序归一化——
# 列表筛选按包含匹配、导出填充色取第一个，顺序稳定两边才不会一版一个样
CHANGE_TYPE_ORDER = ("新增", "修改", "撤销")


def _clean_change_type(raw: Any) -> str | None:
    """变更类型多选规整：兼容列表与「；」连接串，逐个校验合法值（非法 400），
    按 新增→修改→撤销 固定顺序去重连接；空 = None。"""
    if isinstance(raw, (list, tuple)):
        parts = [str(p or "").strip() for p in raw]
    else:
        parts = [p.strip() for p in str(raw or "").split("；")]
    parts = [p for p in parts if p]
    for p in parts:
        if p not in CHANGE_TYPE_ORDER:
            raise HTTPException(400, "变更类型应为 新增 / 撤销 / 修改")
    return "；".join(t for t in CHANGE_TYPE_ORDER if t in parts) or None


# ─── 考核方式 ───
# 决定「生成一套材料」打包哪些文件：阅读并理解→通知+签到+评估；
# 问答→通知+签到+问答实操记录+评估；笔试→通知+签到+试卷（题库有题才含）+评估
SOP_ASSESSMENT_METHODS = ("阅读并理解", "问答", "笔试")
# 考核方式未填时按培训方式取默认（R=自学 / T=面授）
ASSESSMENT_DEFAULT_BY_METHOD = {"R": "阅读并理解", "T": "问答"}


def _clean_assessor(raw: Any) -> str | None:
    """考核人规整（2026-12-29）：strip、空转 None；超列宽 64 直接 400，不落库报 DataError。"""
    val = str(raw or "").strip() or None
    if val and len(val) > 64:
        raise HTTPException(400, "考核人姓名过长（最多 64 字）")
    return val


def _effective_assessment(stored: str | None, method: str | None) -> str:
    """登记的考核方式优先；历史数据为空时按培训方式取默认。"""
    val = (stored or "").strip()
    if val:
        return val
    return ASSESSMENT_DEFAULT_BY_METHOD.get((method or "").strip(), "阅读并理解")


def _method_label(method: str | None) -> str:
    """R/T 转成 docx「培训方式」栏可读写法。"""
    m = (method or "").strip()
    return {"R": "自学", "T": "面授"}.get(m, m)


def _entry_effective_method(e: SopTrainingEntry, rec: SopTrainingRecord | None) -> str:
    """条目的生效培训方式（2026-12-29 场次可自选）：条目自己选的（own_method）优先，
    空跟随登记记录（一级）。列表展示、生成材料、写台账、导出统一取这个生效值。"""
    own = (e.method or "").strip()
    if own:
        return own
    return (rec.method or "").strip() if rec else ""


def _clean_entry_method(raw: Any) -> str | None:
    """场次培训方式入参规整：R / T；空 = 跟随登记记录（一级）。非法值 400。"""
    val = str(raw or "").strip().upper()
    if not val:
        return None
    if val not in ("R", "T"):
        raise HTTPException(400, "培训方式应为 R（自学）/ T（面授），留空跟随一级")
    return val


def _entries_assessment(
    rows: Sequence[SopTrainingEntry], record_map: dict[str, SopTrainingRecord],
) -> tuple[str, str]:
    """多条二级表条目合并出一套材料时的 (考核方式, 培训方式生效值)。

    培训方式按场次可自选（2026-12-29）：逐条取生效值（条目自己的优先、空跟随登记记录），
    取第一条有值的；考核方式仍在登记记录上，各取第一条有值的记录，没填按培训方式取默认。
    生成材料与弹窗预览共用，两边看到的考核方式才一致。R/T 混勾的拦截在
    batch_generate_materials（一套材料只能有一种培训方式的排版）。
    """
    method_val = ""
    for e in rows:
        val = _entry_effective_method(e, record_map.get(e.record_id or ""))
        if val:
            method_val = val
            break
    assessment_val = ""
    for e in rows:
        rec = record_map.get(e.record_id or "")
        if rec and rec.assessment_method:
            assessment_val = rec.assessment_method
            break
    return _effective_assessment(assessment_val, method_val), method_val


def _entries_training_purpose(
    rows: Sequence[SopTrainingEntry], record_map: dict[str, SopTrainingRecord],
) -> str | None:
    """多条二级表条目合并时的培训目的（review 2nd-7）。

    二级不输入，只读复用登记表（一级）填的：按勾选条目的顺序取第一条去空白后非空的值。
    预览（preview_batch_materials）与生成（batch_generate_materials）都走这里——之前
    预览按 record_map.values()（IN 查询无序）取、且没去空白，多条登记目的不同或只有
    空白时弹窗预览和导出材料会不一致。
    """
    for e in rows:
        rec = record_map.get(e.record_id or "")
        if rec and str(rec.training_purpose or "").strip():
            return str(rec.training_purpose).strip()
    return None


# ─── 合并登记（一条记录含多份培训文件） ───


class _RecordFile(TypedDict):
    """登记的培训文件条目：files JSON 的元素形态（file_name 必非空）。"""

    file_name: str
    file_no: str | None


def _normalize_files(raw: Any) -> list[_RecordFile] | None:
    """登记的 files 载荷清洗：剔除空行；返回 [{file_name, file_no}] 或 None。"""
    if not isinstance(raw, list):
        return None
    files: list[_RecordFile] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        name = str(item.get("file_name") or "").strip()
        if not name:
            continue
        no = str(item.get("file_no") or "").strip() or None
        files.append({"file_name": name, "file_no": no})
    return files or None


def _record_files(r: SopTrainingRecord) -> list[_RecordFile]:
    """登记的文件列表：files JSON 优先，回落单文件列（历史数据）。"""
    raw = _normalize_files(_json_loads(getattr(r, "files", None)))
    if raw:
        return raw
    return [{"file_name": r.file_name, "file_no": r.file_no}]


def _record_file_nos(r: SopTrainingRecord) -> list[str]:
    """题库匹配用的文件编号列表（合并登记取全部）。"""
    nos: list[str] = []
    for f in _record_files(r):
        no = f.get("file_no")
        if no:
            nos.append(no)
    return nos


def _joined_file_fields(files: list[_RecordFile]) -> tuple[str, str | None]:
    """files → (file_name, file_no) 展示串（「；」连接），列表/导出/搜索沿用单列。"""
    return (
        "；".join(f["file_name"] for f in files),
        "；".join(no for f in files if (no := f.get("file_no"))) or None,
    )


# ─── 登记表 ───


async def list_sop_record_years(session: AsyncSession) -> list[str]:
    """登记年份列表（不含当年时补当年）。"""
    rows = (await session.execute(
        select(SopTrainingRecord.year)
        .where(SopTrainingRecord.is_deleted == False)  # noqa: E712
        .distinct()
        .order_by(SopTrainingRecord.year.desc())
    )).scalars().all()
    years = [r for r in rows if r]
    if str(date.today().year) not in years:
        years.insert(0, str(date.today().year))
    return years


async def sop_record_dept_trainers(
    session: AsyncSession, departments: list[str]
) -> list[dict[str, str | None]]:
    """按部门查一级培训师：选择培训涉及部门后自动关联各对应部门的被培训人员。

    批量两查（配置表一次 + 内训师台账一次）而不是逐部门循环——登记表弹窗打开时会拿
    全部名单部门来过滤「没配置一级培训师的部门不进下拉」（2026-12-18 用户口径），
    35 个部门逐查是 70 条 SQL。口径与 _lookup_level1_trainer 一致：配置表
    level1_trainer 优先，未配置兜底内训师台账 is_level1 的该部门培训师（每部门最早一条）。
    """
    from app.modules.hr.models import DeptTrainingPersonnel, HrTrainer

    depts = list(dict.fromkeys(d for d in departments if d))
    if not depts:
        return []
    config_rows = (await session.execute(
        select(DeptTrainingPersonnel).where(
            DeptTrainingPersonnel.is_deleted == False,  # noqa: E712
            DeptTrainingPersonnel.display_department.in_(depts),
        )
    )).scalars().all()
    config_by_dept: dict[str, str] = {}
    for row in config_rows:
        if row.level1_trainer and row.display_department:
            config_by_dept.setdefault(row.display_department, row.level1_trainer)

    trainer_by_dept: dict[str, str] = {}
    fallback_depts = [d for d in depts if d not in config_by_dept]
    if fallback_depts:
        rows = (await session.execute(
            select(HrTrainer).where(
                HrTrainer.is_deleted == False,  # noqa: E712
                HrTrainer.department.in_(fallback_depts),
                # 「一级培训师」是页面新增/Excel 归一化后的取值；是/1/true 兼容历史存量值
                HrTrainer.is_level1.in_(["一级培训师", "是", "1", "true", "True"]),
            ).order_by(HrTrainer.created_at.asc())
        )).scalars().all()
        for trainer in rows:
            if trainer.department:
                trainer_by_dept.setdefault(trainer.department, trainer.name)

    return [
        {
            "department": d,
            "trainer": config_by_dept.get(d) or trainer_by_dept.get(d),
        }
        for d in departments
    ]


async def list_sop_records(
    session: AsyncSession, hr_scope: HrAccessContext | None,
    year: str | None, color: str | None, keyword: str | None,
) -> list[dict[str, Any]]:
    """培训文件登记表列表（年份/颜色/关键词筛选）；每行带 can_manage（创建人/全量可编辑）。"""
    stmt = select(SopTrainingRecord).where(SopTrainingRecord.is_deleted == False)  # noqa: E712
    if year:
        stmt = stmt.where(SopTrainingRecord.year == year)
    if color:
        # 变更类型多选「；」连接存储：按单值包含匹配——勾「新增」也能看到「新增；修改」的行
        stmt = stmt.where(SopTrainingRecord.color.ilike(f"%{color}%"))
    if keyword:
        stmt = stmt.where(
            SopTrainingRecord.file_name.ilike(f"%{keyword}%")
            | SopTrainingRecord.file_no.ilike(f"%{keyword}%")
        )
    rows = (await session.execute(
        stmt.order_by(SopTrainingRecord.training_date, SopTrainingRecord.created_at)
    )).scalars().all()
    return [_record_dict(r, hr_scope) for r in rows]


async def create_sop_record(
    session: AsyncSession, hr_scope: HrAccessContext, payload: dict[str, Any],
) -> dict[str, str]:
    """登记培训文件，默认保存为草稿；点「提交/通知」后才生成二级表并通知各部门培训管理员。

    带 files（[{file_name, file_no}]）时为合并登记：一条记录含多份文件，
    file_name/file_no 存「；」连接的展示串，结构化访问走 files。
    """
    files: list[_RecordFile] | None = _normalize_files(payload.get("files"))
    if not payload.get("file_name") and not files:
        raise HTTPException(400, "请填写文件名称")
    # 列宽校验：非法值直接 400，而不是落库时 PG DataError 500
    year_val = str(payload.get("year") or date.today().year).strip()
    if len(year_val) != 4 or not year_val.isdigit():
        raise HTTPException(400, "年份格式不正确（应为 4 位数字年份）")
    if payload.get("method") and len(str(payload["method"]).strip()) > 4:
        raise HTTPException(400, "培训方式应为 R / T")
    assessment = str(payload.get("assessment_method") or "").strip() or None
    if assessment and assessment not in SOP_ASSESSMENT_METHODS:
        raise HTTPException(400, "考核方式应为 阅读并理解 / 问答 / 笔试")
    # 考核人（2026-12-29）：问答考核的考核人，默认发起部门一级培训师（前端带出），登记人可改
    assessor = _clean_assessor(payload.get("assessor"))
    # 变更类型可多选（2026-12-29）：兼容多选数组与「；」连接串，按固定顺序归一化存储
    color_val = _clean_change_type(payload.get("color"))
    if not files:
        files = [{"file_name": str(payload["file_name"]).strip(), "file_no": payload.get("file_no")}]
    file_name, file_no = _joined_file_fields(files)
    if len(file_name) > 512:
        raise HTTPException(400, "合并后的文件名称过长，请拆分登记")
    involved = list(dict.fromkeys(
        str(d).strip() for d in _json_loads(payload.get("involved_departments")) if str(d).strip()
    ))
    initiator = payload.get("initiator_department") or ""
    r = SopTrainingRecord(
        year=year_val,
        training_date=payload.get("training_date"),
        file_name=file_name,
        file_no=file_no,
        files=json.dumps(files, ensure_ascii=False),
        effective_date=payload.get("effective_date"),
        method=payload.get("method"),
        assessment_method=assessment,
        complete_time=payload.get("complete_time"),
        trainer=payload.get("trainer"),
        assessor=assessor,
        trainees=payload.get("trainees") or (
            _sop_trainee_target(initiator, involved) if initiator else None
        ),
        involved_departments=json.dumps(involved, ensure_ascii=False),
        change_note=payload.get("change_note"),
        color=color_val or "新增",
        # 状态由提交流程控制：创建一律草稿，不允许客户端直接指定状态绕过状态机
        status="草稿",
        initiator_department=initiator or None,
        created_by=hr_scope.user.name or "",
        creator_user_id=hr_scope.user.id,
    )
    session.add(r)
    await session.commit()
    return {"id": str(r.id)}


async def submit_sop_record(
    session: AsyncSession, record_id: UUID
) -> tuple[dict[str, Any] | None, str]:
    """转培训：自动收录到相关部门二级表，并飞书通知对应培训管理员（返回通知名单）。"""
    r = await session.get(SopTrainingRecord, record_id)
    if not r or r.is_deleted:
        raise HTTPException(404, "记录不存在")
    involved = _json_loads(r.involved_departments)
    if not involved:
        raise HTTPException(400, "请先填写培训涉及部门")
    was_submitted = r.status == "已提交"
    r.status = "已提交"
    await session.commit()
    await _sync_entries(session, r)
    await session.commit()
    if not was_submitted:
        notified = await _notify_training_admins(session, r, involved)
        return (
            {"notified_admins": notified},
            "已转培训，二级表已生成" + (f"并通知：{'、'.join(notified)}" if notified else "（未配置培训管理员，仅收录二级表）"),
        )
    return None, "已转培训过，二级表已同步"


async def get_record_training_admins(
    session: AsyncSession, record_id: UUID
) -> dict[str, list[str]]:
    """转培训前的确认清单：返回涉及部门的培训管理员姓名列表。"""
    r = await session.get(SopTrainingRecord, record_id)
    if not r or r.is_deleted:
        raise HTTPException(404, "记录不存在")
    involved = _json_loads(r.involved_departments)
    admins = await _resolve_training_admins(session, r, involved)
    return {"admins": admins}


async def update_sop_record(
    session: AsyncSession, record_id: UUID, payload: dict[str, Any],
) -> None:
    r = await session.get(SopTrainingRecord, record_id)
    if not r or r.is_deleted:
        raise HTTPException(404, "记录不存在")
    if "file_name" in payload and not str(payload.get("file_name") or "").strip():
        raise HTTPException(400, "请填写文件名称")
    # 合并登记：带 files 时重算展示串（file_name/file_no 存「；」连接）
    if "files" in payload:
        files = _normalize_files(payload.get("files"))
        if files:
            joined_name, joined_no = _joined_file_fields(files)
            if len(joined_name) > 512:
                raise HTTPException(400, "合并后的文件名称过长，请拆分登记")
            payload["files"] = json.dumps(files, ensure_ascii=False)
            payload["file_name"] = joined_name
            payload["file_no"] = joined_no
        else:
            payload.pop("files")  # 空 files 不清历史数据
    # 变更类型可多选（2026-12-29）：兼容多选数组与「；」连接串，按固定顺序归一化；
    # 空/清空不改历史数据（color 非空列，与旧行为一致）
    if "color" in payload:
        cleaned_color = _clean_change_type(payload.get("color"))
        if cleaned_color is None:
            payload.pop("color")
        else:
            payload["color"] = cleaned_color
    # 列宽校验：非法值直接 400，而不是落库时 PG DataError 500
    if "year" in payload:
        year_val = str(payload["year"]).strip()
        if len(year_val) != 4 or not year_val.isdigit():
            raise HTTPException(400, "年份格式不正确（应为 4 位数字年份）")
        payload["year"] = year_val
    if payload.get("method") and len(str(payload["method"]).strip()) > 4:
        raise HTTPException(400, "培训方式应为 R / T")
    if "assessment_method" in payload:
        assessment = str(payload.get("assessment_method") or "").strip() or None
        if assessment and assessment not in SOP_ASSESSMENT_METHODS:
            raise HTTPException(400, "考核方式应为 阅读并理解 / 问答 / 笔试")
        payload["assessment_method"] = assessment
    # 考核人（2026-12-29）：前端整表回传，空 = 清空该登记的考核人
    if "assessor" in payload:
        payload["assessor"] = _clean_assessor(payload.get("assessor"))
    if "training_purpose" in payload:
        purpose = str(payload.get("training_purpose") or "").strip() or None
        if purpose and len(purpose) > 2000:
            raise HTTPException(400, "培训目的过长（最多 2000 字）")
        payload["training_purpose"] = purpose
    for key in ("year", "training_date", "file_name", "file_no", "files", "effective_date",
                "method", "assessment_method", "complete_time", "trainer", "assessor",
                "trainees", "change_note", "color", "initiator_department", "training_purpose"):
        if key in payload:
            setattr(r, key, payload[key])
    # 二级转训日期下限的反向守卫（review 7）：一级培训日期（课时/完成时间优先、回落培训日期）
    # 变晚后，已有场次的转训日期可能早于新的一级日期——与安排场次同一口径拦下，不让下限被绕过
    if "training_date" in payload or "complete_time" in payload:
        new_level1 = _record_level1_date(r)
        if new_level1 is not None:
            early = list((await session.execute(
                select(SopTrainingEntry).where(
                    SopTrainingEntry.is_deleted == False,  # noqa: E712
                    SopTrainingEntry.record_id == str(record_id),
                    SopTrainingEntry.training_date < new_level1,
                )
            )).scalars().all())
            if early:
                raise HTTPException(
                    400,
                    f"一级培训日期改为 {new_level1.isoformat()} 后，已有 {len(early)} 个二级场次早于它："
                    "请先调整这些场次的转训日期，再修改一级培训日期",
                )
    # status 由提交/生成材料流程控制，不允许客户端直接改写
    added_departments: list[str] = []
    if "involved_departments" in payload:
        old_departments = set(_json_loads(r.involved_departments))
        involved = list(dict.fromkeys(
            str(d).strip() for d in _json_loads(payload["involved_departments"]) if str(d).strip()
        ))
        r.involved_departments = json.dumps(involved, ensure_ascii=False)
        # 已提交记录新增了部门 → 新部门的培训管理员需要补发通知
        if r.status == "已提交":
            added_departments = [d for d in involved if d not in old_departments]
    await session.commit()
    # 已提交的记录编辑后同步二级表；草稿不生成二级表
    if r.status == "已提交":
        await _sync_entries(session, r)
        await session.commit()
        if added_departments:
            notified = await _notify_training_admins(session, r, added_departments)
            if notified:
                logger.info(
                    "登记记录 %s 新增部门 %s 已补发通知: %s",
                    r.id, added_departments, notified,
                )


async def delete_sop_record(
    session: AsyncSession, record_id: UUID,
) -> None:
    r = await session.get(SopTrainingRecord, record_id)
    if not r or r.is_deleted:
        raise HTTPException(404, "记录不存在")
    r.is_deleted = True
    entries = (await session.execute(
        select(SopTrainingEntry).where(
            SopTrainingEntry.is_deleted == False,  # noqa: E712
            SopTrainingEntry.record_id == str(record_id),
        )
    )).scalars().all()
    for e in entries:
        if e.status != "已生成":
            e.is_deleted = True
    await session.commit()


async def export_sop_records(
    session: AsyncSession, year: str | None,
) -> tuple[BytesIO, str]:
    """导出对齐 010版 登记表版式的 Excel（含颜色标注：黄=新增/灰=撤销/红=修改；
    变更类型多选的行按存储顺序取第一个类型填色）。"""
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill

    stmt = select(SopTrainingRecord).where(SopTrainingRecord.is_deleted == False)  # noqa: E712
    if year:
        stmt = stmt.where(SopTrainingRecord.year == year)
    rows = (await session.execute(
        stmt.order_by(SopTrainingRecord.year, SopTrainingRecord.training_date, SopTrainingRecord.created_at)
    )).scalars().all()

    wb = Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = f"{year}年" if year else "登记表"
    headers = ["培训日期", "文件名称", "文件编号", "生效日期", "培训方式\n（R/T）",
               "R：培训完成时间\nT：培训课时", "培训师", "培训对象", "培训涉及部门", "变更内容"]
    ws.append(headers)
    for cell in ws[1]:
        cell.font = Font(bold=True)
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)

    fills = {
        "新增": PatternFill("solid", fgColor="FFF2CC"),
        "撤销": PatternFill("solid", fgColor="D9D9D9"),
        "修改": PatternFill("solid", fgColor="FFC7CE"),
    }

    def _fmt_dot(v: str | None) -> str:
        if not v:
            return ""
        return v.replace("-", ".")

    for r in rows:
        depts = "/".join(_json_loads(r.involved_departments))
        train_date = _fmt_dot(r.training_date)
        # 培训日期显示为月.日（如 01.05）；生效日期显示为 年.月.日
        if len(train_date) >= 8:
            train_date = train_date[5:]
        ws.append([
            train_date, r.file_name or "", r.file_no or "",
            _fmt_dot(r.effective_date), r.method or "", r.complete_time or "",
            r.trainer or "", r.trainees or "", depts, r.change_note or "",
        ])
        # 变更类型可多选：导出无文字列、一行只能填一种色，按存储顺序取第一个
        # （存储已按 新增→修改→撤销 归一化，第一个即最高优先级）
        color_parts = [p for p in (r.color or "").split("；") if p]
        fill = fills.get(color_parts[0]) if color_parts else None
        if fill:
            for cell in ws[ws.max_row]:
                cell.fill = fill
    for col, width in zip("ABCDEFGHIJ", (12, 44, 20, 12, 10, 22, 10, 30, 32, 30)):
        ws.column_dimensions[col].width = width
    buf = BytesIO()
    wb.save(buf)
    buf.seek(0)
    filename = f"培训文件登记表_{year}年.xlsx" if year else f"培训文件登记表_{date.today().year}年.xlsx"
    return buf, filename


# ─── 各部二级表 ───


async def _records_by_ids(session: AsyncSession, ids: list[str]) -> dict[str, SopTrainingRecord]:
    try:
        uuids = [UUID(i) for i in ids]
    except ValueError:
        return {}
    rows = (await session.execute(
        select(SopTrainingRecord).where(
            SopTrainingRecord.id.in_(uuids),
            SopTrainingRecord.is_deleted == False,  # noqa: E712
        )
    )).scalars().all()
    return {str(r.id): r for r in rows}


def _entry_dict(
    e: SopTrainingEntry, record_map: dict[str, SopTrainingRecord],
    visible: frozenset[str] | None = None,
) -> dict[str, Any]:
    rec = record_map.get(e.record_id or "")
    level1_date = _record_level1_date(rec)
    personnel = _json_loads(e.personnel)
    manual = e.manual_personnel if isinstance(e.manual_personnel, list) else []
    if visible is not None:
        # 品种限定下屏蔽「对方」的人（2026-12-21 口径）：记录（部门级转训内容）照常可见，
        # 快照只留可见工号，人数按屏蔽后的算；培训师列不屏蔽
        personnel = mask_person_rows(personnel, visible)
        manual = mask_person_rows(manual, visible)
    return {
        "id": str(e.id),
        "record_id": e.record_id,
        "department": e.department,
        "session_name": e.session_name,
        "file_name": rec.file_name if rec else None,
        "file_no": rec.file_no if rec else None,
        # 培训方式（2026-12-29 场次可自选）生效值：条目自己选的优先，空跟随登记记录（一级）。
        # 列表/材料/台账消费的都是这个生效值，展示侧零改动即正确
        "method": e.method or (rec.method if rec else None),
        # 条目自选的培训方式（null=跟随一级）：分场次弹窗回显/提交用
        "own_method": e.method,
        # 登记记录（一级）的培训方式：「跟随一级」的基准，别拿生效值当基准
        "record_method": rec.method if rec else None,
        # 登记记录的「课时/完成时间」原串（2026-12-23 培训时间规则）：T 场次选开始时间后
        # 前端按它的时长自动算结束时间；条目自己的 complete_time 是该部门的完成时间/课时，两者不同
        "record_complete_time": rec.complete_time if rec else None,
        # 登记记录的一级培训日期（2026-12-25 二级转训日期下限）：课时/完成时间日期优先，
        # 回落登记表「培训日期」；安排场次的日期不能早于它（对齐厂级二级）
        "record_level1_date": level1_date.isoformat() if level1_date else None,
        "trainer": e.trainer,
        "status": e.status,
        "complete_time": e.complete_time,
        "training_date": e.training_date.isoformat() if e.training_date else None,
        # 2026-12-23 培训时间规则：T（面授）场次的钟点（R（自学）不用；材料实施日期带上时段）
        "time_start": e.time_start,
        "time_end": e.time_end,
        "classification": e.classification,
        # 单独点选的人员快照（2026-12-18）：场次弹窗回显用；空=没手动选人（JSON 列，读出即列表）
        "manual_personnel": manual,
        "personnel": personnel,
        "personnel_count": len(personnel),
        # 「满分设置」：这条的问答记录表上恒满分的人
        "full_score_names": e.full_score_names or [],
        # 自己选的考核题目（12-17 选题赋分）：null=按编号从题库自动带出
        "questions": e.questions if e.questions is not None else None,
        "generated_by": e.generated_by,
        "generated_at": str(e.generated_at) if e.generated_at else None,
        "ledgers_written_at": str(e.ledgers_written_at) if e.ledgers_written_at else None,
        "created_at": str(e.created_at),
        "updated_at": str(e.updated_at),
    }


async def list_sop_entries(
    session: AsyncSession, hr_scope: HrAccessContext,
    record_id: str | None, department: str | None, status: str | None,
) -> list[dict[str, Any]]:
    """SOP培训二级表列表（登记记录/部门/状态筛选，按数据范围过滤）。"""
    stmt = select(SopTrainingEntry).where(SopTrainingEntry.is_deleted == False)  # noqa: E712
    if hr_scope.is_unrestricted:
        if department:
            stmt = stmt.where(SopTrainingEntry.department == department)
    else:
        scoped = hr_scope.scoped_departments
        if not scoped:
            return []
        stmt = stmt.where(SopTrainingEntry.department.in_(scoped))
        if department:
            if department not in scoped:
                raise HTTPException(403, "无权查看该部门二级表")
            stmt = stmt.where(SopTrainingEntry.department == department)
    if record_id:
        stmt = stmt.where(SopTrainingEntry.record_id == record_id)
    if status:
        stmt = stmt.where(SopTrainingEntry.status == status)
    rows = (await session.execute(stmt.order_by(SopTrainingEntry.created_at.desc()))).scalars().all()
    # 登记认领整行过滤（2026-12-24 口径）：其他受限管理员认领的条目不出列表——列表页/
    # 二级表/「安排场次」弹窗的铺行全走这里，与人员行屏蔽（_entry_dict）配合
    rows = await records_claim_visible(session, hr_scope, rows)
    record_ids = list({e.record_id for e in rows if e.record_id})
    record_map = await _records_by_ids(session, record_ids)
    return [
        _entry_dict(e, record_map, visible=hr_scope.visible_employee_numbers) for e in rows
    ]


def _clean_classification(raw: Any) -> str | None:
    """分类名规整：单个 ≤64 字、合计 ≤256 字、去重，「；」连接；空 = None。

    raw 兼容两种形态：update_sop_entry 的「；」连接串，sync_sop_entry_sessions 的列表。
    """
    if isinstance(raw, (list, tuple)):
        parts = [str(p or "").strip() for p in raw]
    else:
        parts = [p.strip() for p in str(raw or "").split("；")]
    parts = [p for p in parts if p]
    if any(len(p) > 64 for p in parts):
        raise HTTPException(400, "单个分类名称过长（最多 64 字）")
    joined = "；".join(dict.fromkeys(parts))
    if len(joined) > 256:
        raise HTTPException(400, "分类名称过长（多选合计最多 256 字）")
    return joined or None


def _clean_manual_employee_numbers(raw: Any) -> list[str]:
    """单独点选的工号列表规整（2026-12-18）：只收非空字符串，去重保序，上限 1000。

    raw 兼容字符串形态（「工号；工号」）与列表；非法类型直接 400。
    """
    if raw is None:
        return []
    if isinstance(raw, str):
        parts = [p.strip() for p in raw.split("；")]
    elif isinstance(raw, (list, tuple)):
        parts = [str(p or "").strip() for p in raw]
    else:
        raise HTTPException(400, "manual_employee_numbers 需为工号列表")
    cleaned = list(dict.fromkeys(p for p in parts if p))
    if len(cleaned) > 1000:
        raise HTTPException(400, "单独点选人数过多（上限 1000）")
    return cleaned


def _parse_entry_training_date(value: Any) -> date | None:
    """条目转训日期解析：空 = None；非法格式 400。"""
    raw = str(value or "").strip()
    if not raw:
        return None
    try:
        return date.fromisoformat(raw)
    except ValueError:
        raise HTTPException(400, "转训日期格式不正确") from None


# 登记的「课时/完成时间」存串格式（与前端 SopRecordFormModal 的 COMPLETE_RE 一致）：
# T（面授）= YYYY.MM.DD(HH:mm-HH:mm)；R（自学）= YYYY.MM.DD。存量可能有手填的自由文本，
# 认不出来的原样留过、不吞（返回 None 走回落）。
_COMPLETE_TIME_RE = re.compile(
    r"^\s*(\d{4})[.\-/](\d{1,2})[.\-/](\d{1,2})"
    r"(?:\s*[（(]\s*(\d{1,2}):(\d{2})\s*[-–—]\s*(\d{1,2}):(\d{2})\s*[）)])?\s*$"
)


def _parse_complete_time(value: str | None) -> tuple[date | None, str | None, str | None]:
    """解析登记的「课时/完成时间」串 → (日期, 开始 HH:mm, 结束 HH:mm)。

    2026-12-23 用户拍板：总表材料的培训时间优先取这里（T=课时日期+时段、R=完成时间日期），
    没填回落登记表「培训日期」、再回落当天。认不出的存量自由文本返回 (None, None, None)。
    """
    if not value or not str(value).strip():
        return None, None, None
    m = _COMPLETE_TIME_RE.match(str(value))
    if not m:
        return None, None, None
    try:
        parsed_date = date(int(m[1]), int(m[2]), int(m[3]))
    except ValueError:
        return None, None, None
    if m[4]:
        start = f"{int(m[4]):02d}:{m[5]}"
        end = f"{int(m[6]):02d}:{m[7]}"
        return parsed_date, start, end
    return parsed_date, None, None


def _parse_record_training_date(value: str | None, year: str | None) -> date | None:
    """登记表「培训日期」列解析：新表单存 YYYY-MM-DD，存量有「01.05」两位月日（按登记年份补全）。"""
    raw = str(value or "").strip()
    if not raw:
        return None
    try:
        return date.fromisoformat(raw)
    except ValueError:
        pass
    m = re.match(r"^(\d{1,2})[.\-/](\d{1,2})$", raw)
    if not m:
        return None
    try:
        year_value = int(str(year or "")[:4]) if str(year or "").strip() else date.today().year
        return date(year_value, int(m[1]), int(m[2]))
    except ValueError:
        return None


def _record_level1_date(rec: SopTrainingRecord | None) -> date | None:
    """登记记录的一级培训日期（2026-12-25 二级转训日期下限）：课时/完成时间里的日期优先，
    没填回落登记表「培训日期」。与生成总表材料的培训时间同一份口径。"""
    if rec is None:
        return None
    return (
        _parse_complete_time(rec.complete_time)[0]
        or _parse_record_training_date(rec.training_date, rec.year)
    )


async def update_sop_entry(
    session: AsyncSession, hr_scope: HrAccessContext, entry_id: UUID, payload: dict[str, Any],
) -> None:
    e = await session.get(SopTrainingEntry, entry_id)
    if not e or e.is_deleted:
        raise HTTPException(404, "记录不存在")
    _ensure_entry_in_scope(hr_scope, e)
    await _ensure_entry_session_visible(session, hr_scope, e)
    # 认领判定基线（2026-12-24）：单条编辑同样在「空壳 → 有内容」的首次保存时认领
    was_placeholder = e.created_by is None and _entry_is_placeholder(e)
    # 分类可多选，前端以「；」连接存储；单个名称 ≤64 字，合计 ≤256 字
    if "classification" in payload:
        payload["classification"] = _clean_classification(payload.get("classification"))
    # 培训方式按场次自选（2026-12-29）：R/T 覆盖一级，空=跟随一级；与分场次整批保存同口径
    if "method" in payload:
        payload["method"] = _clean_entry_method(payload.get("method"))
    if "training_date" in payload:
        payload["training_date"] = _parse_entry_training_date(payload.get("training_date"))
        # 二级转训日期不能早于一级培训日期（2026-12-25 对齐厂级二级，同分场次安排口径）
        if payload["training_date"] is not None:
            rec = await session.get(SopTrainingRecord, UUID(str(e.record_id))) if e.record_id else None
            level1_date = _record_level1_date(rec)
            if level1_date is None:
                raise HTTPException(
                    400, "登记表还没填培训日期/完成时间：先在登记表上填一级培训日期，才能安排二级转训日期",
                )
            if payload["training_date"] < level1_date:
                raise HTTPException(
                    400, f"二级转训日期不能早于一级培训日期（{level1_date.isoformat()}）",
                )
    if "session_name" in payload:
        payload["session_name"] = await _ensure_entry_session_available(
            session, e.record_id, e.department, payload.get("session_name"), exclude_entry_id=e.id,
        )
    for key in ("classification", "trainer", "complete_time", "training_date", "session_name", "method"):
        if key in payload:
            setattr(e, key, payload[key])
    if "personnel" in payload:
        cleaned = payload["personnel"] if isinstance(payload["personnel"], list) else []
        # 品种限定下的保存不能覆盖对方品种的人（2026-12-21 口径，与分场次保存同口径）
        if hr_scope.visible_employee_numbers is not None:
            existing = _json_loads(e.personnel)
            if existing:
                pool = {
                    r["employee_number"]
                    for r in await _department_roster(session, hr_scope, e.department)
                }
                cleaned = [
                    *cleaned,
                    *preserve_invisible_rows(
                        existing,
                        {
                            str(p.get("employee_number") or "").strip()
                            for p in cleaned if isinstance(p, dict)
                        },
                        hr_scope.visible_employee_numbers,
                        valid_numbers=pool,
                    ),
                ]
        e.personnel = json.dumps(cleaned, ensure_ascii=False)
    if "manual_personnel" in payload:
        raw = payload["manual_personnel"]
        if raw is not None and not isinstance(raw, list):
            raise HTTPException(400, "manual_personnel 需为人员列表或 null")
        cleaned = list(raw or [])
        # 品种限定下的保存不能覆盖对方品种的点选（2026-12-21 口径）
        if hr_scope.visible_employee_numbers is not None:
            existing = (
                e.manual_personnel if isinstance(e.manual_personnel, list) else []
            )
            if existing:
                pool = {
                    r["employee_number"]
                    for r in await _department_roster(session, hr_scope, e.department)
                }
                cleaned = [
                    *cleaned,
                    *preserve_invisible_rows(
                        existing,
                        {str(p.get("employee_number") or "").strip() for p in cleaned},
                        hr_scope.visible_employee_numbers,
                        valid_numbers=pool,
                    ),
                ]
        e.manual_personnel = cleaned or None
    # 空壳 → 有内容的首次保存即认领（2026-12-24 口径，与分场次整批保存同一写法）：
    # 受限管理员登记的归自己；全量账号登记的恒公共；编辑公共已登记条目不夺归属
    if was_placeholder and not _entry_is_placeholder(e):
        e.created_by = claim_new_session(hr_scope)
    await session.commit()


def _clean_entry_session_name(value: Any) -> str | None:
    """场次名称规整：去首尾空格，空串归一成 None（=默认条目），限长 64。"""
    cleaned = str(value or "").strip()
    return cleaned[:64] or None


async def _ensure_entry_session_available(
    session: AsyncSession,
    record_id: str | None,
    department: str,
    session_name: Any,
    exclude_entry_id: Any = None,
) -> str | None:
    """同登记同部门场次名唯一性：至多一条空场次名（默认条目），具名场次不重名。返回规整后的名称。"""
    name = _clean_entry_session_name(session_name)
    stmt = select(SopTrainingEntry).where(
        SopTrainingEntry.is_deleted == False,  # noqa: E712
        SopTrainingEntry.department == department,
    )
    if record_id:
        stmt = stmt.where(SopTrainingEntry.record_id == record_id)
    else:
        stmt = stmt.where(SopTrainingEntry.record_id.is_(None))
    siblings = (await session.execute(stmt)).scalars().all()
    for other in siblings:
        if exclude_entry_id is not None and str(other.id) == str(exclude_entry_id):
            continue
        if other.session_name == name:
            label = name or "默认条目（空场次名）"
            raise HTTPException(400, f"「{department}」已有{label}，换一个场次名称")
    return name


async def set_sop_entry_questions(
    session: AsyncSession,
    hr_scope: HrAccessContext,
    entry_id: UUID,
    questions: list[dict[str, Any]] | None,
) -> dict[str, Any]:
    """二级表条目的考核题目按条目存（12-17 选题赋分）：null=回到按登记记录编号自动带出，
    列表=存这套（空列表=明确清空，不出考核材料）。题目与分值在生成材料弹窗的选题里赋好。"""
    entry = (await session.execute(
        select(SopTrainingEntry).where(
            SopTrainingEntry.id == entry_id, SopTrainingEntry.is_deleted.is_(False),
        )
    )).scalar_one_or_none()
    if entry is None:
        raise HTTPException(404, "场次条目不存在或已删除")
    if not hr_scope.is_unrestricted:
        scoped = hr_scope.scoped_departments
        if not scoped or entry.department not in scoped:
            raise HTTPException(403, f"数据范围限制：仅可操作授权部门（{entry.department}）")
    # 登记认领（2026-12-24）：其他管理员认领的条目不存题——部门过了但场次是别人登记的同样碰不得
    await _ensure_entry_session_visible(session, hr_scope, entry)
    if questions is not None:
        from app.modules.hr.service.assessment_questions import normalize_questions

        entry.questions = normalize_questions(questions)
    else:
        entry.questions = None
    await session.flush()
    # UPDATE 后 updated_at 不回填，按规矩重新查一次再返回
    refreshed = (await session.execute(
        select(SopTrainingEntry).where(SopTrainingEntry.id == entry_id)
    )).scalar_one()
    record_map = await _records_by_ids(session, [refreshed.record_id] if refreshed.record_id else [])
    return _entry_dict(refreshed, record_map, visible=hr_scope.visible_employee_numbers)


async def set_sop_record_questions(
    session: AsyncSession,
    hr_scope: HrAccessContext,
    record_id: UUID,
    questions: list[dict[str, Any]] | None,
) -> dict[str, Any]:
    """登记表的考核题目快照（12-17 生成材料选题赋分）：null=恢复按文件编号从题库自动带出，
    列表=存这套（空列表=明确清空，不出考核材料）。二级表条目的材料与台账按记录口径取题，
    记录存了快照就跟随快照。"""
    record = (await session.execute(
        select(SopTrainingRecord).where(
            SopTrainingRecord.id == record_id, SopTrainingRecord.is_deleted.is_(False),
        )
    )).scalar_one_or_none()
    if record is None:
        raise HTTPException(404, "登记记录不存在或已删除")
    if questions is not None:
        from app.modules.hr.service.assessment_questions import normalize_questions

        record.assessment_questions = normalize_questions(questions)
    else:
        record.assessment_questions = None
    await session.flush()
    # UPDATE 后 updated_at 不回填，按规矩重新查一次再返回
    refreshed = (await session.execute(
        select(SopTrainingRecord).where(SopTrainingRecord.id == record_id)
    )).scalar_one()
    return _record_dict(refreshed, hr_scope)


async def _soft_delete_entry_ledger_rows(
    session: AsyncSession, e: SopTrainingEntry,
    only_numbers: frozenset[str] | set[str] | None = None,
    keep_numbers: set[str] | None = None,
) -> int:
    """软删该条目写进台账的全部活跃行（source_type='sop_training' 且 source_id=条目id）。

    删场次与「重写台账=全量覆盖」（2026-12-25 用户「做错可纠」）共用：条目删了/名单改了，
    它上一次写的那批行跟着走，别让台账里留着对不上场次的旧记录。只动本条目写的行，
    其他来源（手动/通知/厂级）的同主题行不碰。

    only_numbers（品种收窄账号传可见工号集）：只删这些人写的行，对方品种的行原样保留
    （2026-12-21 口径「不可改动别人的信息」）；None（全量账号）= 全删。
    keep_numbers（重写台账时传）：这些工号的行原样保留——只在名单里、只因当前病假/产假
    被 _on_duty_trainees 过滤掉的人，重写不应把人家已经写过的培训记录删掉（review 1）。"""
    conditions = [
        TrainingLedger.source_type == "sop_training",
        TrainingLedger.source_id == str(e.id),
        TrainingLedger.is_deleted.is_(False),
    ]
    if only_numbers is not None:
        if not only_numbers:
            return 0
        conditions.append(TrainingLedger.employee_number.in_(only_numbers))
    if keep_numbers:
        conditions.append(TrainingLedger.employee_number.notin_(keep_numbers))
    rows = list((await session.execute(
        select(TrainingLedger).where(*conditions)
    )).scalars().all())
    for row in rows:
        row.is_deleted = True
    await session.flush()
    return len(rows)


async def delete_sop_entry(session: AsyncSession, hr_scope: HrAccessContext, entry_id: UUID) -> None:
    """删除（软删）场次条目。2026-12-25 用户「做错可纠」：已生成/已写台账的也能删——
    该场次写进台账的行连带软删（台账 source_id 指着条目），别让台账里那批人对不上场次。"""
    e = await session.get(SopTrainingEntry, entry_id)
    if not e or e.is_deleted:
        raise HTTPException(404, "记录不存在")
    _ensure_entry_in_scope(hr_scope, e)
    # 登记认领（2026-12-24）：其他管理员认领的场次删不得——看不见但数据要保住
    await _ensure_entry_session_visible(session, hr_scope, e)
    e.is_deleted = True
    # 品种收窄账号只清自己可见工号的台账行（review 2）：看不见品种的人写过的台账原样保留
    await _soft_delete_entry_ledger_rows(
        session, e, only_numbers=hr_scope.visible_employee_numbers,
    )
    await session.commit()


_ENTRY_BATCH_NUMERALS = ["一", "二", "三", "四", "五", "六", "七", "八", "九", "十",
                         "十一", "十二", "十三", "十四", "十五", "十六", "十七", "十八", "十九", "二十"]


def _auto_entry_session_names(rows: list[dict[str, Any]], taken: set[str] | None = None) -> None:
    """多场时自动补场次名（同厂级分场次口径）：最多留第一条空场次名（默认条目），
    其余空名按「第一批/第二批…」顺延补名（跳过已被占用的名字）。
    「不同日期自动对应不同场次」——弹窗不填场次名，名字只用于展示与导出。
    taken：已被占用的名字（2026-12-22：含看不见的对方品种存活条目——互相看不见但
    同登记+部门内场次名不让共存，自动编号要让位）。"""
    if len(rows) <= 1:
        return
    used = {n for n in (_clean_entry_session_name(r.get("session_name")) for r in rows) if n}
    used |= {n for n in (taken or ()) if n}
    first_empty_kept = False
    auto_i = 0
    for row in rows:
        if _clean_entry_session_name(row.get("session_name")):
            continue
        if not first_empty_kept:
            first_empty_kept = True  # 第一条空名保持默认条目（存量条目就是这个形态）
            continue
        while auto_i < len(_ENTRY_BATCH_NUMERALS) and f"第{_ENTRY_BATCH_NUMERALS[auto_i]}批" in used:
            auto_i += 1
        if auto_i >= len(_ENTRY_BATCH_NUMERALS):
            raise HTTPException(400, "场次太多啦（超过 20 场），请手动给场次命名")
        name = f"第{_ENTRY_BATCH_NUMERALS[auto_i]}批"
        auto_i += 1
        used.add(name)
        row["session_name"] = name


async def _department_roster(
    session: AsyncSession, hr_scope: HrAccessContext, department: str,
) -> list[dict[str, str]]:
    """部门「全量人员」池（不按品种过滤）：培训名单该部门在册在职在岗人员，
    这条授权里指定的人员算这个部门的成员，一并带上。"""
    dept_sql, dept_params = hr_scope.department_member_sql(department)
    rows = (
        await session.execute(text(
            "SELECT employee_number, name FROM hr.training_roster_profiles "
            f"WHERE {dept_sql} AND is_deleted = false AND {attendee_sql()} "
            "ORDER BY employee_number"
        ), dept_params)
    ).fetchall()
    out: list[dict[str, str]] = []
    for number, name in rows:
        number = str(number or "").strip()
        if not number:
            continue
        out.append({"employee_number": number, "name": str(name or "").strip()})
    return out


async def _department_all_personnel(
    session: AsyncSession, hr_scope: HrAccessContext, department: str,
) -> list[dict[str, str]]:
    """部门「全量人员」（品种限定下只取可见工号）：取人环节的收窄口径，见 _department_roster。"""
    visible = hr_scope.visible_employee_numbers
    return [
        row for row in await _department_roster(session, hr_scope, department)
        if visible is None or row["employee_number"] in visible
    ]


async def sync_sop_entry_sessions(
    session: AsyncSession, hr_scope: HrAccessContext, record_id: str, payload: dict[str, Any],
) -> dict[str, Any]:
    """分场次安排：同一条登记一个部门的全部场次按「日期 + 标签/单独点人/全量」行式一次性保存（增/改/删）。

    每行一个场次（日期不同即不同场次，场次名留空由服务端自动命名）：带 entry_id=改已有
    条目，不带=新建（状态待生成）；提交列表里没有的已有条目只有「待生成」的能软删，
    已生成的 400 报出条目名。人员三选一（2026-12-18 起标签与单独点人可混合，取并集）：
    - 行有分类标签 = personnel_by_classifications 取人（标签存 classification）；
    - 行有 manual_employee_numbers = 从该部门全量人员（在册在职在岗）里点选的人，名单外的
      工号直接剔除并计数回报（人员可能已离职/调走），快照存 manual_personnel；
    - 两者都有 = 并集去重；两者都空 = 部门全量人员。
    人员都去重后快照写进 personnel（同保存时快照口径，名单后续变化不影响已保存场次）。
    日期存进 training_date，生成材料/写台账默认取它（没填按当天，行为不变）。
    培训方式按场次自选（2026-12-29）：行带 method=R/T 覆盖一级，空=跟随一级（key 缺省
    不动现值）；生成材料/导出取「条目值优先，空回落一级」的生效值。
    返回该部门刷新后的条目列表 + trainees_dropped/trainees_missing。
    """
    department = str(payload.get("department") or "").strip()
    if not department:
        raise HTTPException(400, "请指定培训部门")
    rec = await session.get(SopTrainingRecord, UUID(str(record_id)))
    if not rec or rec.is_deleted:
        raise HTTPException(404, "登记记录不存在")
    # 数据范围：受限用户只能在自己授权部门下安排（与加场/条目编辑同一口径）
    if not hr_scope.is_unrestricted:
        scoped = hr_scope.scoped_departments
        if not scoped or department not in scoped:
            raise HTTPException(403, f"数据范围限制：仅可操作授权部门（{department}）")
    related = list(dict.fromkeys(
        str(d).strip() for d in _json_loads(rec.involved_departments) if str(d).strip()
    ))
    if department not in related:
        raise HTTPException(400, f"「{department}」不在这条登记的涉及部门里，不能安排场次")

    rows_payload = payload.get("sessions") or []
    # 排序保证「哪条删不动先报谁」稳定：无序 SELECT 的返回顺序不保证（共享库上行数一多
    # 就会翻），同一个用例单独跑和合着跑报的条目会不一样
    existing = list(
        (
            await session.execute(
                select(SopTrainingEntry).where(
                    SopTrainingEntry.is_deleted == False,  # noqa: E712
                    SopTrainingEntry.record_id == str(record_id),
                    SopTrainingEntry.department == department,
                ).order_by(SopTrainingEntry.created_at, SopTrainingEntry.id)
            )
        ).scalars().all()
    )
    by_id = {str(e.id): e for e in existing}
    # 登记认领分桶（2026-12-24 口径，取代 12-22 的品种屏蔽，同厂级分场次口径）：其他
    # 受限管理员认领的条目看不见也碰不得——提交不能带它们、乐观锁不比对它们、删除跳过
    # 它们、场次名要给它们让位；公共条目（空壳/全量登记的/存量无归属的）照常可操作
    visible_ids = {
        str(e.id)
        for e in await records_claim_visible(session, hr_scope, existing)
    }
    submitted: dict[str, dict[str, Any]] = {}
    for row in rows_payload:
        if not isinstance(row, dict):
            raise HTTPException(400, "场次行格式不正确")
        entry_id = str(row.get("entry_id") or "").strip()
        if entry_id:
            if entry_id not in by_id:
                raise HTTPException(404, f"场次条目不存在或不属于「{department}」")
            if entry_id not in visible_ids:
                raise HTTPException(403, "该场次由其他培训管理员登记，不能在分场次安排里提交它")
            if entry_id in submitted:
                raise HTTPException(400, "同一条场次条目在列表里出现了两次")
            submitted[entry_id] = row
        entry_date = _parse_entry_training_date(row.get("training_date"))
        # 二级转训日期不能早于一级培训日期（2026-12-25 对齐厂级二级）：一级=登记表课时/完成时间
        # 日期，没填回落登记表「培训日期」；登记表两处都没填时安排场次日期被拦下，先补一级日期
        if entry_date is not None:
            level1_date = _record_level1_date(rec)
            if level1_date is None:
                raise HTTPException(
                    400, "登记表还没填培训日期/完成时间：先在登记表上填一级培训日期，才能安排二级转训日期",
                )
            if entry_date < level1_date:
                raise HTTPException(
                    400, f"二级转训日期不能早于一级培训日期（{level1_date.isoformat()}）",
                )
        _clean_classification(row.get("classification"))
        _clean_manual_employee_numbers(row.get("manual_employee_numbers"))
        # 培训方式按场次自选（2026-12-29）：R/T 或空=跟随一级；key 缺省=不动条目现值（旧客户端兼容）
        if "method" in row:
            _clean_entry_method(row.get("method"))
        # 面授钟点（2026-12-23 培训时间规则）：T（面授）场次可选，结束按登记的课时时长自动算；
        # R（自学）不用钟点——传了也照存，材料按培训方式决定用不用
        try:
            validate_time_pair(
                clean_time_of_day(row.get("time_start"), f"「{department}」场次的面授开始时间"),
                clean_time_of_day(row.get("time_end"), f"「{department}」场次的面授结束时间"),
                f"「{department}」场次的面授",
            )
        except TrainingTimeValueError as exc:
            raise HTTPException(400, str(exc)) from exc

    # 删除：不在提交列表里的条目。2026-12-25 用户「做错可纠」：已生成/已写台账的场次也能删——
    # 该场次写进台账的行连带软删（台账 source_id 指着条目，留着就对不上场次）。
    # 整批替换的「列表外即删」只作用于自己看得见的条目——对方品种的条目看不见也删不得，
    # 原样保留（2026-12-22：一次保存绝不能把别人的登记清掉）。
    deletable: list[SopTrainingEntry] = []
    for e in existing:
        if str(e.id) in submitted or str(e.id) not in visible_ids:
            continue
        deletable.append(e)
    deleted_ids = {str(e.id) for e in deletable}

    # 场次名同登记+部门内唯一：新建/改名行不能撞上存活的兄弟条目——含其他管理员的存活
    # 条目（互相看不见但同名不让共存）；本次要删的会被清掉、不构成冲突
    survivor_names: dict[str, str | None] = {
        str(e.id): _clean_entry_session_name(e.session_name)
        for e in existing
        if str(e.id) not in deleted_ids
    }

    # 自动命名（多场时给空名行补「第一批…」），再做提交列表内的场次名唯一性校验。
    # 自动编号要让位给看不见的存活条目的名字——两个管理员各自补「第一批」会撞名
    _auto_entry_session_names(rows_payload, taken={
        name for rid, name in survivor_names.items() if rid not in submitted and name
    })
    seen_names: dict[str | None, str] = {}
    for row in rows_payload:
        name = _clean_entry_session_name(row.get("session_name"))
        label = name or "默认条目（空场次名）"
        if name in seen_names:
            raise HTTPException(400, f"「{department}」的场次名称「{label}」在列表里重复了，换一个")
        seen_names[name] = label

    # 撞上存活条目的占名给明确提示（撞的多半是其他管理员的场次——看不见但名字不让共存）。
    # 占名按提交后的视图算：改名行会释放旧名，同批的新增行可以复用
    names_after: dict[str, str | None] = {
        rid: name for rid, name in survivor_names.items() if rid not in submitted
    }
    for row in rows_payload:
        if row.get("entry_id"):
            names_after[str(row["entry_id"])] = _clean_entry_session_name(row.get("session_name"))
    for row in rows_payload:
        name = _clean_entry_session_name(row.get("session_name"))
        own_id = str(row.get("entry_id") or "").strip() or None
        for rid, other_name in names_after.items():
            if rid == own_id or other_name != name:
                continue
            label = name or "默认条目（空场次名）"
            if rid in visible_ids:
                raise HTTPException(400, f"「{department}」已有{label}，换一个场次名称")
            raise HTTPException(
                400,
                f"「{department}」已有{label}——可能是其他培训管理员登记的同名场次"
                "（登记记录互相独立），请给您的场次换个名称",
            )

    # 乐观锁（review 5）：弹窗打开后该部门条目被改过（含别人新加的一条）就拒绝。
    # 只比对看得见的条目：前端 opened_at 基线只从可见条目算，其他管理员的保存
    # 不该把自己误判成「他处变更」
    opened_at = payload.get("opened_at")
    if opened_at:
        opened_dt = datetime.fromisoformat(str(opened_at))
        for e in existing:
            if str(e.id) not in visible_ids:
                continue
            if e.updated_at is not None and e.updated_at > opened_dt:
                raise HTTPException(
                    400, "分场次安排已在他处变更（有条目被新增或修改），请关闭弹窗重新打开后再保存"
                )

    trainees_dropped = 0
    trainees_missing = 0
    # 部门全量人员池（标签都空的全量行、手动点选的解析都要用它）：第一次用到时取一次
    dept_pool: list[dict[str, str]] | None = None

    async def _pool() -> list[dict[str, str]]:
        nonlocal dept_pool
        if dept_pool is None:
            dept_pool = await _department_all_personnel(session, hr_scope, department)
        return dept_pool

    for row in rows_payload:
        name = _clean_entry_session_name(row.get("session_name"))
        classification = _clean_classification(row.get("classification"))
        manual_numbers = _clean_manual_employee_numbers(row.get("manual_employee_numbers"))
        training_date = _parse_entry_training_date(row.get("training_date"))
        entry = by_id[str(row.get("entry_id"))] if row.get("entry_id") else None
        # 认领判定基线（2026-12-24）：已有条目是不是还没登记过的空壳——在套用本次改动前取
        was_placeholder = (
            entry is not None and entry.created_by is None and _entry_is_placeholder(entry)
        )
        # 2026-12-25 用户「做错可纠」：已生成/已写台账的条目也开放修改（场次名/日期/钟点/人员），
        # 重写台账时旧台账行按条目全量覆盖（_write_entry_ledger_rows 先清后写），不再锁字段。
        if entry is None:
            entry = SopTrainingEntry(
                record_id=str(record_id),
                department=department,
                session_name=name,
                # 弹窗里新增的场次是操作人主动发起的（2026-12-24 认领口径）：受限管理员
                # 登记的归自己、其他管理员不可见；全量账号登记的恒公共（claim_new_session）
                created_by=claim_new_session(hr_scope),
            )
            session.add(entry)
        else:
            entry.session_name = name
        entry.training_date = training_date
        # 面授钟点（2026-12-23）：空串=清除；R（自学）不参与、纯存字段
        entry.time_start = str(row.get("time_start") or "") or None
        entry.time_end = str(row.get("time_end") or "") or None
        # 培训方式按场次自选（2026-12-29）：R/T 覆盖一级，空=跟随一级（清除自选）；
        # key 缺省不动现值（旧客户端兼容）。钟点沿用「传了也照存」口径——R 场次的旧钟点
        # 留着不删，改回 T 时还在
        if "method" in row:
            entry.method = _clean_entry_method(row.get("method"))
        tags = [t for t in str(classification or "").split("；") if t]
        stored_tags = [t for t in str(entry.classification or "").split("；") if t]
        current_creator = hr_scope.user.name or hr_scope.user.employee_no or ""
        # 单独点选（2026-12-18）：从该部门全量人员池里解析姓名；池里没有的工号
        # （离职/调走/不在本部门）剔除并计数回报，不与标签口径串
        manual_people: list[dict[str, str]] = []
        if manual_numbers:
            by_number = {p["employee_number"]: p["name"] for p in await _pool()}
            for number in manual_numbers:
                name = by_number.get(number)
                if name:
                    manual_people.append({"employee_number": number, "name": name})
                else:
                    trainees_missing += 1
        if stored_tags and tags != stored_tags:
            # 跨账号改标签拦截（2026-12-22）：原标签不是当前账号创建的不能改（含取消勾选落全量）
            # （分类按创建人隔离；存量行没记 creator 时按「原标签在当前账号拉不到人」兜底判）
            foreign = (
                entry.classification_creator is not None
                and entry.classification_creator != current_creator
            )
            if not foreign and entry.classification_creator is None:
                resolved_stored = await classification_people.personnel_by_classifications(
                    session, hr_scope, stored_tags
                )
                foreign = not resolved_stored
            if foreign:
                raise HTTPException(
                    400,
                    f"该场次原标签「{'、'.join(stored_tags)}」由其他账号创建（分类按创建人隔离），"
                    "当前账号不能修改：请用创建该标签的账号操作，或新增场次重新安排",
                )
        if tags:
            if stored_tags:
                # 标签未改动（2026-12-22）：保留原标签快照不重新解析——跨账号同名标签
                # 不会悄悄把名单替换成当前账号标签的人；单独点选仍按本次提交重算
                stored_manual = (
                    entry.manual_personnel if isinstance(entry.manual_personnel, list) else []
                )
                manual_stored_numbers = {
                    str(p.get("employee_number") or "").strip() for p in stored_manual
                }
                tag_people = [
                    p for p in _json_loads(entry.personnel)
                    if isinstance(p, dict)
                    and str(p.get("employee_number") or "").strip() not in manual_stored_numbers
                ]
                people = list(tag_people)
                entry.classification = classification  # 与存储值相同
            else:
                # 新行：按标签正常解析并记下解析账号
                people = await classification_people.personnel_by_classifications(
                    session, hr_scope, tags
                )
                entry.classification = classification
                entry.classification_creator = current_creator
        else:
            people = []
            entry.classification = None
            entry.classification_creator = None
        # 按「请求里有没有选人」分支（2026-12-21 评审修复）：单独点了人但工号全都没解析出来时，
        # 不能静默落成全部门人员——报 400 让管理员知道点选没生效
        if tags or manual_numbers:
            people = [*people, *manual_people]
            if not people:
                raise HTTPException(
                    400,
                    f"该场次点选的 {len(manual_numbers or [])} 个工号都不在部门在岗人员池里"
                    "（已离职/调走或不在本部门），未保存任何人员",
                )
        else:
            # 标签和单独点选都没有 = 全量人员：该部门在册在职在岗（品种限定下只取可见工号）
            people = await _pool()
        seen: set[str] = set()
        cleaned: list[dict[str, str]] = []
        for p in people:
            number = str(p.get("employee_number") or "").strip()
            if not number or number in seen:
                trainees_dropped += 1
                continue
            seen.add(number)
            cleaned.append({
                "employee_number": number,
                "name": str(p.get("name") or "").strip(),
            })
        # 品种限定下的保存不能覆盖对方品种的人（2026-12-21 口径）：已有快照里、
        # 编辑器不可见且仍在部门有效池里的人原样保留（离职/调走的不受限保存本来也会剔除）
        if hr_scope.visible_employee_numbers is not None:
            existing_manual = (
                entry.manual_personnel if isinstance(entry.manual_personnel, list) else []
            )
            existing_personnel = _json_loads(entry.personnel)
            if existing_manual or existing_personnel:
                pool = {
                    r["employee_number"]
                    for r in await _department_roster(session, hr_scope, department)
                }
                manual_people = [
                    *manual_people,
                    *preserve_invisible_rows(
                        existing_manual,
                        {p["employee_number"] for p in manual_people},
                        hr_scope.visible_employee_numbers,
                        valid_numbers=pool,
                    ),
                ]
                cleaned = [
                    *cleaned,
                    *preserve_invisible_rows(
                        existing_personnel,
                        {p["employee_number"] for p in cleaned},
                        hr_scope.visible_employee_numbers,
                        valid_numbers=pool,
                    ),
                ]
        # JSON 列直接存列表（SQLAlchemy 自动序列化），与 trainees/classification_tags 同口径
        entry.manual_personnel = manual_people or None
        entry.personnel = json.dumps(cleaned, ensure_ascii=False)
        # 空壳 → 有内容的首次保存即认领（2026-12-24 口径，同厂级分场次）：这场从公共
        # 变成自己名下的登记，其他受限管理员从此看不见它；全量账号登记的不认领
        # （claim_new_session 返回 None，场次恒公共）；编辑公共已登记条目不夺归属
        if was_placeholder and not _entry_is_placeholder(entry):
            entry.created_by = claim_new_session(hr_scope)
    for e in deletable:
        e.is_deleted = True
        # 删场次连带清掉它写进台账的行（source_id 指着条目）——别的来源（手动/通知）的行不动；
        # 品种收窄账号只清自己可见工号的行（review 2，与 delete_sop_entry 同口径）
        await _soft_delete_entry_ledger_rows(
            session, e, only_numbers=hr_scope.visible_employee_numbers,
        )
    await session.commit()

    refreshed = list(
        (
            await session.execute(
                select(SopTrainingEntry).where(
                    SopTrainingEntry.is_deleted == False,  # noqa: E712
                    SopTrainingEntry.record_id == str(record_id),
                    SopTrainingEntry.department == department,
                )
            )
        ).scalars().all()
    )
    record_map = {str(rec.id): rec}
    # 返回的条目列表同口径过滤（2026-12-24 认领口径）：其他管理员认领的条目不出现在
    # 保存后的回显里
    refreshed = await records_claim_visible(session, hr_scope, refreshed)
    return {
        "entries": [
            _entry_dict(e, record_map, visible=hr_scope.visible_employee_numbers)
            for e in refreshed
        ],
        "trainees_dropped": trainees_dropped,
        # 单独点选的工号在该部门全量人员池里找不到（离职/调走）被剔除的数量
        "trainees_missing": trainees_missing,
    }


async def _entry_dict_by_id(session: AsyncSession, entry_id: Any) -> dict[str, Any]:
    e = await session.get(SopTrainingEntry, entry_id)
    if not e:
        raise HTTPException(404, "记录不存在")
    record_ids = [e.record_id] if e.record_id else []
    record_map = await _records_by_ids(session, record_ids)
    return _entry_dict(e, record_map)


async def _on_duty_trainees(
    session: AsyncSession, trainees: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """剔除非在岗（病假/产假/事假）的人：生成材料与写台账共用这一份名单，两边永远是同一批人。

    实现上移到 training_attendees.on_duty_trainees（SOP 二级与厂级二级共用）。
    """
    return await on_duty_trainees(session, trainees)


async def _write_entry_ledger_rows(
    session: AsyncSession, hr_scope: HrAccessContext,
    e: SopTrainingEntry, rec: SopTrainingRecord, training_date: date,
) -> dict[str, int]:
    """单条目台账行写入的核心（不提交）：单条写台账与登记表一键写台账共用。

    参训人员口径与生成纸面一致：条目配了分类人员（personnel）用之；没配则按培训名单该条目部门
    （体现部门）的在册参训人员兜底——与生成材料的取人口径一致（training_attendees）。
    非在岗（病假/产假/事假）的人不在材料上，同样不写台账（_on_duty_trainees，两边共用）。
    重写台账=全量覆盖（2026-12-25 用户「做错可纠」）：先软删本条目上一次写的台账行再按当前
    名单/日期重写——改了日期或名单后旧行不会留成「对不上场次」的脏数据。品种收窄账号只覆盖
    自己可见工号的行（2026-12-21 口径「不可改动别人的信息」，别人的行原样保留）。
    其他来源（手动/通知/其他场次）同工号+同日期+同主题的行仍查重跳过，防真重复。
    问答考核带出与问答实操记录表纸面一致的定稿成绩（12-15 用户：与厂级同口径）。
    题目认纸面的：并进多条合并出过纸的条目，块里是各登记记录题目的并集，盖住本条目的题目就照纸带出。
    """
    raw_personnel = [p for p in _json_loads(e.personnel) if isinstance(p, dict)]
    if raw_personnel:
        # 品种限定下只写可见工号的台账行（2026-12-21 用户「不可改动别人的信息」）
        trainees = mask_person_rows(raw_personnel, hr_scope.visible_employee_numbers)
        if not trainees:
            raise HTTPException(422, "该条目名单上的人不在您的授权品种范围内，没有可写台账的人员")
    else:
        # 这条授权（这个部门）里指定的人员算这个部门的成员，兜底名单一并带上
        # （品种限定下只取可见工号，与 _department_all_personnel 同口径）
        trainees = await _department_all_personnel(session, hr_scope, e.department)
    # 在岗过滤前的名单（review 1）：只因当前病假/产假被过滤的人保留原台账行——重写台账
    # 不该把人家已经写过的培训记录静默删掉；名单上确实移除的人旧行照删（日期/主题变了重写）
    pre_duty_numbers = {
        str(p.get("employee_number") or "").strip()
        for p in trainees if str(p.get("employee_number") or "").strip()
    }
    trainees = await _on_duty_trainees(session, trainees)
    # 先清后写（全量覆盖）：本条目上一次写的行软删掉再重写；品种收窄只清自己可见工号的行；
    # 在岗过滤掉的请假人（pre_duty - 在岗）的行原样保留
    await _soft_delete_entry_ledger_rows(
        session, e, only_numbers=hr_scope.visible_employee_numbers,
        keep_numbers=pre_duty_numbers - {
            str(p.get("employee_number") or "").strip() for p in trainees
        },
    )
    subject = (rec.file_name or "")[:256]
    # 生效培训方式（2026-12-29 场次可自选）：条目自己的优先、空跟随登记记录——
    # 考核方式没填时的按方式默认跟着生效值走
    effective_method = _entry_effective_method(e, rec)
    numbers = [str(p.get("employee_number") or "").strip() for p in trainees]
    existing_numbers = await existing_ledger_numbers(session, training_date, subject, numbers)
    new_trainees = [p for p, n in zip(trainees, numbers) if n and n not in existing_numbers]
    score_by_name: dict[str, int] = {}
    if new_trainees and _effective_assessment(rec.assessment_method, effective_method) == "问答":
        names = [str(p.get("name") or "").strip() for p in trainees]
        questions = await _effective_entry_questions(session, e, rec)
        if questions and _effective_assessment(rec.assessment_method, effective_method) == "问答":
            missing = unscored_questions(questions)
            if missing:
                raise HTTPException(422, f"题目「{missing[0]}」还没有分值：请先在该条目的生成材料弹窗里选题赋分")
        # 出过记录表（单独或并进合并的一套材料）就沿用纸面上的分；没出过现定稿。
        # 定稿之后改过满分名单的（纸面满分的人与现在的设置对不上）也重新定稿，台账跟新设置走。
        # 先锁住条目行、按库里的现值判：并发口径见 qa_auto_scores.lock_score_row
        if hr_scope.visible_employee_numbers is not None:
            # 品种收窄（2026-12-21 口径）：只给我的人带成绩，不锁行、不写回条目定稿块
            rows = narrowed_score_rows_for(
                e.score_rows, questions, names, training_date,
                full_score_names=[n for n in e.full_score_names or [] if n in names],
            )
            score_by_name = {r["name"]: r["total_score"] for r in rows or []}
        else:
            stored = await lock_score_row(session, SopTrainingEntry.id == e.id, SopTrainingEntry.score_rows)
            file_nos = _record_file_nos(rec)
            score_by_name = stored_scores_for(
                stored, questions, names, full_score_names=e.full_score_names,
                source_key=str(e.id), source_file_nos=file_nos,
            ) or {}
            if not score_by_name:
                block = ensure_stored_score_rows(
                    stored, questions, names, training_date, full_score_names=e.full_score_names,
                )
                if block is not None:
                    if "sources" in block:
                        # 合并出纸的块没被沿用（这条登记的 SOP 编号变了等）：题没变才走到这里，
                        # 去掉合并来源、存成条目自己的块，下次不再按合并块的口径比
                        block = {k: v for k, v in block.items() if k != "sources"}
                    e.score_rows = block
                    score_by_name = {str(r["name"]): r["total_score"] for r in block["rows"]}
    for person in new_trainees:
        name = str(person.get("name") or "").strip()
        session.add(TrainingLedger(
            employee_number=str(person.get("employee_number") or "").strip(),
            training_date=training_date,
            training_subject=subject,
            trainer=e.trainer,
            assessment_result=format_score(score_by_name[name]) if name in score_by_name else None,
            source_type="sop_training",
            source_id=str(e.id),  # entry 全局唯一，且 source_id 列只有 64 宽
            created_by=hr_scope.user.id,
        ))
    e.ledgers_written_at = datetime.now(UTC)
    await session.flush()
    return {"written": len(new_trainees), "skipped": sum(1 for n in numbers if n) - len(new_trainees)}


async def write_ledgers_for_entry(
    session: AsyncSession, hr_scope: HrAccessContext, entry_id: UUID, training_date: date,
) -> dict[str, int]:
    """二级表条目写入培训台账（一人一条、来源=SOP培训），同工号+同日期+同主题查重跳过。"""
    e = await session.get(SopTrainingEntry, entry_id)
    if not e or e.is_deleted:
        raise HTTPException(404, "记录不存在")
    rec = await session.get(SopTrainingRecord, UUID(e.record_id)) if e.record_id else None
    if rec is None:
        raise HTTPException(422, "该条目关联的登记记录不存在，无法写入培训台账")
    # 登记创建人（按账号 ID，review 3/8 同口径）跨部门条目放行——与一键写台账一致；
    # 认领可见性守卫在下面，不因跳过部门校验而放宽
    creator_by_id = (
        rec.creator_user_id is not None and rec.creator_user_id == hr_scope.user.id
    )
    if not creator_by_id:
        _ensure_entry_in_scope(hr_scope, e)
    # 登记认领（2026-12-24）：其他管理员认领的场次不写台账——看不见碰不得
    await _ensure_entry_session_visible(session, hr_scope, e)
    result = await _write_entry_ledger_rows(session, hr_scope, e, rec, training_date)
    await session.commit()
    return result


async def write_record_ledgers(
    session: AsyncSession, hr_scope: HrAccessContext, record_id: UUID, training_date: date,
) -> dict[str, Any]:
    """登记表一键写台账（12-17 用户）：把登记记录下全部条目的台账行一次写完。

    每条条目走与单条写台账同一套口径（分类人员/部门名单兜底、非在岗不写、同工号+同日期+同主题
    查重、问答成绩与纸面一致）；已经写过的行查重跳过，不会重复写。
    台账日期（review 16）：条目自己填过转训日期的按它落（多场次各写各的日期），
    没填的用弹窗选的日期。返回汇总计数。"""
    record = (await session.execute(
        select(SopTrainingRecord).where(
            SopTrainingRecord.id == record_id,
            SopTrainingRecord.is_deleted == False,  # noqa: E712
        )
    )).scalar_one_or_none()
    if record is None:
        raise HTTPException(404, "登记记录不存在")
    departments = _json_loads(record.involved_departments) or []
    _ensure_departments_in_scope(hr_scope, record, departments)
    entries = list((await session.execute(
        select(SopTrainingEntry).where(
            SopTrainingEntry.is_deleted == False,  # noqa: E712
            SopTrainingEntry.record_id == str(record_id),
        )
    )).scalars().all())
    if not entries:
        raise HTTPException(422, "该登记记录还没有二级表条目：请先在「SOP培训二级表」安排场次")
    # 认领口径下只写看得见的条目（2026-12-24）：其他管理员认领的条目整条跳过，
    # 不再让它们的「屏蔽后名单为空」把整次一键写入 422 掉
    entries = await records_claim_visible(session, hr_scope, entries)
    if not entries:
        raise HTTPException(
            422, "该登记记录的二级表条目都由其他培训管理员登记，没有您可写台账的场次"
        )
    written = skipped = 0
    # 创建人（按账号 ID 判定，review 3/8：存量行姓名兜底不算强证据）已由 _ensure_departments_in_scope
    # 放行跨部门登记——逐条目的部门校验同样跳过，否则跨部门参训的一键写台账先碰到越界部门就 403。
    # 认领可见性过滤（records_claim_visible）已经在上面的可见条目集里做过了。
    creator_by_id = (
        record.creator_user_id is not None and record.creator_user_id == hr_scope.user.id
    )
    for e in entries:
        # 一键写台账逐条校验数据范围——_sync_entries 会保留已生成的旧条目，登记把某部门移出
        # 涉及部门后该部门的条目还在，只按登记的涉及部门拦不住它们
        if not creator_by_id:
            _ensure_entry_in_scope(hr_scope, e)
        entry_date = e.training_date or training_date
        result = await _write_entry_ledger_rows(session, hr_scope, e, record, entry_date)
        written += result["written"]
        skipped += result["skipped"]
    await session.commit()
    return {"written": written, "skipped": skipped, "entries": len(entries)}


async def _mark_generated(session: AsyncSession, e: SopTrainingEntry, operator: str) -> None:
    """生成材料即完成：自动带出该部门当前培训师，并把涉及人员自动关联到该条分类标签。"""
    if e.status == "已生成":
        return
    trainer = await _lookup_level1_trainer(session, e.department)
    e.trainer = trainer or e.trainer
    e.status = "已生成"
    e.generated_by = operator
    e.generated_at = datetime.now(UTC)
    await _link_classification_tags(session, e, operator)


async def _link_classification_tags(session: AsyncSession, e: SopTrainingEntry, operator: str) -> None:
    """生成材料自动关联分类：二级表涉及人员的自定义分类写入员工标签（幂等）。

    分类可多选（「；」连接）：每位涉及人员写入全部所选分类的标签，
    之后「员工档案-分类」与「二级表按分类拉人」会自动包含这些人。
    """

    from app.modules.hr.models import EmployeeTag

    tags = [t.strip() for t in (e.classification or "").split("；") if t.strip()]
    if not tags:
        return
    personnel: Any = e.personnel or []
    if isinstance(personnel, str):
        try:
            personnel = json.loads(personnel)
        except ValueError:
            return
    if not isinstance(personnel, list):
        return
    numbers = {
        str(p.get("employee_number") or "").strip()
        for p in personnel
        if isinstance(p, dict) and (p.get("employee_number") or "").strip()
    }
    if not numbers:
        return
    # ON CONFLICT DO NOTHING：与活跃行部分唯一索引（employee_number, tag_name, created_by）
    # 配合，并发生成/批量打标不 500（部分索引推断必须显式给出 index_where）
    from sqlalchemy.dialects.postgresql import insert as pg_insert
    for tag in tags:
        for num in numbers:
            await session.execute(
                pg_insert(EmployeeTag)
                .values(employee_number=num, tag_name=tag, created_by=operator)
                .on_conflict_do_nothing(
                    index_elements=["employee_number", "tag_name", "created_by"],
                    index_where=text("is_deleted = false"),
                ),
            )
    await session.flush()


def _evaluation_stats_kwargs(
    stats: dict[str, Any], expected: int, leave: LeaveCounts,
) -> dict[str, Any]:
    """评估表统计预填：校验弹窗传来的统计并换算成 TrainingEvaluationInput kwargs。

    口径（用户拍板）：不合格恒为 0（优秀+合格=参加考核）；参与率=实到/应到、合格率恒 100%。
    expected 为 0 时（名单为空）不预填，原样返回 {}。
    事假栏 = 名单上标了事假的人（leave.personal，不在本次名单里）+ 应到而未到的人：
    病假 / 产假 / 事假的人本来就不在名单里、不占应到，事假只按 应到 − 实到 算，不再减病产假
    （以前那一步会把没到的在岗人数算少）。
    """
    def _int(key: str) -> int:
        try:
            return int(stats.get(key) or 0)
        except (TypeError, ValueError):
            raise HTTPException(400, f"评估表统计的「{key}」不是有效数字")

    actual = _int("actual_count")
    exam = _int("exam_count")
    excellent = _int("excellent_count")
    qualified = _int("qualified_count")
    if min(actual, exam, excellent, qualified) < 0:
        raise HTTPException(400, "评估表统计不能为负数")
    if excellent + qualified != exam:
        raise HTTPException(400, "优秀人数 + 合格人数 必须等于 参加考核人数（不合格恒为 0）")
    if expected <= 0:
        return {}
    if actual > expected:
        raise HTTPException(400, f"实到人数（{actual}）不能超过应到人数（{expected}）")
    if exam > actual:
        raise HTTPException(400, f"参加考核人数（{exam}）不能超过实到人数（{actual}）")
    personal_leave = leave.personal + max(expected - actual, 0)
    participation = f"{round(actual / expected * 100)}%" if expected else None
    return {
        "actual_count": actual,
        "exam_count": exam,
        "excellent_count": excellent,
        "qualified_count": qualified,
        "unqualified_count": 0,
        "personal_leave": personal_leave,
        "participation_rate": participation,
        "pass_rate": "100%" if exam else None,
    }


async def _effective_entry_questions(
    session: AsyncSession, entry: SopTrainingEntry, rec: SopTrainingRecord | None,
) -> list[dict[str, Any]]:
    """二级表条目有效题目的统一取法（12-18 严格绑定）：条目自己选过的（entry.questions
    非 None，含明确清空）→ 登记记录的选题快照（assessment_questions 非 None）→ 按
    编号从题库自动带出。

    二级表生成材料、写台账、合并成绩定义都走这一份——登记表里选好带分值的题后，
    二级材料和台账跟随同一套题与分值，不各查各的。关联登记缺失时没有自动带出的来源，
    只剩条目 / 登记快照里有啥用啥。
    """
    if entry.questions is not None:
        return list(entry.questions)
    if rec is not None and rec.assessment_questions is not None:
        return list(rec.assessment_questions)
    if rec is None:
        return []
    return await _lookup_exam_questions(session, _record_file_nos(rec), [str(rec.id)])


async def _lookup_exam_questions(
    session: AsyncSession, file_nos: list[str], record_ids: list[str] | None = None,
) -> list[dict[str, Any]]:
    """按登记记录 / SOP 编号查找题库题目（试卷打包用），返回 [{file_no, question, answer}]。

    严格绑定口径（12-18 题库关联登记记录）：挂了登记的题只归那几条登记（record_ids 传了才带出），
    没挂登记的存量题按 file_no 匹配兜底；挂到其他登记的题不算在 file_no 头上，不会漏进别的登记。
    record_ids 为空时只按 file_no 匹配没挂登记的题。

    分值不再属于题库（12-17 口径）：SOP 二级表没有选题赋分界面，题目不带分值，
    问答实操记录表按无分处理（自动成绩留空手写）。

    按编号、再按入库顺序稳定排序：IN 查询不保证返回顺序，而定稿成绩的指纹和纸面题号都认
    这个顺序——两次查询顺序不同会被当成「题目变了」重新定稿，同一场培训的分数就换了。
    """
    if not file_nos and not record_ids:
        return []
    from app.modules.hr.models import QuestionBank

    conditions: list[ColumnElement[bool]] = []
    if record_ids:
        conditions.append(QuestionBank.sop_record_id.in_(record_ids))
        if file_nos:
            conditions.append(
                and_(QuestionBank.sop_record_id.is_(None), QuestionBank.file_no.in_(file_nos))
            )
    elif file_nos:
        conditions.append(
            and_(QuestionBank.sop_record_id.is_(None), QuestionBank.file_no.in_(file_nos))
        )

    rows = (
        await session.execute(
            select(QuestionBank)
            .where(
                QuestionBank.is_deleted == False,  # noqa: E712
                or_(*conditions),
            )
            .order_by(QuestionBank.file_no, QuestionBank.id)
        )
    ).scalars().all()
    return [
        {"file_no": q.file_no or "", "question": q.question, "answer": q.answer, "score": 0}
        for q in rows
    ]


def _generate_exam_docx(subject: str, questions: list[dict[str, Any]]) -> BytesIO:
    """从零生成培训试卷 docx（题目+参考答案）。没有分值的题不印「（0分）」——分值在选题时赋，
    题库自动带出的题没分值就留空，不把「0 分」印在正式卷面上。"""
    from docx import Document

    doc = Document()
    doc.add_heading(f"培训试卷 — {subject}", level=1)
    total: int | float = 0
    for i, q in enumerate(questions, start=1):
        score = score_number(q.get("score"))
        doc.add_paragraph(
            f"{i}. {q['question']}（{format_score(q.get('score'))}分）" if score > 0 else f"{i}. {q['question']}"
        )
        total += score
    if total:
        doc.add_paragraph(f"满分：{format_score(total)} 分")
    doc.add_heading("参考答案", level=2)
    for i, q in enumerate(questions, start=1):
        doc.add_paragraph(f"{i}. {q.get('answer') or '（无参考答案）'}")
    buf = BytesIO()
    doc.save(buf)
    buf.seek(0)
    return buf


async def _record_trainees(
    session: AsyncSession, hr_scope: HrAccessContext, initiator: str, departments: list[Any],
) -> tuple[list[dict[str, str]], dict[str, str]]:
    """总表全套材料的受训人员：返回 (人员列表, 各涉及部门的一级培训师 {姓名: 部门})。

    人员 = 主办部门名单内人员（只认体现部门、在岗）+ 各涉及部门的一级培训师，同名去重。
    这条授权（主办部门）里指定的人员算主办部门的成员，一并进名单——他们在外部门体现，
    这边的培训管理员要能给他们做本部门的材料。
    列表元素 {name, employee_number, department}：主办部门员工显示主办部门、培训师显示其实际
    部门；培训师的姓名来自培训人员配置，没有工号来源、留空。非在岗（病假/产假/事假）的人
    不进名单，人数记到评估表「缺席原因」栏（training_attendees）。
    生成全套材料、弹窗预览、满分设置共用这一份名单，口径只在这里维护。
    """
    dept_sql, dept_params = hr_scope.department_member_sql(initiator) if initiator else ("", {})
    emp_rows = (await session.execute(
        text(
            "SELECT name, employee_number FROM hr.training_roster_profiles "
            f"WHERE {dept_sql} AND is_deleted = false AND {attendee_sql()} "
            "ORDER BY name"
        ),
        dept_params,
    )).fetchall() if initiator else []
    # 品种限定下只留可见工号的名单行（2026-12-21 口径）；一级培训师行没有工号，不受品种屏蔽
    visible = hr_scope.visible_employee_numbers
    people: dict[str, dict[str, str]] = {}
    for r in emp_rows:
        number = str(r[1] or "").strip()
        if number and visible is not None and number not in visible:
            continue
        people[r[0]] = {"name": r[0], "employee_number": number, "department": initiator}
    trainer_map: dict[str, str] = {}
    for dept in departments:
        dept = str(dept).strip()
        level1 = await _lookup_level1_trainer(session, dept)
        if level1:
            trainer_map.setdefault(level1, dept)
    for trainer_name, trainer_dept in sorted(trainer_map.items()):
        people.setdefault(trainer_name, {
            "name": trainer_name, "employee_number": "", "department": trainer_dept or initiator,
        })
    return list(people.values()), trainer_map


def _ensure_departments_in_scope(
    hr_scope: HrAccessContext, record: SopTrainingRecord, departments: list[Any],
) -> None:
    """登记记录的培训涉及部门必须全部在授权范围内（防止导出/改写其他部门的员工名单相关设置）。

    创建人放行（2026-12-24「参训部门可选任意部门」）：跨部门参训登记后，创建人生成材料/
    写台账/设满分要能走通；这几条链路取人 = 主办部门名单 ∪ 涉及部门一级培训师
    （_record_trainees），不会导出其他部门的员工花名册。
    创建人按账号 ID 判定（review 8 复核）：存量行（creator_user_id 空）姓名兜底不算强证据，
    不跳过部门校验。
    """
    creator_by_id = (
        record.creator_user_id is not None and record.creator_user_id == hr_scope.user.id
    )
    if hr_scope.is_unrestricted or creator_by_id:
        return
    if not hr_scope.scoped_departments:
        raise HTTPException(403, "数据范围限制：仅可访问本人相关数据")
    out_of_scope = [d for d in departments if d not in hr_scope.scoped_departments]
    if out_of_scope:
        raise HTTPException(403, f"数据范围限制：涉及部门超出授权范围（{', '.join(map(str, out_of_scope))}）")


async def _pick_entries(
    session: AsyncSession, hr_scope: HrAccessContext, ids: Any,
) -> list[SopTrainingEntry]:
    """勾选的二级表条目：按勾选传来的顺序排（多条拼出的培训对象、并列的培训内容才每次生成都一样），
    逐条校验数据范围（防止受限用户导出/改写其他部门的记录）。"""
    if not ids:
        raise HTTPException(400, "请选择记录")
    try:
        entry_ids = [UUID(i) for i in ids]
    except (TypeError, ValueError):
        raise HTTPException(400, "记录 ID 格式不正确")
    rows = (await session.execute(
        select(SopTrainingEntry).where(
            SopTrainingEntry.is_deleted == False,  # noqa: E712
            SopTrainingEntry.id.in_(entry_ids),
        )
    )).scalars().all()
    if not rows:
        raise HTTPException(404, "记录不存在")
    # IN 查询不保证返回顺序：按勾选传来的顺序排
    _picked_order = {entry_id: i for i, entry_id in enumerate(entry_ids)}
    rows = sorted(rows, key=lambda e: _picked_order.get(e.id, len(_picked_order)))
    for row in rows:
        _ensure_entry_in_scope(hr_scope, row)
        # 登记认领（2026-12-24）：其他管理员认领的条目不进合并材料/满分名单——预览、
        # 合并生成、满分设置三条链路都从这里取条目，守在这一处
        await _ensure_entry_session_visible(session, hr_scope, row)
    return rows


async def generate_record_materials(
    session: AsyncSession, hr_scope: HrAccessContext,
    record_id: UUID, payload: dict[str, Any] | None,
) -> tuple[BytesIO, str]:
    """按登记表涉及部门生成全套材料 zip：通知+签到表+评估，考核记录按考核方式加（问答→问答实操记录表，笔试→试卷，题库有题才含）。

    培训对象统一写「发起部门 全体员工及「参训部门」培训师」（_sop_trainee_group，四份材料同一句）。
    """

    record = (
        await session.execute(
            select(SopTrainingRecord).where(
                SopTrainingRecord.id == record_id,
                SopTrainingRecord.is_deleted == False,  # noqa: E712
            )
        )
    ).scalar_one_or_none()
    if not record:
        raise HTTPException(404, "登记记录不存在")
    departments = _json_loads(record.involved_departments) or []
    if not departments:
        raise HTTPException(400, "该记录未配置涉及部门")
    # 数据范围：涉及部门必须全部在授权范围内（防止导出其他部门员工名单）
    _ensure_departments_in_scope(hr_scope, record, departments)

    from app.modules.hr.schemas import (
        TrainingNotificationInput,
        TrainingSignInSheetInput,
    )
    from app.modules.hr.service.notification_document_generator import (
        generate_training_notification,
    )
    from app.modules.hr.service.signin_document_generator import (
        generate_training_sign_in_sheet,
    )

    today = date.today()
    # 培训时间（2026-12-23 用户拍板）：优先取登记时填的「课时/完成时间」（T=课时日期+时段、
    # R=完成时间日期），没填回落登记表「培训日期」，再回落当天（旧行为——此前材料一直写生成当天）
    _, complete_start, complete_end = _parse_complete_time(record.complete_time)
    training_date = _record_level1_date(record) or today
    # T（面授）带钟点：实施日期写「日期 起—止」、课时按时段折算；R（自学）只写日期（自学不记钟点）
    if complete_start and complete_end:
        record_time_slots = [{
            "date": training_date.isoformat(), "start": complete_start, "end": complete_end,
        }]
        record_date_text = face_time_text(training_date, complete_start, complete_end)
    else:
        record_time_slots = None
        record_date_text = None
    subject = record.file_name or "SOP培训"
    trainer = record.trainer
    initiator = (record.initiator_department or "").strip()
    if not initiator:
        # 历史记录未填发起部门：兜底取第一个涉及部门作为主办部门
        initiator = str(departments[0]).strip()
        logger.warning("登记记录 %s 未配置发起部门，兜底使用涉及部门「%s」", record.id, initiator)
    if not initiator:
        raise HTTPException(400, "该记录未配置发起部门（主办部门）")

    # ── 人员口径：主办部门名单内人员（只认体现部门）+ 各涉及部门的一级培训师（去重）──
    # 非在岗（病假/产假/事假）的人不进名单，人数记到评估表「缺席原因」栏（training_attendees）
    trainees, trainer_map = await _record_trainees(session, hr_scope, initiator, departments)
    names = [p["name"] for p in trainees]
    # 姓名 → 显示部门：主办部门员工显示主办部门，涉及部门培训师显示其实际部门
    name_depts = {p["name"]: p["department"] for p in trainees}
    # 主办部门一级培训师作为授课讲师（涉及部门有则取其一；兜底登记表填写的培训师）
    initiator_trainer = await _lookup_level1_trainer(session, initiator)
    lead_trainer = initiator_trainer or (sorted(trainer_map)[0] if trainer_map else (trainer or ""))
    leave = await query_leave_counts(session, initiator, hr_scope=hr_scope)
    # 缺席人员名单（2026-12-24 用户）：主办部门名单里当前非在岗（病假/产假/事假等）的人，
    # 生成时按当前员工状态判、与请假人数同一份归口；培训师没有工号无从判断、不在名单上
    absent = await absent_department_members(session, initiator, hr_scope)

    # 题目：登记上存了选题快照就用快照（重导同一套题与分值），否则按文件编号从题库自动带出
    questions = (
        record.assessment_questions
        if record.assessment_questions is not None
        else await _lookup_exam_questions(session, _record_file_nos(record), [str(record.id)])
    )
    assessment = _effective_assessment(record.assessment_method, record.method)
    # 考核人（2026-12-29 用户口径）：只在考核方式=问答时生效——签到表上有名字但
    # 不带任何「考核人」标注（就是一条普通签到行），问答实操记录表上不出现
    # （考核人不被自己考核）：参训名单里的考核人从记录表受训人/得分行剔除；
    # 不在名单里的考核人补一条签到行。未设考核人时材料与原来完全一致。
    assessor = (record.assessor or "").strip() if assessment == "问答" else ""
    signin_names = list(names)
    signin_depts = dict(name_depts)
    qa_names = [n for n in names if n != assessor] if assessor else names
    if assessor and assessor not in signin_depts:
        signin_names.append(assessor)
        signin_depts[assessor] = await _lookup_person_department(session, assessor, initiator)
    purpose = (record.training_purpose or "").strip() or None
    # 培训对象口径（2026-12-24 用户）：总表材料 = 发起部门全体员工 + 参训部门培训师
    # （写明部门名，不再写「相关一级培训师」）；病产假附注按主办部门统计，保留
    trainee_group = _sop_trainee_group(initiator, departments)
    # 模板字节一次取齐（DB 自定义版优先，无则回退仓库默认模板）
    from app.modules.hr.service.training_template_store import (
        load_training_template_bytes,
    )

    tpl_notification, _ = await load_training_template_bytes(session, "training_notification")
    tpl_signin, _ = await load_training_template_bytes(session, "training_signin_sheet")
    tpl_evaluation, _ = await load_training_template_bytes(session, "training_evaluation")
    tpl_qa, _ = await load_training_template_bytes(session, "qa_record")
    tpl_absence, _ = await load_training_template_bytes(session, "absence_list")
    buf = BytesIO()
    try:
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            notif_buf = generate_training_notification(TrainingNotificationInput(
                department=initiator, training_date=training_date, subject=subject,
                trainer=lead_trainer, content=record.change_note or "",
                trainee_names=names, issuer_department=initiator,
                sick_count=leave.sick, maternity_count=leave.maternity,
                training_method=_method_label(record.method),
                assessment_method=assessment,
                trainee_group=trainee_group,
                time_slots=record_time_slots,
            ), template_bytes=tpl_notification)
            sign_buf = generate_training_sign_in_sheet(TrainingSignInSheetInput(
                training_date=training_date, department=initiator, training_subject=subject,
                topic=record.change_note or subject, instructor=lead_trainer,
                # 签到名单 = 参训人员 + 考核人（问答考核；作为普通签到行，无标注）
                employee_names=signin_names, employee_departments=signin_depts,
                sick_count=leave.sick, maternity_count=leave.maternity,
                assessment_method=assessment,
                trainee_group=trainee_group,
                time_slots=record_time_slots,
            ), template_bytes=tpl_signin)
            zf.writestr("培训通知.docx", notif_buf.getvalue())
            zf.writestr("培训签到表.docx", sign_buf.getvalue())
            # 考核记录按考核方式：问答→问答实操记录表（题库按文件编号出题，得分情况随机生成并定稿
            # 存在登记记录上，重导同一份；题目/名单/满分设置变了重新定稿，无题留空白行手写）
            if assessment == "问答":
                from app.modules.hr.service.qa_record_generator import (
                    generate_qa_record,
                )

                if hr_scope.visible_employee_numbers is not None:
                    # 品种收窄（2026-12-21 用户「不可改动别人的信息」）：只给我的人出分，
                    # 不锁行、不写回登记定稿块——别人的行保持原样
                    rows = narrowed_score_rows_for(
                        record.score_rows, questions, qa_names, today,
                        full_score_names=[
                            n for n in record.full_score_names or [] if n in qa_names
                        ],
                    )
                    score_rows = {"rows": rows} if rows else None
                else:
                    # 先锁住登记记录行、按库里的现值判（两人同时首次导出，后到的沿用先到的定稿）
                    stored = await lock_score_row(
                        session, SopTrainingRecord.id == record.id, SopTrainingRecord.score_rows,
                    )
                    score_rows = ensure_stored_score_rows(
                        stored, questions, qa_names, today,
                        full_score_names=record.full_score_names,
                    )
                    record.score_rows = score_rows
                # 题目无分值时不出自动成绩，纸面留受训人行手写（总表选题赋分后同一口径）
                missing_scores = bool(unscored_questions(questions))
                zf.writestr(
                    "问答实操记录表.docx",
                    generate_qa_record(
                        training_content=subject, training_date=training_date,
                        training_method=_method_label(record.method),
                        training_department=initiator,
                        # 记录表受训人 = 参训人员 - 考核人（考核人不被自己考核）
                        questions=questions, trainee_names=qa_names,
                        scores=(score_rows or {}).get("rows") or None,
                        auto_fill_scores=not score_rows and not missing_scores,
                        trainer_name=lead_trainer or "",
                        trainee_group=trainee_group,
                        date_text=record_date_text,
                        training_purpose=purpose or "",
                        template_bytes=tpl_qa,
                    ).getvalue(),
                )
            elif assessment == "笔试" and questions:
                zf.writestr("培训试卷.docx", _generate_exam_docx(subject, questions).getvalue())
            # 培训效果评估表（7.11 模板）
            from app.modules.hr.service.evaluation_document_generator import (
                TrainingEvaluationInput,
                generate_training_evaluation,
            )

            zf.writestr(
                "培训效果评估表.docx",
                generate_training_evaluation(TrainingEvaluationInput(
                    subject=subject, training_date=training_date,
                    date_text=record_date_text,
                    training_time_start=complete_start,
                    training_time_end=complete_end,
                    department=initiator,
                    trainer=lead_trainer or None,
                    training_method=_method_label(record.method) or None,
                    assessment_method=assessment,
                    trainee_names=names,
                    expected_count=len(names),
                    # 病产假与通知/签到表同口径（主办部门培训名单的员工状态统计）
                    sick_leave=leave.sick, maternity_leave=leave.maternity,
                    # 弹窗预填的评估表统计（可选）：校验与比率换算见 _evaluation_stats_kwargs
                    **_evaluation_stats_kwargs(
                        (payload or {}).get("evaluation_stats") or {},
                        expected=len(names), leave=leave,
                    ),
                    trainee_group=trainee_group,
                    training_purpose=purpose,
                ), template_bytes=tpl_evaluation).getvalue(),
            )
            # 缺席人员名单（2026-12-24 用户）：有非在岗人员才出这份材料
            if absent:
                zf.writestr(
                    "缺席人员名单.docx",
                    generate_absence_list(subject, absent, template_bytes=tpl_absence).getvalue(),
                )
    except FileNotFoundError as e:
        raise HTTPException(400, f"生成失败（模板缺失）: {e}")
    # 问答记录表的定稿成绩随这次生成落库（模板缺失时上面已抛出，不落）
    await session.commit()
    buf.seek(0)
    filename = f"SOP全套培训材料_{today.isoformat()}.zip"
    return buf, filename


async def preview_record_materials(
    session: AsyncSession, hr_scope: HrAccessContext, record_id: UUID,
) -> dict[str, Any]:
    """弹窗预填用：返回单条材料导出时的应到人数（主办部门名单∪涉及部门一级培训师）与病产假数。

    名单与 materials 接口同出 _record_trainees：非在岗（病假/产假/事假）的人不进名单，
    人数按培训名单的「员工状态」统计（training_attendees）。
    另带出这次实际的考核方式、受训人员名单和已设的满分名单——生成材料弹窗的「满分设置」
    只在出问答记录表时显示、只能从这份名单里选人（12-16 用户）。
    """

    record = (
        await session.execute(
            select(SopTrainingRecord).where(
                SopTrainingRecord.id == record_id,
                SopTrainingRecord.is_deleted == False,  # noqa: E712
            )
        )
    ).scalar_one_or_none()
    if not record:
        raise HTTPException(404, "登记记录不存在")
    departments = _json_loads(record.involved_departments) or []
    initiator = (record.initiator_department or "").strip() or (str(departments[0]).strip() if departments else "")
    if initiator:
        # 创建人放行（与 _ensure_departments_in_scope 同口径，2026-12-24）——按账号 ID 判定
        # （review 8 复核：存量行姓名兜底不算强证据，仍按发起部门范围校验）
        creator_by_id = (
            record.creator_user_id is not None
            and record.creator_user_id == hr_scope.user.id
        )
        if not hr_scope.is_unrestricted and not creator_by_id:
            if not hr_scope.scoped_departments or initiator not in hr_scope.scoped_departments:
                raise HTTPException(403, "数据范围限制：仅可访问本人相关数据")
    trainees: list[dict[str, str]] = []
    leave = LeaveCounts()
    if initiator:
        trainees, _ = await _record_trainees(session, hr_scope, initiator, departments)
        leave = await query_leave_counts(session, initiator, hr_scope=hr_scope)
    questions = (
        record.assessment_questions
        if record.assessment_questions is not None
        else await _lookup_exam_questions(session, _record_file_nos(record), [str(record.id)])
    )
    return {
        "expected_count": len(trainees),
        "sick_leave": leave.sick,
        "maternity_leave": leave.maternity,
        "personal_leave": leave.personal,
        "assessment_method": _effective_assessment(record.assessment_method, record.method),
        "trainees": trainees,
        "full_score_names": [n for n in record.full_score_names or [] if n in {p["name"] for p in trainees}],
        # 生成材料弹窗考核区：effective questions + 是否有自己的快照（快照优先，无快照=题库自动带）
        "questions": questions,
        "questions_custom": record.assessment_questions is not None,
        "training_purpose": record.training_purpose,
    }


async def preview_batch_materials(
    session: AsyncSession, hr_scope: HrAccessContext, payload: dict[str, Any],
) -> dict[str, Any]:
    """弹窗预填用：返回勾选条目一套材料的应到人数（分类人员并集）与部门病产假数。

    未选分类人员时 expected_count 返回 0（导出接口会拦，弹窗先提示）。
    另带出这次实际的考核方式、受训人员并集和已设的满分名单（各条目的并集）——生成材料弹窗的
    「满分设置」只在出问答记录表时显示、只能从这份名单里选人（12-16 用户）。
    """

    rows = await _pick_entries(session, hr_scope, payload.get("ids"))
    trainees: list[dict[str, str]] = []
    seen: set[str] = set()
    for e in rows:
        for p in mask_person_rows(
            _json_loads(e.personnel) or [], hr_scope.visible_employee_numbers,
        ):
            nm = str(p.get("name", "")).strip() if isinstance(p, dict) else ""
            no = str(p.get("employee_number", "")).strip() if isinstance(p, dict) else ""
            # 去重键用工号（空工号退化为姓名），与导出同口径，防同名被吞
            key = no or f"#{nm}"
            if nm and key not in seen:
                seen.add(key)
                trainees.append({"name": nm, "employee_number": no})
    dept = str(rows[0].department or "").strip()
    # 弹窗预填的病产假人数与导出同口径：收窄过的场次按拉取快照工号统计，全量按部门
    narrowed = any(
        (e.classification or "").strip() or (e.manual_personnel or []) for e in rows
    )
    if narrowed:
        leave = await query_scoped_leave_counts(
            session, dept, hr_scope=hr_scope,
            scoped_numbers=[
                str(p.get("employee_number") or "").strip()
                for p in trainees if str(p.get("employee_number") or "").strip()
            ],
        )
    else:
        leave = await query_leave_counts(session, dept, hr_scope=hr_scope) if dept else LeaveCounts()
    record_map = await _records_by_ids(session, [e.record_id for e in rows if e.record_id])
    assessment, _ = _entries_assessment(rows, record_map)
    names = {p["name"] for p in trainees}
    return {
        "expected_count": len(trainees),
        "sick_leave": leave.sick,
        "maternity_leave": leave.maternity,
        "personal_leave": leave.personal,
        "assessment_method": assessment,
        "trainees": trainees,
        "full_score_names": list(dict.fromkeys(
            n for e in rows for n in (e.full_score_names or []) if n in names
        )),
        # 培训目的：二级不输入，只读复用登记表（一级）填的——与生成材料同口径（review 2nd-7）
        "training_purpose": _entries_training_purpose(rows, record_map),
    }


def _clean_names(names: Any) -> list[str]:
    """满分名单入参规整：必须是姓名列表——去首尾空格、去空、去重、保序。"""
    if not isinstance(names, list):
        raise HTTPException(422, "names 应为姓名列表")
    return [n for n in dict.fromkeys(str(x or "").strip() for x in names) if n]


async def set_record_full_scores(
    session: AsyncSession, hr_scope: HrAccessContext, record_id: UUID, names: Any,
) -> dict[str, Any]:
    """保存总表全套材料问答记录表的满分名单（12-16 用户「满分设置」）：只留这套材料受训人员里的人。

    数据范围与生成全套材料同一口径（涉及部门须全部在授权范围内）。保存时不改已定稿的成绩，
    下一次生成全套材料时按新名单重新定稿。返回生效的满分名单。"""
    record = (
        await session.execute(
            select(SopTrainingRecord).where(
                SopTrainingRecord.id == record_id,
                SopTrainingRecord.is_deleted == False,  # noqa: E712
            )
        )
    ).scalar_one_or_none()
    if not record:
        raise HTTPException(404, "登记记录不存在")
    departments = _json_loads(record.involved_departments) or []
    _ensure_departments_in_scope(hr_scope, record, departments)
    initiator = (record.initiator_department or "").strip() or (
        str(departments[0]).strip() if departments else ""
    )
    trainees, _ = await _record_trainees(session, hr_scope, initiator, departments)
    allowed = {p["name"] for p in trainees}
    names = [n for n in _clean_names(names) if n in allowed]
    # 品种限定下的保存不能覆盖对方品种的满分名单（2026-12-21 口径）：名单上仍存在、
    # 但编辑器不可见的人的名字原样保留
    if hr_scope.visible_employee_numbers is not None and initiator:
        invisible_names = {
            r["name"] for r in await _department_roster(session, hr_scope, initiator)
            if r["employee_number"] not in hr_scope.visible_employee_numbers
        }
        names = [*names, *[n for n in record.full_score_names or [] if n in invisible_names]]
    record.full_score_names = names
    await session.commit()
    return {"full_score_names": record.full_score_names}


async def set_entries_full_scores(
    session: AsyncSession, hr_scope: HrAccessContext, payload: dict[str, Any],
) -> dict[str, Any]:
    """保存二级表条目的满分名单（12-16 用户「满分设置」）：合并生成时勾选的每一条都存。

    弹窗里选的人按姓名落到各自所在的条目上——一个人同时在几条里就几条都设，不在条目人员里的
    不存。保存时不改已定稿的成绩，下一次生成材料或写台账时按新名单重新定稿。
    返回 {full_scores: {条目 ID: 生效的满分名单}}。"""
    rows = await _pick_entries(session, hr_scope, payload.get("ids"))
    wanted = _clean_names(payload.get("names"))
    applied: dict[str, list[str]] = {}
    for e in rows:
        own = {
            str(p.get("name") or "").strip()
            for p in _json_loads(e.personnel) or [] if isinstance(p, dict)
        }
        names = [n for n in wanted if n in own]
        # 品种限定下的保存不能覆盖对方品种的满分名单（2026-12-21 口径）：条目人员里
        # 仍存在、但编辑器不可见的人的名字原样保留
        own_visible = {
            str(p.get("name") or "").strip()
            for p in mask_person_rows(
                _json_loads(e.personnel) or [], hr_scope.visible_employee_numbers,
            ) if isinstance(p, dict)
        }
        names = [
            *names,
            *[n for n in e.full_score_names or [] if n in own and n not in own_visible],
        ]
        e.full_score_names = names
        applied[str(e.id)] = names
    await session.commit()
    return {"full_scores": applied}


async def batch_generate_materials(
    session: AsyncSession, hr_scope: HrAccessContext, payload: dict[str, Any],
) -> tuple[BytesIO, str]:
    """勾选二级表记录（1..n 条）生成**一套**培训材料。

    生成即完成：成功生成后条目状态置「已生成」，自动带出本部门一级培训师并关联分类标签
    （重复生成幂等，状态不回退）。
    培训方式按场次自选（2026-12-29）：取各条目生效值（条目自己的优先、空跟随登记记录），
    R 与 T 混勾 422 拦下——一套材料只能有一种培训方式的排版，请分开勾选生成。
    人员 = 各选中条目「分类人员」的并集（条目未选分类人员时直接 400 提示先选人）；
    选中多条时培训内容并列体现多个文件名称，共用同一套通知/签到表/考核记录/评估表
    （考核记录按登记的考核方式：问答→问答实操记录表、笔试→试卷（有题才含）、阅读并理解→无）。
    培训对象：默认「xx部门 全体成员」；条目按标签选人时写「xx部门 标签名」（如「xx部门 班组长」），
    此时省略全部门口径的病产假附注。
    """
    rows = await _pick_entries(session, hr_scope, payload.get("ids"))
    record_map = await _records_by_ids(session, [e.record_id for e in rows if e.record_id])
    # 培训方式按场次自选（2026-12-29）：一套材料只能有一种培训方式的排版——
    # R（自学区间 + 按日期分组签到表）与 T（面授时段并列）混勾直接拦下
    effective_methods = {
        _entry_effective_method(e, record_map.get(e.record_id or "")) for e in rows
    } - {""}
    if {"R", "T"} <= effective_methods:
        raise HTTPException(
            422,
            "勾选的场次培训方式不一致（R·自学 / T·面授），不能合并生成一套材料，请分开勾选生成",
        )

    # 每条记录必须先选好分类人员（材料人员口径 = 分类人员）
    file_names: list[str] = []
    names: list[str] = []
    emp_nos: list[str] = []
    _seen_keys: set[str] = set()
    for e in rows:
        rec = record_map.get(e.record_id or "")
        # 既有隐患（保持原行为，未修）：SopTrainingEntry 没有 file_name 列 —— 关联记录缺失
        # 或没有文件名时，这里会 AttributeError（500）。是否改为回落「SOP培训」待业务确认。
        fname = (rec.file_name if rec else None) or e.file_name or "SOP培训"  # type: ignore[attr-defined]
        if fname not in file_names:
            file_names.append(fname)
        personnel = mask_person_rows(_json_loads(e.personnel), hr_scope.visible_employee_numbers)
        if not _json_loads(e.personnel):
            raise HTTPException(400, f"「{fname}」尚未选择分类人员，请先在该条目选择分类人员后再生成材料")
        if not personnel:
            raise HTTPException(
                400,
                f"「{fname}」的人员不在您的授权品种范围内，没有可生成材料的人员",
            )
        for p in personnel:
            nm = str(p.get("name", "")).strip()
            no = str(p.get("employee_number", "")).strip()
            # 去重键用工号（空工号退化为姓名）：同名不同人会各自保留，
            # 此前按姓名去重会把第二个人静默丢掉（应到人数、请假排除全错）
            key = no or f"#{nm}"
            if nm and key not in _seen_keys:
                _seen_keys.add(key)
                names.append(nm)
                emp_nos.append(no)

    dept = str(rows[0].department or "").strip()
    subject = file_names[0] if len(file_names) == 1 else "；".join(file_names)
    content = "；".join(file_names)

    from app.modules.hr.schemas import (
        TrainingNotificationInput,
        TrainingSignInSheetInput,
    )
    from app.modules.hr.service.notification_document_generator import (
        generate_training_notification,
    )
    from app.modules.hr.service.signin_document_generator import (
        generate_training_sign_in_sheet,
    )

    today = date.today()
    # 考核方式在登记记录上；培训方式按场次可自选（2026-12-29），取第一条有值的生效值
    assessment, method_val = _entries_assessment(rows, record_map)
    # 培训时间（2026-12-23 培训时间规则，按培训方式分支）：
    # - R（自学）：培训时间写区间——所选条目转训日期的最早～最晚（没填的条目按当天，与旧兜底一致），
    #   通知/评估/问答记录表合并一份、时间同区间；签到表「一场一份」按培训日期分组——同一天的
    #   条目（含跨文件）合并一份（并集名单）、不同日期各一份，每份签到表时间同区间；
    # - T（面授）：保持勾选合并一套的现状；实施日期写各条目时段去重后「；」并列
    #   （如 2026.01.01 16:00—18:00；2026.01.05 09:00—11:00），没选钟点的条目只写日期；
    entry_effective_dates = [e.training_date or today for e in rows]
    method_label = _method_label(method_val)
    date_text: str | None
    if method_label == "自学":
        entry_dates = sorted(set(entry_effective_dates))
        training_date = entry_dates[0]
        time_slots = [{
            "date": entry_dates[0].isoformat(),
            # 单日时渲染退化为单日（_fmt_slot 只在不同日时拼区间）
            "date_end": entry_dates[-1].isoformat(),
            "start": "",
            "end": "",
        }]
        date_text = self_study_range_text(entry_dates)
        # 自学不记课时（评估表课时写「—」）
        merged_duration_hours = None
        # 按日期分组的签到名单：每组的条目人员并集（组内去重；人跨组重复出现也归每组——
        # 各组是各场的签到，同一天的人签同一张表）
        signin_groups: list[tuple[date, list[tuple[str, str]]]] = []
        for group_date in entry_dates:
            group_entries: list[tuple[str, str]] = []
            group_seen: set[str] = set()
            for e, effective in zip(rows, entry_effective_dates):
                if effective != group_date:
                    continue
                for p in mask_person_rows(_json_loads(e.personnel), hr_scope.visible_employee_numbers):
                    number = str(p.get("employee_number") or "").strip() or f"#{p.get('name')}"
                    if number not in group_seen:
                        group_seen.add(number)
                        group_entries.append((number, str(p.get("name") or "")))
            signin_groups.append((group_date, group_entries))
    else:
        # T（面授）或没填方式：首条有值日期（旧行为）
        training_date = next((e.training_date for e in rows if e.training_date), today)
        slots_seen: list[tuple[date, str, str]] = []
        for e in rows:
            if not e.training_date:
                continue
            slot = (e.training_date, e.time_start or "", e.time_end or "")
            if slot not in slots_seen:
                slots_seen.append(slot)
        if not slots_seen:
            slots_seen = [(training_date, "", "")]
        time_slots = [
            {"date": d.isoformat(), "start": s, "end": t} for d, s, t in slots_seen
        ]
        date_text = "；".join(
            face_time_text(d, s or None, t or None) for d, s, t in slots_seen
        ) if len(slots_seen) > 1 or slots_seen[0][1] else None
        signin_groups = []
        # T 的评估表课时：各时段时长合计（通知侧 time_slots 自己算，评估表只有 duration_hours）
        total_minutes = 0.0
        for _d, _s, _t in slots_seen:
            if _s and _t:
                try:
                    _diff = (
                        datetime.strptime(_t, "%H:%M") - datetime.strptime(_s, "%H:%M")
                    ).total_seconds() / 60
                    if _diff > 0:
                        total_minutes += _diff
                except ValueError:
                    pass
        merged_duration_hours = round(total_minutes / 30) / 2 or None
    # 培训目的二级不输入，只读复用登记表（一级）填的：与总表预览同一来源（preview_batch_materials
    # 走 _entries_training_purpose），多条登记按勾选条目顺序取第一条非空的；
    # 四类材料（通知/签到/问答记录/评估）都带上，导出与预览一致
    purpose = _entries_training_purpose(rows, record_map)
    # 培训对象口径：二级表材料默认「该部门 全体成员」；条目按标签选人时写「xx部门 标签名」
    # （多条不同标签按「、」连接），如「xx部门 班组长」。标签选人已排除病产假，
    # 全部门口径的「（病假x人、产假y人除外）」附注不适用，随之省略。
    # 分类可多选（「；」连接），拆开参与去重；单独点选过人的条目再补一个「指定人员」
    # （2026-12-18：点选与标签可混合，培训对象写「标签名、指定人员」；只有点选就只写「指定人员」）
    groups = list(dict.fromkeys(
        part.strip()
        for e in rows
        for part in (e.classification or "").split("；")
        if part.strip()
    ))
    if any(e.manual_personnel for e in rows):
        groups.append("指定人员")
    trainee_group = "、".join(groups) or None
    # 该部门培训师
    trainer = next((e.trainer for e in rows if e.trainer), None) or await _lookup_level1_trainer(session, dept)
    # 分类人员并集（过滤非在岗 / 离职 / 待审批：病假/产假/事假的人不进名单）——
    # 与写台账共用 _on_duty_trainees：两边永远是同一批人，台账带出的成绩才对得上纸面
    personnel_snapshot = [
        {"employee_number": no, "name": nm} for no, nm in zip(emp_nos, names)
    ]
    on_duty = await _on_duty_trainees(session, personnel_snapshot)
    names = [str(p.get("name") or "") for p in on_duty]
    # 病假/产假/事假人数按「拉取的人员」归口（2026-12-18 用户口径）：标签/点选收窄过的场次
    # 按拉取快照的工号统计（保存后转病产假的人算缺席）；全量口径维持按部门统计
    leave = await query_scoped_leave_counts(
        session, dept, hr_scope=hr_scope,
        scoped_numbers=[no for no in emp_nos if no] if groups else None,
    )
    # 缺席人员名单（2026-12-24 用户）：与请假人数同一份归口——标签/点选收窄的按各条目人员
    # 并集快照判（保存后在岗、现在转非在岗的人算缺席），全量口径按部门判（保存时就请着假的
    # 本就不在快照里，不算这场培训的缺席）
    absent = (
        await absent_department_members(session, dept, hr_scope)
        if not groups else await absent_trainees(session, personnel_snapshot)
    )

    # 模板字节一次取齐（DB 自定义版优先，无则回退仓库默认模板）
    from app.modules.hr.service.training_template_store import (
        load_training_template_bytes,
    )

    tpl_notification, _ = await load_training_template_bytes(session, "training_notification")
    tpl_signin, _ = await load_training_template_bytes(session, "training_signin_sheet")
    tpl_evaluation, _ = await load_training_template_bytes(session, "training_evaluation")
    tpl_qa, _ = await load_training_template_bytes(session, "qa_record")
    tpl_absence, _ = await load_training_template_bytes(session, "absence_list")
    buf = BytesIO()
    try:
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            notif_buf = generate_training_notification(TrainingNotificationInput(
                department=dept, training_date=training_date, subject=subject,
                trainer=trainer or "", content=content, trainee_names=names,
                issuer_department=dept,
                sick_count=leave.sick, maternity_count=leave.maternity,
                training_method=_method_label(method_val),
                assessment_method=assessment,
                trainee_group=trainee_group,
                omit_leave_note=bool(groups),
                time_slots=time_slots,
            ), template_bytes=tpl_notification)
            zf.writestr("培训通知.docx", notif_buf.getvalue())
            if method_label == "自学" and signin_groups:
                # 自学（2026-12-23）：签到表一场一份——按培训日期分组，同一天所选条目
                # （含跨文件）合并一份（该日人员并集），每份时间与通知同一个区间
                on_duty_numbers = {
                    str(p.get("employee_number") or "").strip() for p in on_duty
                }
                for group_date, group_people in signin_groups:
                    group_names = [
                        name for number, name in group_people
                        if number and number in on_duty_numbers
                    ]
                    if not group_names:
                        # 这一天的人当前都在病产假：不整包 422（别的日期照出），这天不出签到表
                        continue
                    sign_buf = generate_training_sign_in_sheet(TrainingSignInSheetInput(
                        training_date=group_date, department=dept, training_subject=subject,
                        topic=content, instructor=trainer or "",
                        employee_names=group_names,
                        employee_departments={n: dept for n in group_names},
                        sick_count=leave.sick, maternity_count=leave.maternity,
                        assessment_method=assessment,
                        trainee_group=trainee_group,
                        omit_leave_note=bool(groups),
                        time_slots=time_slots,
                    ), template_bytes=tpl_signin)
                    filename = (
                        f"培训签到表（{format_doc_date(group_date)}）.docx"
                        if len(signin_groups) > 1 else "培训签到表.docx"
                    )
                    zf.writestr(filename, sign_buf.getvalue())
            else:
                sign_buf = generate_training_sign_in_sheet(TrainingSignInSheetInput(
                    training_date=training_date, department=dept, training_subject=subject,
                    topic=content, instructor=trainer or "",
                    employee_names=names, employee_departments={n: dept for n in names},
                    sick_count=leave.sick, maternity_count=leave.maternity,
                    assessment_method=assessment,
                    trainee_group=trainee_group,
                    omit_leave_note=bool(groups),
                    time_slots=time_slots,
                ), template_bytes=tpl_signin)
                zf.writestr("培训签到表.docx", sign_buf.getvalue())
            # 考核记录按考核方式：问答→问答实操记录表、笔试→试卷（有题才含）。
            # 题目 = 各选中条目各自有效题目（条目快照 → 登记快照 → 按编号题库带出，
            # _effective_entry_questions）按选择顺序去重合并——合并的是哪几条就用哪几条的题，
            # 不再只认循环里最后一条的题目
            questions: list[dict[str, Any]] = []
            _seen_questions: set[tuple[str, str]] = set()
            for e in rows:
                for entry_question in await _effective_entry_questions(
                    session, e, record_map.get(e.record_id or ""),
                ):
                    question_key = (
                        str(entry_question.get("file_no") or ""),
                        str(entry_question.get("question") or ""),
                    )
                    if question_key not in _seen_questions:
                        _seen_questions.add(question_key)
                        questions.append(entry_question)
            if questions and assessment in ("问答", "笔试"):
                missing = unscored_questions(questions)
                if missing:
                    raise HTTPException(
                        422,
                        f"题目「{missing[0]}」还没有分值：请先在该条目的生成材料弹窗里选题赋分",
                    )
            if assessment == "问答":
                from app.modules.hr.service.qa_record_generator import (
                    generate_qa_record,
                )

                # 满分设置：各条目上满分名单的并集（合并生成的弹窗里选的人已按人落到各自所在的条目）
                full_score_names = [n for e in rows for n in (e.full_score_names or [])]
                if hr_scope.visible_employee_numbers is not None:
                    # 品种收窄（2026-12-21 用户「不可改动别人的信息」）：只给我的人出分，
                    # 不锁行、不写回各条目定稿块——别人的行保持原样
                    full_score_names = [n for n in full_score_names if n in names]
                    score_rows = merge_stored_score_rows(
                        [e.score_rows for e in rows], questions, names,
                        full_score_names, training_date,
                    )
                    if score_rows is None:
                        fresh = narrowed_score_rows_for(
                            None, questions, names, training_date,
                            full_score_names=full_score_names,
                        )
                        score_rows = {"rows": fresh} if fresh else None
                else:
                    # 先锁住这几条条目行（按 ID 排序加锁）、按库里的现值判：两人同时首次导出，
                    # 后到的沿用先到的定稿
                    locked = await lock_score_rows(
                        session, SopTrainingEntry.id.in_([e.id for e in rows]),
                        SopTrainingEntry.id, SopTrainingEntry.score_rows,
                    )
                    # 各条目之前各出过记录表的，能拼齐这份名单就沿用各自已定稿的分数；
                    # 拼不齐（有人没出过纸 / 题目变了 / 满分设置变了）按整份名单重新定稿
                    score_rows = merge_stored_score_rows(
                        [locked.get(e.id) for e in rows], questions, names, full_score_names, training_date,
                    ) or ensure_stored_score_rows(
                        None, questions, names, training_date, full_score_names=full_score_names,
                    )
                    if score_rows is not None:
                        # 记下每条条目出纸时各自登记的 SOP 编号：纸面题目是各登记的并集，之后单独给
                        # 某条写台账时对照它判断「这条登记的题目没变」→ 照纸带出（stored_scores_for）
                        score_rows = {
                            **score_rows,
                            "sources": {
                                str(e.id): (
                                    _record_file_nos(record_map[e.record_id])
                                    if e.record_id and e.record_id in record_map else None
                                )
                                for e in rows
                            },
                        }
                    for e in rows:
                        e.score_rows = score_rows
                zf.writestr(
                    "问答实操记录表.docx",
                    generate_qa_record(
                        training_content=subject, training_date=training_date,
                        training_method=_method_label(method_val),
                        training_department=dept,
                        questions=questions, trainee_names=names,
                        scores=(score_rows or {}).get("rows") or None,
                        auto_fill_scores=not score_rows,
                        trainer_name=trainer or "",
                        trainee_group=trainee_group,
                        date_text=date_text,
                        training_purpose=purpose or "",
                        template_bytes=tpl_qa,
                    ).getvalue(),
                )
            elif assessment == "笔试" and questions:
                zf.writestr("培训试卷.docx", _generate_exam_docx(subject, questions).getvalue())
            # 培训效果评估表（7.11 模板）
            from app.modules.hr.service.evaluation_document_generator import (
                TrainingEvaluationInput,
                generate_training_evaluation,
            )

            zf.writestr(
                "培训效果评估表.docx",
                generate_training_evaluation(TrainingEvaluationInput(
                    subject=subject, training_date=training_date,
                    date_text=date_text,
                    duration_hours=merged_duration_hours,
                    department=dept,
                    trainer=trainer or None,
                    training_method=(_method_label(method_val) or None),
                    assessment_method=assessment,
                    trainee_names=names,
                    expected_count=len(names),
                    # 病产假与通知/签到表同口径（部门培训名单的员工状态统计）
                    sick_leave=leave.sick, maternity_leave=leave.maternity,
                    training_purpose=purpose,
                    # 弹窗预填的评估表统计（可选）：校验与比率换算见 _evaluation_stats_kwargs
                    **_evaluation_stats_kwargs(
                        payload.get("evaluation_stats") or {},
                        expected=len(names), leave=leave,
                    ),
                    trainee_group=trainee_group,
                ), template_bytes=tpl_evaluation).getvalue(),
            )
            # 缺席人员名单（2026-12-24 用户）：有非在岗人员才出这份材料
            if absent:
                zf.writestr(
                    "缺席人员名单.docx",
                    generate_absence_list(subject, absent, template_bytes=tpl_absence).getvalue(),
                )
    except FileNotFoundError as exc:
        raise HTTPException(400, f"生成失败（模板缺失）: {exc}")
    # 生成即完成：带出培训师、关联分类标签、状态置已生成（模板缺失 400 时不落状态）
    operator = hr_scope.user.name or ""
    for e in rows:
        await _mark_generated(session, e, operator)
    await session.commit()
    buf.seek(0)
    filename = f"SOP培训材料_{today.isoformat()}.zip"
    return buf, filename


async def sop_entry_classifications(
    session: AsyncSession, hr_scope: HrAccessContext,
) -> list[dict[str, Any]]:
    """二级表分类选项（口径见 classification_people.classification_options）。"""
    return await classification_people.classification_options(session, hr_scope)


async def sop_entry_personnel(
    session: AsyncSession, hr_scope: HrAccessContext, classification: list[str],
) -> list[dict[str, Any]]:
    """按自定义分类拉取人员（口径见 classification_people.personnel_by_classifications）。"""
    return await classification_people.personnel_by_classifications(session, hr_scope, classification)


async def export_sop_entries(
    session: AsyncSession, hr_scope: HrAccessContext,
    record_id: str | None, department: str | None, status: str | None,
) -> tuple[BytesIO, str]:
    """导出二级表培训清单（xlsx）。"""
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font

    stmt = select(SopTrainingEntry).where(SopTrainingEntry.is_deleted == False)  # noqa: E712
    if hr_scope.is_unrestricted:
        if department:
            stmt = stmt.where(SopTrainingEntry.department == department)
    else:
        scoped = hr_scope.scoped_departments
        if not scoped:
            raise HTTPException(403, "数据范围限制：无可见部门")
        stmt = stmt.where(SopTrainingEntry.department.in_(scoped))
        if department:
            if department not in scoped:
                raise HTTPException(403, "无权导出该部门清单")
            stmt = stmt.where(SopTrainingEntry.department == department)
    if record_id:
        stmt = stmt.where(SopTrainingEntry.record_id == record_id)
    if status:
        stmt = stmt.where(SopTrainingEntry.status == status)
    # 导出的清单按部门分组：部门用培训系统的部门顺序
    rows = (await session.execute(
        stmt.order_by(
            training_department_order_sql(SopTrainingEntry.department), SopTrainingEntry.created_at
        )
    )).scalars().all()
    # 登记认领整行过滤（2026-12-24 口径）：其他管理员认领的条目不进导出清单，与列表同口径
    rows = await records_claim_visible(session, hr_scope, rows)
    record_map = await _records_by_ids(session, [e.record_id for e in rows if e.record_id])

    wb = Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = "SOP培训清单"
    headers = ["部门", "场次", "文件名称", "文件编号", "培训方式", "培训师", "状态", "转训日期", "完成时间/课时", "自定义分类", "分类人员", "生成人", "生成时间"]
    ws.append(headers)
    for cell in ws[1]:
        cell.font = Font(bold=True)
        cell.alignment = Alignment(horizontal="center")
    for e in rows:
        rec = record_map.get(e.record_id or "")
        # 品种限定下分类人员只列可见工号（同列表口径，2026-12-21）
        visible_personnel = mask_person_rows(
            _json_loads(e.personnel), hr_scope.visible_employee_numbers,
        )
        names = "、".join(str(p.get("name", "")) for p in visible_personnel if p.get("name"))
        ws.append([
            e.department,
            e.session_name or "",
            rec.file_name if rec else "",
            rec.file_no if rec else "",
            # 培训方式（2026-12-29 场次可自选）：条目自己的优先，空跟随登记记录（一级）
            _entry_effective_method(e, rec),
            e.trainer or "", e.status,
            e.training_date.isoformat() if e.training_date else "",
            e.complete_time or "",
            e.classification or "", names, e.generated_by or "",
            str(e.generated_at)[:19] if e.generated_at else "",
        ])
    for col, width in zip("ABCDEFGHIJKLM", (18, 14, 44, 20, 10, 14, 10, 12, 20, 16, 40, 12, 20)):
        ws.column_dimensions[col].width = width
    buf = BytesIO()
    wb.save(buf)
    buf.seek(0)
    filename = f"SOP培训清单_{date.today().isoformat()}.xlsx"
    return buf, filename
