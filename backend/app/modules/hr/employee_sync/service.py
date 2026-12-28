"""员工档案多维表格同步服务。

单向：飞书源表 → hr.employees（每天定时全量对账 + 手动同步，无实时事件）。
培训专用的脱敏名单是独立数据集 hr.training_roster_profiles：人员随总表增减、
进名单时按白名单复制一次初值，此后除 status 外字段独立维护、不被同步覆盖。
"""

import asyncio
import json
import logging
from collections import defaultdict
from collections.abc import Awaitable, Iterable, Mapping
from datetime import datetime
from typing import Any, cast
from uuid import UUID, uuid4

from sqlalchemy import ColumnElement, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.hr.employee_sync import bitable_client as bitable
from app.modules.hr.employee_sync.config import (
    DEFAULT_WORK_STATUS,
    KEY_APP_TOKEN,
    KEY_DEPARTURE_TABLE_ID,
    KEY_DEPARTURE_TABLE_NAME,
    KEY_ENABLED,
    KEY_HEADCOUNT_TABLE_ID,
    KEY_HEADCOUNT_TABLE_NAME,
    KEY_LAST_STATS,
    KEY_LAST_SYNC_AT,
    KEY_SOURCE_TABLE_ID,
    KEY_SOURCE_TABLE_NAME,
    ROSTER_FILL_IF_EMPTY_FIELDS,
    ROSTER_FOLLOW_MODE_ALL,
    ROSTER_FOLLOW_MODE_NONE,
    ROSTER_INITIAL_FIELDS,
    ROSTER_MIRRORED_FIELDS,
    ROSTER_ORG_REFRESH_FIELDS,
    ROSTER_WORK_STATUSES,
    TRAINING_ROSTER_FIELDS,
    EmployeeSyncConfig,
    RosterFollowConfig,
    load_config,
    load_roster_follow_config,
    roster_follow_options,
    roster_mirrored_value,
    save_config_values,
)
from app.modules.hr.employee_sync.mapping import (
    COLUMN_MAP,
    _parse_date_like,
    build_option_maps,
    convert_source_fields,
    normalize_cell,
)
from app.modules.hr.employee_sync.report_level import (
    REPORT_LEVEL_FIELD,
    compute_report_level,
)
from app.modules.hr.employee_sync.roster_filters import (
    RosterFieldFilters,
    roster_filter_conditions,
    roster_filter_options,
)
from app.modules.hr.employee_sync.variety_dict import variety_option_pool
from app.modules.hr.employee_sync.variety_scope import (
    roster_visible_condition,
    row_visible,
)
from app.modules.hr.models import (
    DepartureRecord,
    Employee,
    EmployeeTag,
    HeadcountPlan,
    HrDepartment,
    SopPosition,
    TrainingRosterProfile,
)
from app.modules.hr.repository import EmployeeRepository
from app.modules.hr.service import EmployeeService
from app.modules.hr.service.training_department_order import (
    sort_by_training_department,
    sort_training_departments,
)
from app.modules.hr.service.training_roster_order import apply_training_roster_order

logger = logging.getLogger(__name__)


async def sync_roster_follow_fields_best_effort(
    db: AsyncSession,
    *,
    employee_numbers: Iterable[str],
) -> bool:
    """档案直写路径的跟随同步兜底：savepoint 隔离 + 失败仅记日志。

    档案编辑 / 离职办结两条业务路径直接写员工档案，跟随同步若
    遇锁超时或连接故障，不应把业务操作整体回滚成 500（定时对账会兜底修复）。
    """
    try:
        async with db.begin_nested():
            await EmployeeSyncService(db).sync_roster_follow_fields(
                employee_numbers=employee_numbers,
            )
        return True
    except Exception:
        logger.exception(
            "名单跟随同步失败（业务操作不回滚，等定时对账兜底）：%s",
            sorted(set(employee_numbers)),
        )
        return False

_LOCK_KEY = "employee_sync:reconcile_lock"
_LOCK_TTL = 900  # 与定时任务 timeout 一致；批量对账后单轮远小于该值
_ERROR_CAP = 20  # 错误列表上限（防超大 payload）
_CHUNK_SIZE = 50  # 批量落库粒度：批量失败后自动逐行降级，坏行只影响本行
# 只删自己的锁：TTL 过期后锁可能已被下一轮持有，GET+DEL 两步有竞态，用 Lua 保证原子
_RELEASE_LUA = """
if redis.call('get', KEYS[1]) == ARGV[1] then
    return redis.call('del', KEYS[1])
end
return 0
"""
# 离职台账表预取结果：(records, schema)
_DepartureFetch = tuple[list[dict[str, Any]], list[dict[str, Any]]]

# ── 离职人员管理表 → DepartureRecord 字段映射 ──
# 文本列（normalize_cell 直接得到字符串）
_DEPARTURE_TEXT_FIELDS: dict[str, str] = {
    "工号": "employee_number", "姓名": "name", "职级": "rank", "性别": "gender",
    "毕业院校": "school", "专业": "major", "身份证号": "id_card", "籍贯": "native_place",
    "居住地址": "residence_address", "联系电话": "phone",
    "紧急联系人-姓名": "emergency_contact_name",
    "紧急联系人-联系电话": "emergency_contact_phone",
    "紧急联系人-关系": "emergency_contact_relation",
    "任命与岗位调动": "transfer_history", "证书": "certificates",
    "司龄": "company_tenure_at_leave",
}
# 单选列（值是选项ID，需 option_maps 翻译）
_DEPARTURE_SELECT_FIELDS: dict[str, str] = {
    "部门": "department", "岗位": "position", "职务": "duty",
    "岗位职级": "rank_category", "人力资源分析": "status_category",
    "员工性质": "employee_category",
    "学历": "education", "学位类型": "degree_type", "全日制": "classification",
    "民族": "ethnicity", "户口类型": "household_type", "婚姻状况": "marital_status",
    "合同类型": "contract_type", "离职原因": "offboarding_type",
}
# 日期列（毫秒时间戳/文本 → date，东八区语义）
_DEPARTURE_DATE_FIELDS: dict[str, str] = {
    "入职日期": "livo_entry_date", "参加工作时间": "work_start_date",
    "离职日期": "offboarding_date", "身份证有效期": "id_card_expiry",
    "合同开始日期": "contract_start_date", "合同结束日期": "contract_end_date",
}


class SyncInProgressError(Exception):
    """已有一次同步正在执行（手动同步与定时对账共用一把锁）。"""


# 名单的非空列（模型 NOT NULL）：有值的不允许清空；库里本来就是空的原样回传不算改动
ROSTER_REQUIRED_FIELDS: tuple[tuple[str, str], ...] = (
    ("name", "姓名"), ("department", "体现部门"), ("position", "职位"),
)
# 姓名、实际部门 2026-12-10 起恒跟随员工档案（ROSTER_MIRRORED_FIELDS），对所有人都
# 不可改、编辑入参一律忽略（同跟随字段），不再设任何按数据范围区分的只读守卫


class RosterRequiredFieldError(ValueError):
    """把名单上有值的非空列（姓名/体现部门/职位）清空。"""


class RosterInvalidFieldError(ValueError):
    """名单字段收到允许取值以外的值（员工状态只认 在岗/产假/病假/事假）。"""


def config_payload(cfg: EmployeeSyncConfig) -> dict[str, Any]:
    """同步配置的前端展示形态（GET /config 与保存后回显共用）。"""
    return {
        "enabled": cfg.enabled,
        "app_token": cfg.app_token,
        "source_table_id": cfg.source_table_id,
        "source_table_name": cfg.source_table_name,
        "headcount_table_id": cfg.headcount_table_id,
        "headcount_table_name": cfg.headcount_table_name,
        "headcount_ready": cfg.headcount_ready,
        "departure_table_id": cfg.departure_table_id,
        "departure_table_name": cfg.departure_table_name,
        "departure_ready": cfg.departure_ready,
        "is_ready": cfg.is_ready,
        "last_sync_at": cfg.last_sync_at or None,
        "last_stats": cfg.last_stats or None,
    }


def _column_report(field_names: list[str]) -> dict[str, Any]:
    """源表列 ↔ 系统字段的匹配结果（保存配置时反馈给前端）。"""
    mapped = [c for c in field_names if c in COLUMN_MAP]
    ignored = [c for c in field_names if c not in COLUMN_MAP]
    return {
        "mapped": mapped,
        "ignored": ignored,
        "has_employee_number": "工号" in mapped,
        "mapped_count": len(mapped),
    }


def _ensure_required(data: dict[str, Any]) -> None:
    """NOT NULL 字段兜底（与 Excel 上传语义一致：缺失/置空 → 默认值）。

    注意：hire_date 可空，不做兜底——today 兜底只应作用于新建分支
    （repository.upsert_from_bitable 的 insert 侧），否则源表无该列/单元格
    为空时，每轮对账都会把存量员工的入职日期刷成当天。
    """
    if not data.get("department"):
        data["department"] = "未分类"
    if not data.get("position"):
        data["position"] = ""
    if not data.get("name"):
        data["name"] = ""


def _record_id(record: dict[str, Any]) -> str:
    return str(record.get("record_id") or "")


def _record_number(record: dict[str, Any]) -> str:
    """源表记录的工号（单元格归一化并去空白；缺失为空串）。"""
    fields = record.get("fields") or {}
    return str(normalize_cell(fields.get("工号")) or "").strip()


async def roster_department_counts(session: AsyncSession) -> dict[str, int]:
    """员工档案里出现过的体现部门，及名单上属于该部门的人数。

    部门例外按员工档案的部门匹配（名单上的体现部门可能还是旧架构），人数也按档案
    部门统计；「未分类」是同步兜底占位，不算部门。
    """
    rows = (await session.execute(
        select(Employee.department, func.count())
        .select_from(TrainingRosterProfile)
        .join(Employee, Employee.employee_number == TrainingRosterProfile.employee_number)
        .where(
            TrainingRosterProfile.is_deleted.is_(False),
            Employee.is_deleted.is_(False),
            Employee.department.notin_(("", "未分类")),
        )
        .group_by(Employee.department)
    )).all()
    return {name: count for name, count in rows}


async def roster_follow_payload(
    session: AsyncSession, cfg: RosterFollowConfig,
) -> dict[str, Any]:
    """跟随规则接口的载荷：全局字段 + 部门例外 + 按工号例外 + 候选项说明。

    departments 为可选部门清单（员工档案里出现过的部门，已配置的不重复列）；
    已配置的部门带名单上的人数——档案里部门改名或人员调走后规则会匹配不到人，人数为 0 时提示。
    """
    counts = await roster_department_counts(session)
    department_exceptions = [
        {"department": name, "mode": mode, "count": counts.get(name, 0)}
        for name, mode in cfg.department_modes.items()
    ]
    departments = sorted(
        (
            {"name": name, "count": count}
            for name, count in counts.items()
            if name not in cfg.department_modes
        ),
        key=lambda item: str(item["name"]),
    )
    resolved: dict[str, tuple[str, str]] = {}
    if cfg.member_modes:
        rows = (await session.execute(
            select(
                TrainingRosterProfile.employee_number,
                TrainingRosterProfile.name,
                TrainingRosterProfile.department,
            ).where(TrainingRosterProfile.employee_number.in_(list(cfg.member_modes)))
            # 含软删行：离职者的例外保留，重新进入名单时仍生效
        )).all()
        resolved = {number: (name, dept) for number, name, dept in rows}
    exceptions = [
        {
            "employee_number": number,
            "mode": mode,
            "name": resolved.get(number, ("", ""))[0] or None,
            "department": resolved.get(number, ("", ""))[1] or None,
        }
        for number, mode in cfg.member_modes.items()
    ]
    return {
        "fields": sorted(cfg.fields),
        "department_modes": dict(cfg.department_modes),
        "department_exceptions": department_exceptions,
        "departments": departments,
        "member_modes": dict(cfg.member_modes),
        "exceptions": exceptions,
        **roster_follow_options(),
    }


class EmployeeSyncService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.repo = EmployeeRepository(session)
        self.employee_service = EmployeeService(session)

    # ── 并发锁（Redis 不可用时降级为无锁） ──

    async def acquire_lock(self) -> str | None:
        """获取同步锁，返回持锁令牌（None=已有同步在执行）。"""
        token = uuid4().hex
        try:
            from app.core.redis import redis_client

            if await redis_client.set(_LOCK_KEY, token, ex=_LOCK_TTL, nx=True):
                return token
            return None
        except Exception as exc:  # noqa: BLE001
            logger.warning("Redis 不可用，同步不加锁: %s", exc)
            return token

    async def release_lock(self, token: str) -> None:
        try:
            from app.core.redis import redis_client

            # redis-py 的 async/sync 共用类型签名，运行时一定是协程
            await cast(
                Awaitable[Any],
                redis_client.eval(_RELEASE_LUA, 1, _LOCK_KEY, token),
            )
        except Exception:  # noqa: BLE001
            pass

    # ── 绑定配置保存（校验连通 + 列匹配报告） ──

    async def _validate_optional_table(
        self, app_token: str, tables: list[dict[str, Any]], table_id: str,
        label: str, required_columns: tuple[str, ...],
    ) -> str:
        """可选附加表（定编/离职台账）绑定校验：表存在 + 必需列齐 + 应用可读。

        返回表名；失败抛 ValueError（含高级权限的授权指引）。
        """
        matched = next(
            (t for t in tables if str(t.get("table_id")) == table_id), None,
        )
        if matched is None:
            available = "、".join(
                f"{t.get('name')}({t.get('table_id')})" for t in tables[:10]
            )
            raise ValueError(
                f"Base 中不存在{label}数据表 {table_id}。Base 内可用的数据表：{available}",
            )
        table_name = str(matched.get("name") or "")
        try:
            fields = [
                str(f.get("field_name") or "")
                for f in await bitable.list_fields(app_token, table_id)
            ]
        except bitable.BitableAPIError as exc:
            if "RolePermNotAllow" in str(exc):
                raise ValueError(
                    f"应用无「{table_name}」表的读取权限"
                    "（Base 开启了高级权限，应用仅被授权部分数据表）。"
                    "请在 多维表格右上角「···」→ 高级权限 → 协作者管理中，"
                    f"为应用 {bitable.active_app_id()} 勾选该数据表权限。",
                ) from exc
            raise
        missing = [c for c in required_columns if c not in fields]
        if missing:
            raise ValueError(f"{label}表缺少必需列：{'、'.join(missing)}")
        return table_name

    async def save_binding_config(
        self, *, enabled: bool, app_token: str, source_table_id: str,
        headcount_table_id: str = "", departure_table_id: str = "",
    ) -> dict[str, Any]:
        """保存绑定配置：连通性校验、列匹配报告。

        app_token / 各 table_id 需先经 routes 层清洗（容忍粘贴完整链接）。
        定编表、离职台账表为可选附加项：留空即不同步。
        校验失败抛 ValueError（路由层转 400）；返回前端展示 payload。
        """
        if enabled and (not app_token or not source_table_id):
            raise ValueError("启用同步前必须填写 app_token 和源数据表 table_id")

        table_name = ""
        headcount_table_name = ""
        departure_table_name = ""
        column_report: dict[str, Any] = {
            "mapped": [], "ignored": [], "has_employee_number": False, "mapped_count": 0,
        }
        if app_token and (source_table_id or headcount_table_id or departure_table_id):
            try:
                tables = await bitable.list_tables(app_token)
                if not tables:
                    raise ValueError(
                        "应用已是该 Base 协作者，但读不到任何数据表（RolePermNotAllow）。"
                        "多半是 Base 开启了「高级权限」：请在 右上角「···」→ 高级权限 → "
                        f"协作者管理中，为应用 {bitable.active_app_id()} 授予数据表权限"
                        "（可编辑或可管理）；否则请把应用的文档权限改为「可编辑」。",
                    )
                if source_table_id:
                    matched = next(
                        (t for t in tables if str(t.get("table_id")) == source_table_id), None,
                    )
                    if matched is None:
                        available = "、".join(
                            f"{t.get('name')}({t.get('table_id')})" for t in tables[:10]
                        )
                        raise ValueError(
                            f"Base 中不存在数据表 {source_table_id}。Base 内可用的数据表：{available}",
                        )
                    table_name = str(matched.get("name") or "")
                    fields = await bitable.list_fields(app_token, source_table_id)
                    column_report = _column_report(
                        [str(f.get("field_name") or "") for f in fields],
                    )
                    # 缺「工号」列时启用同步会导致下一轮全部记录被跳过，
                    # 而空远端集合会软删全员（培训名单也随之清空）
                    if enabled and not column_report.get("has_employee_number"):
                        raise ValueError(
                            "源数据表缺少「工号」列，无法启用同步（避免全量对账误删员工）",
                        )
                if headcount_table_id:
                    headcount_table_name = await self._validate_optional_table(
                        app_token, tables, headcount_table_id,
                        "定编数", ("部门", "部门定编"),
                    )
                if departure_table_id:
                    departure_table_name = await self._validate_optional_table(
                        app_token, tables, departure_table_id,
                        "离职台账", ("工号", "姓名", "离职日期"),
                    )
            except ValueError:
                raise
            except bitable.BitableAPIError as exc:
                raise ValueError(
                    f"连接飞书多维表格失败：{exc}。"
                    f"请确认该 Base 已共享给应用「{bitable.active_app_id()}」"
                    f"（多维表格右上角「···」→ 添加文档应用，权限选可编辑）。",
                ) from exc

        await save_config_values(self.session, {
            KEY_ENABLED: "true" if enabled else "false",
            KEY_APP_TOKEN: app_token,
            KEY_SOURCE_TABLE_ID: source_table_id,
            KEY_SOURCE_TABLE_NAME: table_name,
            KEY_HEADCOUNT_TABLE_ID: headcount_table_id,
            KEY_HEADCOUNT_TABLE_NAME: headcount_table_name,
            KEY_DEPARTURE_TABLE_ID: departure_table_id,
            KEY_DEPARTURE_TABLE_NAME: departure_table_name,
        })
        await self.session.commit()

        cfg = await load_config(self.session)
        data = config_payload(cfg)
        data["column_report"] = column_report
        return data

    # ── 全量对账：源表 → 本地 ──

    async def reconcile(self, cfg: EmployeeSyncConfig | None = None) -> dict[str, Any]:
        """全量对账（源表 → hr.employees）。

        返回统计 {created, updated, deleted, total, errors}。
        并发冲突抛 SyncInProgressError。
        """
        if cfg is None:
            cfg = await load_config(self.session)
        if not cfg.is_ready:
            return {"skipped": "同步未启用或绑定不完整"}

        token = await self.acquire_lock()
        if token is None:
            raise SyncInProgressError("同步正在执行中，请稍后再试")
        try:
            stats = await self._reconcile_source(cfg)
            await self.session.commit()
            await save_config_values(self.session, {
                KEY_LAST_SYNC_AT: datetime.now().isoformat(timespec="seconds"),
                KEY_LAST_STATS: json.dumps(stats, ensure_ascii=False),
            })
            logger.info("员工档案同步完成: %s", stats)
            return stats
        finally:
            await self.release_lock(token)

    async def _reconcile_source(self, cfg: EmployeeSyncConfig) -> dict[str, Any]:
        """全量对账（源表 + 附加的定编数表 / 离职台账表）。

        定编表、离职表的拉取与源表并行启动：它们不依赖员工对账结果，只是落库
        排在主循环之后。结果延后到消费点才 await——拉取异常在那里原样抛出，
        仍由各自的 SAVEPOINT 块降级为 stats 错误；主流程提前失败/被取消时在
        finally 里取消，不留孤儿任务。
        """
        headcount_fetch: asyncio.Task[list[dict[str, Any]]] | None = (
            asyncio.create_task(
                bitable.list_all_records(cfg.app_token, cfg.headcount_table_id),
            )
            if cfg.headcount_ready
            else None
        )
        departure_fetch: asyncio.Task[_DepartureFetch] | None = (
            asyncio.create_task(self._fetch_departures(cfg))
            if cfg.departure_ready
            else None
        )
        prefetch: list[asyncio.Task[Any]] = [
            task for task in (headcount_fetch, departure_fetch) if task is not None
        ]
        try:
            return await self._reconcile_tables(cfg, headcount_fetch, departure_fetch)
        finally:
            for task in prefetch:
                task.cancel()
            await asyncio.gather(*prefetch, return_exceptions=True)

    async def _reconcile_tables(
        self,
        cfg: EmployeeSyncConfig,
        headcount_fetch: asyncio.Task[list[dict[str, Any]]] | None,
        departure_fetch: asyncio.Task[_DepartureFetch] | None,
    ) -> dict[str, Any]:
        # 源记录与 schema 并行拉取；schema 只拉一次（选项翻译 + 人员状态列判断共用）
        records, schema = await asyncio.gather(
            bitable.list_all_records(cfg.app_token, cfg.source_table_id),
            bitable.list_fields(cfg.app_token, cfg.source_table_id),
        )
        option_maps = await self._build_option_maps(cfg, schema)
        has_status_column = any(
            str(f.get("field_name") or "") == "人员状态" for f in schema
        )

        # 预加载一次员工索引（含软删行）：循环内不再逐行 SELECT。
        # 同步启用期间档案只读（EmployeeService._ensure_employees_writable），
        # 快照不会被并发修改。
        all_rows = (await self.session.execute(select(Employee))).scalars().all()
        by_number = {e.employee_number: e for e in all_rows}
        by_record_id: dict[str, list[Employee]] = defaultdict(list)
        for row in all_rows:
            if row.feishu_record_id:
                by_record_id[row.feishu_record_id].append(row)

        created = updated = 0
        errors: list[str] = []
        remote_record_ids: set[str] = set()
        remote_numbers: set[str] = set()
        reported_missing: set[str] = set()

        async def _reload_employees(numbers: set[str], record_ids: set[str]) -> None:
            """失败回滚会 expire 本批对象；重载索引后再重放。

            异步会话下直接读过期属性会触发 MissingGreenlet，必须先 SELECT 载入。
            回滚只 expire 保存点内改过的对象，范围不超出这批记录涉及的工号与
            record_id（被顶替的旧行按 record_id 找），按此重载即可——坏行再多
            也不会退化成逐行整表重载。
            """
            numbers = {n for n in numbers if n}
            record_ids = {r for r in record_ids if r}
            if not numbers and not record_ids:
                return
            conditions = [Employee.employee_number.in_(sorted(numbers))] if numbers else []
            if record_ids:
                conditions.append(Employee.feishu_record_id.in_(sorted(record_ids)))
            refreshed = (await self.session.execute(
                select(Employee).where(or_(*conditions))
                .execution_options(populate_existing=True)
            )).scalars().all()
            for key in numbers:
                by_number.pop(key, None)
            for key in record_ids:
                by_record_id.pop(key, None)
            # 回滚掉的待插入对象已变游离态：索引只认库里实际存在的行
            by_rid: dict[str, list[Employee]] = defaultdict(list)
            for row in refreshed:
                by_number[row.employee_number] = row
                if row.feishu_record_id in record_ids:
                    by_rid[row.feishu_record_id].append(row)
            by_record_id.update(by_rid)

        async def _apply(record: dict[str, Any]) -> bool | None:
            """应用一条源表记录（纯内存改动），返回是否新建；跳过返回 None。"""
            record_id = _record_id(record)
            fields = record.get("fields") or {}
            if not record_id:
                return None
            # record_id 先入集合：工号临时为空时该记录仍算「源表存在」，
            # 不能把它当已删除而清掉本地员工/培训名单
            remote_record_ids.add(record_id)
            employee_number = _record_number(record)
            if not employee_number:
                # 失败批会逐行重放，同一记录的报错只记一次
                if record_id not in reported_missing:
                    reported_missing.add(record_id)
                    if len(errors) < _ERROR_CAP:
                        errors.append(f"记录 {record_id} 缺少「工号」列，已跳过")
                return None
            remote_numbers.add(employee_number)

            data = convert_source_fields(
                dict(fields), reset_missing=True, option_maps=option_maps,
                has_status_column=has_status_column,
            )
            _ensure_required(data)  # 与 Excel 上传一致：NOT NULL 字段兜底
            employee, is_new = await self.repo.upsert_from_bitable(
                data, record_id, by_number=by_number,
                by_record_id=by_record_id, flush=False,
            )
            if is_new:
                # no_autoflush：否则培训台账查询会把批内积压改动提前冲掉
                with self.session.no_autoflush:
                    # 与手动新建员工一致：自动生成培训台账页与岗位培训记录
                    await self.employee_service._sync_employee_training(employee)
            return is_new

        for start in range(0, len(records), _CHUNK_SIZE):
            chunk = records[start:start + _CHUNK_SIZE]
            chunk_created = chunk_updated = 0
            try:
                # 上一批已 flush，进入 savepoint 时无积压改动；
                # 批尾一次性落库，单批失败整体回滚到 savepoint
                async with self.session.begin_nested():
                    for record in chunk:
                        is_new = await _apply(record)
                        if is_new is True:
                            chunk_created += 1
                        elif is_new is False:
                            chunk_updated += 1
                    await self.session.flush()
            except Exception:  # noqa: BLE001
                # 失败批已被回滚：expire/expunge 掉的对象先重载索引，
                # 再逐行重放恢复「单行失败只跳过本行」的隔离粒度
                await _reload_employees(
                    {_record_number(record) for record in chunk},
                    {_record_id(record) for record in chunk},
                )
                for record in chunk:
                    record_id, number = _record_id(record), _record_number(record)
                    try:
                        async with self.session.begin_nested():
                            is_new = await _apply(record)
                            await self.session.flush()
                    except Exception as exc:  # noqa: BLE001
                        await _reload_employees({number}, {record_id})
                        if len(errors) < _ERROR_CAP:
                            detail = f"工号 {number}" if number else f"记录 {record_id}"
                            errors.append(f"{detail}: {exc}")
                        continue
                    if is_new is True:
                        created += 1
                    elif is_new is False:
                        updated += 1
                continue
            created += chunk_created
            updated += chunk_updated

        deleted = await self._soft_delete_missing(remote_record_ids, remote_numbers)
        await self.employee_service._sync_departments_from_employees()
        roster_added, roster_removed, roster_status_synced = (
            await self.sync_roster_membership()
        )
        # 已设为「跟随档案」的字段按规则覆盖（全局字段 + 按人例外）；未配置即空操作。
        # 独立 SAVEPOINT：跟随同步失败（语句超时/连接故障等）只降级为 stats 错误，
        # 不回滚也不阻断本轮员工档案与名单成员同步（与定编/离职表同一模式）。
        try:
            async with self.session.begin_nested():
                roster_fields_stats = await self.sync_roster_follow_fields()
        except Exception as exc:  # noqa: BLE001
            logger.error("名单跟随字段同步失败（不影响员工档案同步）: %s", exc)
            roster_fields_stats = {"changed": 0, "error": str(exc)}

        # 定编数表：与员工档案同一 Base，一次同步顺带拉取（未绑定则跳过）。
        # 独立 SAVEPOINT：定编表失败（如表级权限未授权）只降级为 stats 错误，
        # 不回滚也不阻断本轮员工档案同步。
        headcount_stats: dict[str, Any] | None = None
        if headcount_fetch is not None:
            try:
                headcount_records = await headcount_fetch
                async with self.session.begin_nested():
                    headcount_stats = await self._reconcile_headcount(headcount_records)
            except Exception as exc:  # noqa: BLE001
                logger.error("定编表同步失败（不影响员工档案同步）: %s", exc)
                headcount_stats = {"error": str(exc)}

        # 离职人员管理表 → 离职台账（hr.departure_records），同一模式
        departure_stats: dict[str, Any] | None = None
        if departure_fetch is not None:
            try:
                departure_records, departure_schema = await departure_fetch
                async with self.session.begin_nested():
                    departure_stats = await self._reconcile_departures(
                        departure_records, departure_schema,
                    )
            except Exception as exc:  # noqa: BLE001
                logger.error("离职台账同步失败（不影响员工档案同步）: %s", exc)
                departure_stats = {"error": str(exc)}

        stats = {
            "created": created, "updated": updated, "deleted": deleted,
            "total": len(records), "errors": errors,
            "roster_added": roster_added,
            "roster_removed": roster_removed,
            "roster_status_synced": roster_status_synced,
            "roster_fields_synced": roster_fields_stats["changed"],
        }
        if headcount_stats is not None:
            stats["headcount"] = headcount_stats
        if departure_stats is not None:
            stats["departures"] = departure_stats
        return stats

    async def _build_option_maps(
        self, cfg: EmployeeSyncConfig, schema: list[dict[str, Any]],
    ) -> dict[str, dict[str, str]]:
        """选项ID→选项名 翻译表：源表 schema 优先，再扫 Base 全表补齐。

        单选值可能是 lookup 引用（如「部门」引用其他表的选项），选项定义
        不在源表 schema 里，需跨表汇总；同名列以源表选项优先。
        schema 为源表 list_fields 结果（调用方已拉取，避免重复请求）。
        """
        maps = build_option_maps(schema)
        table_ids = [
            str(table.get("table_id") or "")
            for table in await bitable.list_tables(cfg.app_token)
            if table.get("table_id") and str(table.get("table_id")) != cfg.source_table_id
        ]
        if not table_ids:
            return maps
        sem = asyncio.Semaphore(5)  # 限并发，避免触发飞书限流

        async def _fetch(table_id: str) -> dict[str, dict[str, str]]:
            async with sem:
                try:
                    return build_option_maps(
                        await bitable.list_fields(cfg.app_token, table_id)
                    )
                except bitable.BitableAPIError as exc:
                    logger.warning("拉取选项定义失败（跳过该表）: %s error=%s", table_id, exc)
                    return {}

        # 各表 schema 并行拉取：串行时 Base 表数 × 单次请求耗时全部叠加
        for other in await asyncio.gather(*(_fetch(tid) for tid in table_ids)):
            for col, mapping in other.items():
                merged = maps.setdefault(col, {})
                for opt_id, name in mapping.items():
                    merged.setdefault(opt_id, name)
        return maps

    async def _soft_delete_missing(
        self, remote_record_ids: set[str], remote_numbers: set[str]
    ) -> int:
        """软删除飞书侧已不存在的同步员工（不动手动创建、从未同步过的行）。"""
        # 防御：空/残缺拉取（权限、分页截断、绑定错表）不得清空全员
        if not remote_record_ids and not remote_numbers:
            logger.error("远端记录集合为空，跳过软删以保护本地员工与培训名单")
            return 0
        result = await self.session.execute(
            select(Employee).where(
                Employee.is_deleted.is_(False),
                Employee.feishu_record_id.is_not(None),
            )
        )
        count = 0
        for employee in result.scalars().all():
            still_remote = (
                employee.feishu_record_id in remote_record_ids
                or (employee.employee_number in remote_numbers)
            )
            if not still_remote:
                employee.is_deleted = True
                count += 1
        if count:
            await self.session.flush()
        return count

    # ── 定编数表同步（员工档案同一 Base 的附加数据表） ──

    @staticmethod
    def _to_int(value: Any) -> int | None:
        """单元格值 → int（飞书数字列返回 number；容错字符串数字）。"""
        if isinstance(value, bool) or value is None:
            return None
        if isinstance(value, (int, float)):
            return int(value)
        text = str(value).strip()
        if not text:
            return None
        try:
            return int(float(text))
        except (TypeError, ValueError):
            return None

    async def _reconcile_headcount(
        self, records: list[dict[str, Any]],
    ) -> dict[str, Any]:
        """定编数表 → hr.headcount_plans（按部门 upsert，部门为业务主键）。

        records 为调用方预取好的源记录（拉取与员工对账并行，见 _reconcile_source）。
        现有人数/缺编不在源表取值：页面用 hr.employees 实时统计，
        手填「现有人数」仅存 source_current_count 供对账。
        """
        today = datetime.now().date()
        existing = (await self.session.execute(
            select(HeadcountPlan)  # 含软删行：复活判断需要
        )).scalars().all()
        by_department = {p.department: p for p in existing}

        created = updated = deleted = 0
        errors: list[str] = []
        remote_departments: set[str] = set()

        for record in records:
            record_id = str(record.get("record_id") or "")
            fields = record.get("fields") or {}
            department = str(normalize_cell(fields.get("部门")) or "").strip()
            if not department:
                if len(errors) < _ERROR_CAP:
                    errors.append(f"定编记录 {record_id or '(无record_id)'} 缺少「部门」，已跳过")
                continue
            remote_departments.add(department)
            quota = self._to_int(normalize_cell(fields.get("部门定编"))) or 0
            plan = by_department.get(department)
            if plan is None:
                plan = HeadcountPlan(department=department)
                self.session.add(plan)
                by_department[department] = plan
                created += 1
            elif plan.is_deleted:
                plan.is_deleted = False
                updated += 1
            else:
                updated += 1
            plan.department_quota = quota
            plan.position_detail = str(
                normalize_cell(fields.get("岗位明细")) or ""
            ).strip()
            plan.sort_order = self._to_int(normalize_cell(fields.get("排序"))) or 0
            plan.source_current_count = self._to_int(
                normalize_cell(fields.get("现有人数"))
            )
            plan.feishu_record_id = record_id or None
            plan.feishu_synced_at = today

        # 软删源表已不存在的部门（空拉取防御：权限/绑错表不得清空全部定编）
        if remote_departments:
            for plan in existing:
                if (
                    not plan.is_deleted
                    and plan.feishu_record_id is not None
                    and plan.department not in remote_departments
                ):
                    plan.is_deleted = True
                    deleted += 1
        else:
            logger.error("定编表拉取结果为空，跳过软删以保护本地定编数据")

        await self.session.flush()
        return {
            "created": created, "updated": updated, "deleted": deleted,
            "total": len(records), "errors": errors,
        }

    # ── 离职人员管理表 → 离职台账（hr.departure_records） ──

    async def _fetch_departures(self, cfg: EmployeeSyncConfig) -> _DepartureFetch:
        """离职表的 (records, schema)；供 _reconcile_source 提前并行拉取。"""
        return (
            await bitable.list_all_records(cfg.app_token, cfg.departure_table_id),
            await bitable.list_fields(cfg.app_token, cfg.departure_table_id),
        )

    async def _reconcile_departures(
        self, records: list[dict[str, Any]], schema: list[dict[str, Any]],
    ) -> dict[str, Any]:
        """离职人员管理表 → hr.departure_records 全量对账。

        records / schema 为调用方预取好的离职表数据（见 _reconcile_source）。
        upsert 认领顺序：先按 feishu_record_id，再按工号（把历史手动建的行
        自动认领合并）；软删仅针对有 record_id 且源表消失的行；空拉取防御
        不清库。cert_sign_* 离职证明签署字段是本地数据，同步不触碰。
        """
        option_maps = build_option_maps(schema)

        today = datetime.now().date()
        existing = (await self.session.execute(
            select(DepartureRecord)  # 含软删行：复活/认领判断需要
        )).scalars().all()
        by_record_id = {
            r.feishu_record_id: r for r in existing if r.feishu_record_id
        }
        by_number = {
            r.employee_number: r for r in existing if r.employee_number
        }

        created = updated = deleted = 0
        errors: list[str] = []
        remote_record_ids: set[str] = set()

        for record in records:
            record_id = str(record.get("record_id") or "")
            fields = record.get("fields") or {}
            data = self._convert_departure_fields(fields, option_maps)
            name = str(data.get("name") or "").strip()
            if not name:
                if len(errors) < _ERROR_CAP:
                    errors.append(f"离职记录 {record_id or '(无record_id)'} 缺少「姓名」，已跳过")
                continue
            remote_record_ids.add(record_id)

            row = by_record_id.get(record_id)
            if row is None:
                # 工号认领：手动建的行（无 record_id）或曾被软删的历史行按工号
                # 合并/复活（保住离职证明签署等本地字段），避免同人重复行
                number = str(data.get("employee_number") or "").strip()
                claimed = by_number.get(number) if number else None
                if claimed is not None and (
                    not claimed.feishu_record_id or claimed.is_deleted
                ):
                    row = claimed
                    claimed.is_deleted = False
                    updated += 1
                else:
                    row = DepartureRecord(name=name)
                    self.session.add(row)
                    by_record_id[record_id] = row
                    if number:
                        by_number[number] = row
                    created += 1
            else:
                if row.is_deleted:
                    row.is_deleted = False
                updated += 1

            # NOT NULL 兜底（与员工同步一致）
            data.setdefault("department", "未分类")
            data.setdefault("position", "")
            for attr, value in data.items():
                setattr(row, attr, value)
            row.feishu_record_id = record_id or None
            row.feishu_synced_at = today

        # 软删源表已删除的行（空拉取防御：权限/绑错表不得清空台账）
        if remote_record_ids:
            for row in existing:
                if (
                    not row.is_deleted
                    and row.feishu_record_id is not None
                    and row.feishu_record_id not in remote_record_ids
                ):
                    row.is_deleted = True
                    deleted += 1
        else:
            logger.error("离职表拉取结果为空，跳过软删以保护本地离职台账")

        await self.session.flush()
        return {
            "created": created, "updated": updated, "deleted": deleted,
            "total": len(records), "errors": errors,
        }

    def _convert_departure_fields(
        self, fields: dict[str, Any], option_maps: dict[str, dict[str, str]],
    ) -> dict[str, Any]:
        """飞书离职表字段 → DepartureRecord ORM 值（仅产出有值字段）。"""
        data: dict[str, Any] = {}
        for column, attr in _DEPARTURE_TEXT_FIELDS.items():
            value = normalize_cell(fields.get(column))
            if isinstance(value, str) and value.strip():
                data[attr] = value.strip()
        for column, attr in _DEPARTURE_SELECT_FIELDS.items():
            value = normalize_cell(fields.get(column))
            if value is None:
                continue
            text = str(value).strip()
            if not text:
                continue
            # 单选原始值是选项ID（normalize 解包后为标量），翻译成选项名
            translated = (option_maps.get(column) or {}).get(text, text)
            data[attr] = translated
        for column, attr in _DEPARTURE_DATE_FIELDS.items():
            value = normalize_cell(fields.get(column))
            parsed = _parse_date_like(value)
            if parsed is not None:
                data[attr] = parsed
        return data

    # ── 培训专用脱敏名单（独立数据集：人员随总表增减，字段独立维护） ──

    async def sync_roster_membership(self) -> tuple[int, int, int]:
        """名单成员随总表（本地有效员工）增减；动态事实字段随总表同步。

        例外原则：status（病假/产假/离职等动态事实）与姓名/实际部门（2026-12-10 起
        恒跟随档案，见 ROSTER_MIRRORED_FIELDS）每轮对账从总表覆盖，人员/部门例外
        挡不住；其余字段独立维护、一律不更新。复活语义：软删过的 profile
        行在员工重新出现时复活并刷新初值（视为一次全新进入名单）。
        返回 (added, removed, status_synced)，status_synced = 状态或恒跟随
        字段有变的行数。
        """
        employees = (await self.session.execute(
            select(Employee).where(Employee.is_deleted.is_(False))
        )).scalars().all()
        profiles = (await self.session.execute(
            select(TrainingRosterProfile)  # 含软删行：复活判断需要
        )).scalars().all()
        profile_by_number = {p.employee_number: p for p in profiles}
        active_numbers = {e.employee_number for e in employees}

        added = removed = status_synced = 0
        for employee in employees:
            profile = profile_by_number.get(employee.employee_number)
            if profile is None:
                self.session.add(self._copy_roster_initial(
                    TrainingRosterProfile(), employee,
                ))
                added += 1
            elif profile.is_deleted:
                # 员工重新出现：复活并刷新初值（视为一次全新进入名单）
                self._copy_roster_initial(profile, employee)
                added += 1
            else:
                # 动态事实随总表同步：人员状态 + 恒跟随字段（姓名、实际部门）；
                # 其余字段独立维护不覆盖
                mirrored = {
                    attr: roster_mirrored_value(attr, getattr(employee, src, None))
                    for attr, src in ROSTER_MIRRORED_FIELDS.items()
                }
                if profile.status != employee.status or any(
                    getattr(profile, attr) != value
                    for attr, value in mirrored.items()
                ):
                    profile.status = employee.status
                    for attr, value in mirrored.items():
                        setattr(profile, attr, value)
                    status_synced += 1
        for profile in profiles:
            if not profile.is_deleted and profile.employee_number not in active_numbers:
                profile.is_deleted = True
                removed += 1
        if added or removed or status_synced:
            await self.session.flush()
        return added, removed, status_synced

    def _copy_roster_initial(
        self, profile: TrainingRosterProfile, employee: Employee,
    ) -> TrainingRosterProfile:
        """从员工行复制名单初值（新进名单 / 复活时刷新）。

        复制字段 = 白名单 + level（level 不外显，但 report_level 分级依赖它）；
        员工状态不在复制之列（档案没有这一列）。姓名同名直取；实际部门档案已无
        同名列（e7c5b1f93a2d 删列），在下面的恒跟随镜像里取档案部门。
        """
        profile.employee_number = employee.employee_number
        for attr in ROSTER_INITIAL_FIELDS:
            setattr(profile, attr, getattr(employee, attr, None))
        # 恒跟随字段镜像（2026-12-10 用户口径：姓名、实际部门按员工档案走）；
        # 实际部门空档案部门兜底「未分类」、姓名兜底空串（见 roster_mirrored_value）
        for attr, src in ROSTER_MIRRORED_FIELDS.items():
            setattr(profile, attr, roster_mirrored_value(
                attr, getattr(employee, src, None),
            ))
        # 员工状态不复制：新进 / 复活（视为全新进入名单）一律回到默认「在岗」
        profile.work_status = DEFAULT_WORK_STATUS
        # 手动顺序号也不跨名单生命周期带过来（同一语义「视为全新进入名单」；
        # 存量行的每轮对账是就地更新，不会走到这、顺序不受同步影响）
        profile.sort_order = None
        # 名单侧 NOT NULL 兜底：员工行部门/职位/姓名缺失时不至于整轮同步崩掉
        if not profile.department:
            profile.department = "未分类"
        if not profile.position:
            profile.position = ""
        if not profile.name:
            profile.name = ""
        profile.is_deleted = False
        return profile

    async def refresh_roster_org_fields(self, *, dry_run: bool = True) -> dict[str, Any]:
        """换数据源后的一次性名单对齐：组织字段从员工档案刷新。

        - 刷新 ROSTER_ORG_REFRESH_FIELDS（部门/职位/学历/日期等跟随档案）；
        - certificates 仅在名单为空时补齐（不覆盖本地编辑；qualifications
          员工表已随新数据源下线，名单侧保留本地值不补齐）；
        - 品种/培训编号/一级培训师/4 个培训字段等一律保留名单本地值；
        - status、姓名、actual_department 不动（恒跟随，由每轮对账自动同步）；
        - 「跟随档案」规则里的手动例外（按工号/按部门）不碰：借调/兼任等
          名单本地维护的行跳过，不被本次刷新覆盖。

        dry_run=True 只统计不落库。返回 {total, changed, field_changes, dry_run}。
        """
        employees = (await self.session.execute(
            select(Employee).where(Employee.is_deleted.is_(False))
        )).scalars().all()
        profiles = (await self.session.execute(
            select(TrainingRosterProfile).where(
                TrainingRosterProfile.is_deleted.is_(False)
            )
        )).scalars().all()
        employee_by_number = {e.employee_number: e for e in employees}
        cfg = await load_roster_follow_config(self.session)

        field_changes: dict[str, int] = {}
        changed_rows = 0
        for profile in profiles:
            employee = employee_by_number.get(profile.employee_number)
            if employee is None:
                continue
            row_changed = False
            # 全部手动（人员例外或部门例外）：名单本地维护，刷新不覆盖
            #（部门例外按员工档案的部门匹配，不是名单上的体现部门）
            if cfg.mode_of(profile.employee_number, employee.department) != ROSTER_FOLLOW_MODE_NONE:
                for attr in ROSTER_ORG_REFRESH_FIELDS:
                    new_value = getattr(employee, attr, None)
                    if getattr(profile, attr, None) != new_value:
                        if not dry_run:
                            setattr(profile, attr, new_value)
                            # 体现部门被刷新：部门内手动顺序号在新部门无意义，作废
                            if attr == "department":
                                profile.sort_order = None
                        field_changes[attr] = field_changes.get(attr, 0) + 1
                        row_changed = True
                for attr in ROSTER_FILL_IF_EMPTY_FIELDS:
                    new_value = getattr(employee, attr, None)
                    if new_value and not getattr(profile, attr, None):
                        if not dry_run:
                            setattr(profile, attr, new_value)
                        field_changes[attr] = field_changes.get(attr, 0) + 1
                        row_changed = True
            if row_changed:
                changed_rows += 1
        if not dry_run and (changed_rows or field_changes):
            await self.session.flush()
        return {
            "total": len(profiles),
            "changed": changed_rows,
            "field_changes": dict(sorted(
                field_changes.items(), key=lambda kv: -kv[1]
            )),
            "dry_run": dry_run,
        }

    async def sync_roster_follow_fields(
        self,
        cfg: RosterFollowConfig | None = None,
        *,
        dry_run: bool = False,
        employee_numbers: Iterable[str] | None = None,
    ) -> dict[str, Any]:
        """名单字段按规则跟随员工档案（全局字段 + 按工号例外）。

        人员状态不在此处理：它恒跟随，由 sync_roster_membership 与离职/复职处维护。
        规则按「工号 + 员工档案里的体现部门」解析：人员例外 > 部门例外 > 全局字段。
        - dry_run=True 只统计不落库（保存规则前预览影响）
        - employee_numbers 非空时只处理这些人（档案编辑后的即时同步）
        返回 {total, changed, field_changes, dry_run}。
        """
        if cfg is None:
            cfg = await load_roster_follow_config(self.session)
        numbers = set(employee_numbers) if employee_numbers is not None else None
        # 没有任何字段跟随（未配置）时是空操作：不查库，每轮对账零开销
        follows_any = (
            cfg.fields
            or ROSTER_FOLLOW_MODE_ALL in cfg.member_modes.values()
            or ROSTER_FOLLOW_MODE_ALL in cfg.department_modes.values()
        )
        if not follows_any or (numbers is not None and not numbers):
            return {"total": 0, "changed": 0, "field_changes": {}, "dry_run": dry_run}

        emp_stmt = select(Employee).where(Employee.is_deleted.is_(False))
        profile_stmt = select(TrainingRosterProfile).where(
            TrainingRosterProfile.is_deleted.is_(False)
        )
        if numbers is not None:
            emp_stmt = emp_stmt.where(Employee.employee_number.in_(sorted(numbers)))
            profile_stmt = profile_stmt.where(
                TrainingRosterProfile.employee_number.in_(sorted(numbers))
            )
        employee_by_number = {
            e.employee_number: e
            for e in (await self.session.execute(emp_stmt)).scalars().all()
        }
        profiles = (await self.session.execute(profile_stmt)).scalars().all()

        field_changes: dict[str, int] = {}
        changed_rows = considered = 0
        for profile in profiles:
            employee = employee_by_number.get(profile.employee_number)
            if employee is None:
                continue
            considered += 1
            row_changed = False
            for attr in cfg.fields_for(profile.employee_number, employee.department):
                new_value = getattr(employee, attr, None)
                # NOT NULL 兜底同初值复制：档案缺体现部门/职位/姓名时不至于写库报错
                if attr == "department" and not new_value:
                    new_value = "未分类"
                elif attr in ("position", "name") and not new_value:
                    new_value = ""
                if getattr(profile, attr, None) != new_value:
                    field_changes[attr] = field_changes.get(attr, 0) + 1
                    row_changed = True
                    if not dry_run:
                        setattr(profile, attr, new_value)
                        # 体现部门被跟随刷新：部门内手动顺序号在新部门无意义，作废
                        if attr == "department":
                            profile.sort_order = None
            if row_changed:
                changed_rows += 1
        if not dry_run and changed_rows:
            await self.session.flush()
        return {
            "total": considered,
            "changed": changed_rows,
            "field_changes": dict(sorted(
                field_changes.items(), key=lambda kv: -kv[1]
            )),
            "dry_run": dry_run,
        }

    async def training_roster(
        self,
        *,
        department: str | None = None,
        keyword: str | None = None,
        page: int = 1,
        page_size: int = 20,
        scoped_departments: set[str] | None = None,
        visible_employee_numbers: frozenset[str] | None = None,
        named_employee_numbers: frozenset[str] = frozenset(),
        named_by_department: Mapping[str, frozenset[str]] | None = None,
        follow_cfg: RosterFollowConfig | None = None,
        filters: RosterFieldFilters | None = None,
    ) -> tuple[list[dict[str, Any]], int]:
        """培训专用脱敏名单：读独立数据集，仅输出白名单字段。

        department 非空时只按体现部门取人（实际部门/兼任部门命中不带入）；
        「厂级」例外——厂级培训取全厂名单，但「未分类」不是体现部门
        （同步兜底占位），不带这类人。
        scoped_departments 非空时按用户数据范围过滤（体现部门或实际部门
        在授权范围内的行），与员工档案/SOP二级表共用「用户多部门访问授权」。
        visible_employee_numbers 非空时按品种限定收窄（部门数据权限的品种限定
        已算好的可见工号集，规则见 variety_scope）。
        named_employee_numbers 是授权里「指定人员」的工号：这些人不受部门范围限制，
        直接放行。named_by_department 是同一批人按授权部门的归档：按部门取人时，这个部门
        这条授权里指定的人算这个部门的成员（兼任人员的体现部门在别处，页签和按部门导出
        仍然带上他）。
        filters 是列头筛选（键见 roster_filters），与部门 / 关键词是「并且」关系。
        返回 (rows, total)。rows 每行 dict 的 key 为 ORM 字段名，
        另带 tags（该人的分类标签名列表）、follow_mode（生效的例外模式，空串 = 无例外）
        与 follow_source（例外来自 member 人员 / department 部门，空串 = 无）。
        follow_cfg 由调用方传入可省一次配置查询。
        """
        stmt = select(TrainingRosterProfile).where(
            TrainingRosterProfile.is_deleted.is_(False)
        )
        count_stmt = select(func.count()).select_from(TrainingRosterProfile).where(
            TrainingRosterProfile.is_deleted.is_(False)
        )
        if department == "厂级":
            conds = [
                TrainingRosterProfile.department.isnot(None),
                TrainingRosterProfile.department != "",
                TrainingRosterProfile.department != "未分类",
            ]
            for cond in conds:
                stmt = stmt.where(cond)
                count_stmt = count_stmt.where(cond)
        elif department:
            dept_cond: ColumnElement[bool] = TrainingRosterProfile.department.ilike(f"{department}%")
            # 这条授权（这个部门）里指定的人算这个部门的成员：部门页签、按部门导出都带上
            dept_named = (named_by_department or {}).get(department)
            if dept_named:
                dept_cond = or_(dept_cond, TrainingRosterProfile.employee_number.in_(dept_named))
            stmt = stmt.where(dept_cond)
            count_stmt = count_stmt.where(dept_cond)
        if scoped_departments is not None:
            scope_cond: ColumnElement[bool] = or_(
                TrainingRosterProfile.department.in_(scoped_departments),
                TrainingRosterProfile.actual_department.in_(scoped_departments),
            )
            if named_employee_numbers:
                scope_cond = or_(
                    scope_cond,
                    TrainingRosterProfile.employee_number.in_(named_employee_numbers),
                )
            stmt = stmt.where(scope_cond)
            count_stmt = count_stmt.where(scope_cond)
        if visible_employee_numbers is not None:
            variety_cond = roster_visible_condition(visible_employee_numbers)
            stmt = stmt.where(variety_cond)
            count_stmt = count_stmt.where(variety_cond)
        if keyword:
            like = f"%{keyword}%"
            cond = or_(
                TrainingRosterProfile.name.ilike(like),
                TrainingRosterProfile.employee_number.ilike(like),
            )
            stmt = stmt.where(cond)
            count_stmt = count_stmt.where(cond)
        for cond in roster_filter_conditions(filters):
            stmt = stmt.where(cond)
            count_stmt = count_stmt.where(cond)

        total = (await self.session.execute(count_stmt)).scalar() or 0
        # 部门按培训系统的部门顺序分组、部门内按职位由高到低（报表用职级 → 小组 → 组长在前 → 职级 → 工号）：
        # 名单页、下载名单、花名册共用这个顺序，规则见 training_roster_order
        stmt = apply_training_roster_order(stmt).offset((page - 1) * page_size).limit(page_size)
        profiles = (await self.session.execute(stmt)).scalars().all()
        tags_by_employee = await self._roster_tags([p.employee_number for p in profiles])
        if follow_cfg is None:
            follow_cfg = await load_roster_follow_config(self.session)
        # 部门例外按员工档案的部门匹配；没有部门例外时不查（未配置零开销）
        dept_by_number = (
            await self._employee_departments([p.employee_number for p in profiles])
            if follow_cfg.department_modes else {}
        )

        rows = []
        for profile in profiles:
            row: dict[str, Any] = {}
            for _label, attr in TRAINING_ROSTER_FIELDS.items():
                row[attr] = getattr(profile, attr, None)
            # 报表用职级：按职级+岗位类别+职务即时计算
            #（原始「级别」不在脱敏白名单内，不外显）
            row[REPORT_LEVEL_FIELD] = compute_report_level(
                profile.level, profile.duty, profile.job_category,
            )
            row["tags"] = tags_by_employee.get(profile.employee_number, [])
            employee_department = dept_by_number.get(profile.employee_number)
            row["follow_mode"] = follow_cfg.mode_of(
                profile.employee_number, employee_department,
            )
            row["follow_source"] = follow_cfg.source_of(
                profile.employee_number, employee_department,
            )
            rows.append(row)
        # 学校/专业（迁移只加列不回填，仓库规则）：NULL = 从未填写，按工号回查员工档案
        # 兜底显示；空串 = 编辑时明确清空，保持空串不回落（2026-12-21 评审口径）
        if rows:
            from app.modules.hr.service.training_person import load_archive_supplements

            supplements = await load_archive_supplements(
                self.session,
                [str(r.get("employee_number") or "") for r in rows],
            )
            for r in rows:
                sup = supplements.get(str(r.get("employee_number") or ""))
                if r.get("school") is None:
                    r["school"] = sup.school if sup else None
                if r.get("major") is None:
                    r["major"] = sup.major if sup else None
        return rows, total

    async def training_roster_filter_options(
        self, *, scoped_departments: set[str] | None = None,
        visible_employee_numbers: frozenset[str] | None = None,
        named_employee_numbers: frozenset[str] = frozenset(),
    ) -> dict[str, list[str]]:
        """名单页列头筛选的下拉选项：各可筛选列在名单上出现过的取值（数据范围与名单列表同口径）。"""
        return await roster_filter_options(
            self.session, scoped_departments=scoped_departments,
            visible_employee_numbers=visible_employee_numbers,
            named_employee_numbers=named_employee_numbers,
        )

    async def _employee_departments(self, employee_numbers: list[str]) -> dict[str, str]:
        """工号 → 员工档案里的体现部门（部门例外按它匹配，不是名单上的部门）。"""
        if not employee_numbers:
            return {}
        rows = (await self.session.execute(
            select(Employee.employee_number, Employee.department)
            .where(
                Employee.employee_number.in_(employee_numbers),
                Employee.is_deleted.is_(False),
            )
        )).all()
        return {number: department for number, department in rows}

    async def training_roster_departments(
        self, *, scoped_departments: set[str] | None = None,
        named_by_department: Mapping[str, frozenset[str]] | None = None,
    ) -> list[dict[str, Any]]:
        """培训取人用的部门清单：名单上出现过的体现部门（有非离职人员的），按培训顺序排。

        培训管理里「选部门带人」的下拉（培训通知、台账新建、资料下载、SOP 培训…）
        都取它而不是部门表：受训名单按名单的体现部门取人，部门表里的部门名在名单上
        可能根本没有（新旧组织架构并存），选了带不出人。
        返回 [{department, member_count}]（member_count = 该体现部门的非离职人数）。
        scoped_departments 非空时只列授权部门本身（体现部门在授权范围内）：这批下拉选了
        部门之后，下载 / 写入都按部门名做范围校验（resolve_export_department /
        ensure_dept_writable），把「实际部门在范围内、体现部门不在」的部门列出来会
        能选不能下（2026-12-10 用户口径「收紧下拉」）；名单页仍按体现部门或实际部门
        的口径展示人，两处口径就此分开。
        named_by_department 是授权「指定人员」按授权部门的归档：指定的人算这条授权部门的
        成员，人数并进这个部门（体现部门本来就是它的人不重复数），清单里没有这个部门时补上。
        """
        conds = [
            TrainingRosterProfile.is_deleted.is_(False),
            TrainingRosterProfile.status != "离职",
            TrainingRosterProfile.department.isnot(None),
            TrainingRosterProfile.department != "",
        ]
        if scoped_departments is not None:
            conds.append(TrainingRosterProfile.department.in_(scoped_departments))
        rows = (await self.session.execute(
            select(TrainingRosterProfile.department, func.count().label("member_count"))
            .where(*conds)
            .group_by(TrainingRosterProfile.department)
            .order_by(TrainingRosterProfile.department)
        )).all()
        counts: dict[str, int] = {department: count for department, count in rows}
        for dept, extra in (await self._named_people_outside_department(named_by_department)).items():
            counts[dept] = counts.get(dept, 0) + extra
        # 顺序用培训系统的部门顺序；不在顺序表里的部门保持名称序排在后面
        ordered = sort_by_training_department(counts.items(), key=lambda row: row[0])
        return [{"department": department, "member_count": count} for department, count in ordered]

    async def _named_people_outside_department(
        self, named_by_department: Mapping[str, frozenset[str]] | None,
    ) -> dict[str, int]:
        """各授权部门指定的人里，体现部门不在这个部门的人数（这些人在上面按体现部门的计数里没算到）。"""
        if not named_by_department:
            return {}
        numbers = [n for people in named_by_department.values() for n in people]
        rows = (await self.session.execute(
            select(TrainingRosterProfile.employee_number, TrainingRosterProfile.department).where(
                TrainingRosterProfile.employee_number.in_(numbers),
                TrainingRosterProfile.is_deleted.is_(False),
                TrainingRosterProfile.status != "离职",
            )
        )).all()
        department_of = {number: department for number, department in rows}
        return {
            dept: extra
            for dept, people in named_by_department.items()
            # 一个都没有（指定的人已离职 / 不在名单）就不建这一项，免得下拉里多出一个 0 人的部门
            if (extra := sum(1 for n in people if department_of.get(n) not in (None, dept)))
        }

    async def training_roster_edit_options(self) -> dict[str, Any]:
        """名单编辑弹窗的选项：部门下拉 = 部门表的全部部门，职位下拉 = SOP 目录「岗位目录」里
        的全部在用岗位，品种 / 兼任品种下拉 = 启用品种字典 ∪ 名单存量值（见 variety_dict）。

        职位读岗位目录、不读人事的职位表（2026-12-17 用户口径：培训独立于人事，培训系统的
        岗位以后都在 SOP 目录「岗位目录」里增删改，与招聘、编制互不相干）；存量职位用
        岗位目录页的「从人事岗位导入」一次性复制进岗位目录。岗位被删后名单上的人保留原来的
        职位名（自由删，不拦），改名则连带改名单（见 sop_directory.rename_sop_position）。
        全量、不按数据范围过滤：数据范围只管培训管理员「能改谁」，不管「能改成什么」——
        体现部门可以改成任何部门，下拉里选不到就改不了（2026-12-09 用户口径）。部门表 /
        岗位目录自己的接口按范围收敛，部门表还要组织架构读权限，纯培训角色调不通，
        所以名单编辑单独给一份。只返回名称，不带板块、编制等信息。
        返回 {"departments": [部门名], "positions": [{"department", "name"}],
        "varieties": [品种]}；部门按培训顺序排，品种按名称排。
        """
        # 同一顺序位的新旧部门名（并列）保持部门表自己的先后，与组织架构的部门接口一致，
        # 名单页的部门页签顺序不因为换了数据源而变
        department_names = (await self.session.execute(
            select(HrDepartment.name)
            .where(HrDepartment.is_deleted.is_(False))
            .order_by(HrDepartment.created_at)
        )).scalars().all()
        # 同一部门内沿用岗位目录自己的排序，按「部门 + 岗位」去重
        position_rows = (await self.session.execute(
            select(SopPosition.department, SopPosition.name, SopPosition.sort_order)
            .where(SopPosition.is_deleted.is_(False))
            .order_by(SopPosition.department, SopPosition.sort_order, SopPosition.name)
        )).all()
        positions: list[dict[str, str]] = []
        seen: set[tuple[str, str]] = set()
        for department, name, _sort_order in sort_by_training_department(
            position_rows, key=lambda row: row[0],
        ):
            if (department, name) not in seen:
                seen.add((department, name))
                positions.append({"department": department, "name": name})
        return {
            "departments": sort_training_departments(department_names),
            "positions": positions,
            # 品种下拉 = 启用品种字典 ∪ 名单存量值（见 variety_dict）
            "varieties": await variety_option_pool(self.session),
        }

    async def _roster_tags(self, employee_numbers: list[str]) -> dict[str, list[str]]:
        """名单在页人员的分类标签，一次 IN 查询带回（页面不再逐行补查）。

        不限创建人：与 /employee-tags/by-employee 同口径（转培训自动打上的标签也要显示）。
        """
        if not employee_numbers:
            return {}
        rows = (await self.session.execute(
            select(EmployeeTag.employee_number, EmployeeTag.tag_name)
            .where(
                EmployeeTag.employee_number.in_(employee_numbers),
                EmployeeTag.is_deleted.is_(False),
            )
            .order_by(EmployeeTag.created_at, EmployeeTag.tag_name)
        )).all()
        tags: dict[str, list[str]] = {}
        for employee_number, tag_name in rows:
            # 各创建人的同名标签并存（2026-12-22 索引按创建人隔离）：名单上只显示一次
            if tag_name not in tags.setdefault(employee_number, []):
                tags[employee_number].append(tag_name)
        return tags

    async def update_roster_entry(
        self, employee_number: str, data: dict[str, Any],
        scoped_departments: set[str] | None = None,
        scoped_varieties: dict[str, frozenset[str]] | None = None,
        named_employee_numbers: frozenset[str] = frozenset(),
        updated_by: UUID | None = None,
    ) -> TrainingRosterProfile:
        """编辑名单条目（工号不可改；仅接受白名单字段）。

        scoped_departments 非空（数据范围受限的培训管理员）时：
        - 只能编辑授权部门的人员——数据范围只管「能改谁」；
        - 改成的体现部门不按范围拦（2026-12-09 用户口径：培训管理员保留修改培训人员名单的
          功能，可以把人改到任何部门，改出授权范围后这个人就不在其名单里了）。
        scoped_varieties 非空（授权带品种限定）时再按行可见规则拦（与名单列表同一规则）。
        named_employee_numbers 是授权里「指定人员」：这些人两道范围校验都放行。
        姓名、实际部门恒跟随档案（2026-12-10 用户口径），对谁都不可改、入参一律忽略。
        清空有值的非空列（姓名/体现部门/职位）抛 RosterRequiredFieldError；
        员工状态取值不合法抛 RosterInvalidFieldError。
        """
        profile = (await self.session.execute(
            select(TrainingRosterProfile).where(
                TrainingRosterProfile.employee_number == employee_number,
                TrainingRosterProfile.is_deleted.is_(False),
            )
        )).scalar_one_or_none()
        if profile is None:
            raise ValueError(f"名单中不存在工号 {employee_number}")
        if employee_number not in named_employee_numbers:
            if scoped_departments is not None and not any(
                d in scoped_departments
                for d in (profile.department, profile.actual_department) if d
            ):
                raise PermissionError(f"数据范围限制：仅可操作授权部门（{profile.department}）")
            if scoped_varieties and not row_visible(
                department=profile.department,
                actual_department=profile.actual_department,
                variety=profile.variety,
                concurrent_variety=profile.concurrent_variety,
                scoped_departments=frozenset(scoped_departments or set()),
                restrictions=scoped_varieties,
                # 名单页编辑 = 管理口径：限定里选了「——」时没填品种的人也可以被改品种/改体现部门
                dash_matches_none=True,
            ):
                raise PermissionError("数据范围限制：仅可操作授权品种关联的人员")
        # status 随总表自动同步，不开放手动编辑（改了也会被下轮对账覆盖）；
        # 实际部门同理——恒跟随档案部门，对谁都忽略（2026-12-10 用户口径）；
        # 已设为「跟随档案」的字段同理（人员例外 > 部门例外 > 全局规则）；
        # level 不在白名单（不外显）但允许编辑——report_level 分级输入
        follow_cfg = await load_roster_follow_config(self.session)
        # 部门例外按员工档案的部门匹配（不是名单上的体现部门）；没有部门例外时不查
        employee_department = None
        if follow_cfg.department_modes:
            employee_department = (
                await self._employee_departments([employee_number])
            ).get(employee_number)
        allowed = (
            (set(TRAINING_ROSTER_FIELDS.values()) | {"level"})
            - {"employee_number", "status"}
            - set(ROSTER_MIRRORED_FIELDS)
            - set(follow_cfg.fields_for(employee_number, employee_department))
        )
        applied = {key: value for key, value in data.items() if key in allowed}
        # 学校/专业：显式清空 = 明确清空（存空串，显示/导出不回落档案）；
        # NULL 未提交（exclude_unset 已过滤）才是「从未填写」，读路径按工号回查档案兜底
        for key in ("school", "major"):
            if key in applied and applied[key] is None:
                applied[key] = ""
        # 非空列收到空值（前端把空串转成 null，直接写库会 NotNullViolation）：
        # 库里有值 → 拒绝清空；库里本来就是空（进名单时档案缺职位，_copy_roster_initial
        # 兜底写了空串，如未分类人员）→ 编辑弹窗整行回传时不算改动，跳过即可——
        # 否则这些人改任何字段都会被「职位不能为空」拦下
        for key, label in ROSTER_REQUIRED_FIELDS:
            if key not in applied or str(applied[key] or "").strip():
                continue
            if str(getattr(profile, key) or "").strip():
                raise RosterRequiredFieldError(f"{label}不能为空")
            del applied[key]
        # 员工状态只认 在岗/产假/病假/事假，也不能为空（NOT NULL 列）
        if "work_status" in applied and applied["work_status"] not in ROSTER_WORK_STATUSES:
            value = applied["work_status"]
            raise RosterInvalidFieldError(
                "员工状态不能为空" if not str(value or "").strip()
                else f"未知的员工状态：{value}（只支持：{'、'.join(ROSTER_WORK_STATUSES)}）"
            )
        # 写入的体现部门值不按数据范围拦：上面已按条目现在的部门校验过「能改谁」，整行回传的
        # 部门值也不能按范围拦——实际部门本来就在授权范围外的人，否则连别的字段都存不了
        original_department = profile.department
        for key, value in applied.items():
            setattr(profile, key, value)
        # 改了体现部门：部门内手动顺序号作废（顺序号只在所属部门内有意义），
        # 这个人在新部门按 NULL 排末尾，由新部门的人再调整
        if "department" in applied and applied["department"] != original_department:
            profile.sort_order = None
        if updated_by:
            profile.updated_by = updated_by
        await self.session.flush()
        return profile

    async def reorder_roster_entries(
        self,
        department: str,
        employee_numbers: list[str] | None,
        *,
        reset: bool = False,
        unrestricted: bool = False,
        updated_by: UUID | None = None,
    ) -> dict[str, Any]:
        """保存某个部门的手动顺序（名单页「调整顺序」抽屉），或恢复自动序。

        仅全量数据范围可调：数据范围受限的培训管理员看不到整部门名单，提交的
        只是子集——快照是整部门 1..N，子集参与会与其余行的旧编号错位。
        department 是名单页部门页签的体现部门，取人口径与列表一致（前缀匹配）。

        reset=True：该部门所有未软删行的 sort_order 置 NULL，回到职位自动序。
        否则按提交顺序写 1..N（宽容处理，不因打开抽屉到保存之间的并发变动让
        用户白拖一场）：
        - 不属于该部门的工号（已改部门 / 已不在名单）跳过、计入 skipped；
        - 该部门有而提交列表没有的行（期间新同步进来的）追加在末尾、
          彼此保持当前查询顺序，计入 appended。
        返回 {updated, skipped, appended}（reset 时三者皆 0）。
        """
        if not unrestricted:
            raise PermissionError("数据范围限制：调整名单顺序需要人事数据范围为「全部」")
        if not str(department or "").strip():
            raise ValueError("请先选择部门")
        stmt = (
            select(TrainingRosterProfile)
            .where(TrainingRosterProfile.is_deleted.is_(False))
            .where(TrainingRosterProfile.department.ilike(f"{department}%"))
        )
        profiles = (await self.session.execute(
            apply_training_roster_order(stmt)
        )).scalars().all()
        if reset:
            for profile in profiles:
                profile.sort_order = None
                if updated_by:
                    profile.updated_by = updated_by
            await self.session.flush()
            return {"updated": 0, "skipped": 0, "appended": 0}
        if not employee_numbers:
            raise ValueError("调整顺序至少要包含一名人员")
        numbers = [n for n in (s.strip() for s in employee_numbers) if n]
        if len(set(numbers)) != len(numbers):
            raise ValueError("提交的工号列表里有重复，请刷新后重试")
        by_number = {p.employee_number: p for p in profiles}
        ordered: list[TrainingRosterProfile] = []
        submitted: set[str] = set()
        for number in numbers:
            profile = by_number.get(number)
            if profile is not None:
                ordered.append(profile)
                submitted.add(number)
        appended = [p for p in profiles if p.employee_number not in submitted]
        ordered.extend(appended)
        for index, profile in enumerate(ordered, start=1):
            profile.sort_order = index
            if updated_by:
                profile.updated_by = updated_by
        await self.session.flush()
        return {
            "updated": len(ordered) - len(appended),
            "skipped": len(numbers) - len(ordered) + len(appended),
            "appended": len(appended),
        }
