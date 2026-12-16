"""中转表 bootstrap：在 Base 里建好三张表并把 table_id／field_id 写回配置。

幂等：按业务名找已有的表、按字段名找已有的字段，只补缺的；id 只在变化时经
settings_admin.update_settings 写回（逐键留痕）。所以第二次调用不再创建任何表或字段，
也不产生变更记录。先建表（只带主字段）再逐个加字段——签字/系统字段内联建会报 99992402。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppException
from app.modules.safety import repository
from app.modules.safety.constants import PERSON_TABLE_NAME
from app.modules.safety.feishu.bitable_client import (
    BitableClient,
    FieldSpec,
    open_bitable,
)
from app.modules.safety.schemas import (
    BootstrapIn,
    BootstrapResultOut,
    BootstrapTableOut,
    SafetySettingsIn,
)
from app.modules.safety.service import settings_admin
from app.modules.safety.service.change_log import Operator
from app.modules.safety.service.config import KEY_ACCESS_SETUP_ERROR, load_settings

#: 开发期 Base 名（任务书：可删对象带「M1_」「可删」）；正式环境另起名
DEFAULT_BASE_NAME = "M1_三级培训中转_可删"
#: 回写 id 时变更记录的原因
BOOTSTRAP_REASON = "中转表初始化"


def _text(name: str) -> FieldSpec:
    return FieldSpec(name, 1)


def _date(name: str) -> FieldSpec:
    return FieldSpec(name, 5, field_property={"date_formatter": "yyyy-MM-dd"})


@dataclass(frozen=True, slots=True)
class TableSpec:
    """一张中转表：key 对应设置键 bitable.<key>_table_id；第一个字段随表建为主字段。"""

    key: str
    name: str
    fields: tuple[FieldSpec, ...]


#: 人员档案表（M6 三表合一：一人一行，培训记录＋七个签字＋批准上岗日期全在一条记录）。
#: 平台对签字字段只在取证时写「已取证」态（附件 token 由当事人在表上签字产生）；
#: 换人作废／重置时清空对应点的签字字段（M6 铁律的唯一例外与输入签字清除同源）。
TABLES: tuple[TableSpec, ...] = (
    TableSpec(
        "person",
        PERSON_TABLE_NAME,
        (
            _text("档案编号"),
            _text("姓名"),
            _text("部门"),
            _text("岗位"),
            _date("入职日期"),
            _text("当前级次"),
            _text("总状态"),
            _text("待办提示"),
            # 「员工」人员字段：高级权限下角色「员工」只读「员工」字段包含访问者本人的记录
            FieldSpec("员工", 11),
            _text("公司级培训日"),
            _text("部门级培训日"),
            _text("班组级培训日"),
            _text("公司级状态"),
            _text("部门级状态"),
            _text("班组级状态"),
            FieldSpec("公司级学时", 2),
            FieldSpec("部门级学时", 2),
            FieldSpec("班组级学时", 2),
            _text("公司级考核"),
            _text("部门级考核"),
            _text("班组级考核"),
            _text("公司级培训师"),
            _text("部门级培训师"),
            _text("班组级培训师"),
            _date("公司级完成日"),
            _date("部门级完成日"),
            _date("班组级完成日"),
            # 线上培训（L3-04）：每级一个文本列，位置跟在「完成日」那组列后面；
            # bootstrap 对已有的表只补缺字段（幂等，重复执行不重复建）
            _text("公司级线上培训"),
            _text("部门级线上培训"),
            _text("班组级线上培训"),
            FieldSpec("公司级受教育人签字", 17, ui_type="Signature"),
            FieldSpec("公司级教育人签字", 17, ui_type="Signature"),
            FieldSpec("部门级受教育人签字", 17, ui_type="Signature"),
            FieldSpec("部门级教育人签字", 17, ui_type="Signature"),
            FieldSpec("班组级受教育人签字", 17, ui_type="Signature"),
            FieldSpec("班组级教育人签字", 17, ui_type="Signature"),
            FieldSpec("上岗证签字", 17, ui_type="Signature"),
            _date("批准上岗日期"),
            # 取证证据链靠的系统字段：不建 API 不返回（M0 实测）——签字时间读「最后更新时间」，
            # 修改人只作「谁最后碰了这一行」的参考留档（一人一行后无法按点归属）
            FieldSpec("修改人", 1004),
            FieldSpec("最后更新时间", 1002, field_property={"date_formatter": "yyyy-MM-dd HH:mm"}),
        ),
    ),
)


async def bootstrap(
    db: AsyncSession,
    *,
    payload: BootstrapIn | None = None,
    operator: Operator,
    client: BitableClient | None = None,
) -> BootstrapResultOut:
    """幂等地建好三张中转表并回写 id；client 缺省按 Settings 凭证取（凭证缺失抛 400）。"""
    body = payload or BootstrapIn()
    bitable = client if client is not None else open_bitable()
    settings = await load_settings(db)

    created_base = False
    if body.create_base:
        app_token = await bitable.create_base(body.base_name or DEFAULT_BASE_NAME)
        created_base = True
    elif settings.bitable_app_token:
        app_token = settings.bitable_app_token
    else:
        raise AppException(
            message="未配置中转表 Base：请传 create_base=true 新建，或先在设置里填写 bitable_app_token"
        )

    tables_by_name = {
        table["name"]: str(table["table_id"]) for table in await bitable.list_tables(app_token)
    }
    # 换了 Base，旧 Base 的表 id 一个都不能沿用；「员工」角色是旧 Base 里的，一并作废
    same_base = app_token == settings.bitable_app_token
    patch_values: dict[str, Any] = {"bitable_app_token": app_token}
    if not same_base:
        patch_values["bitable_employee_role_id"] = ""
        patch_values["bitable_signer_role_id"] = ""
    result_tables: list[BootstrapTableOut] = []

    for spec in TABLES:
        configured = settings.bitable_table_ids.get(spec.key, "") if same_base else ""
        table_id = configured if configured in tables_by_name.values() else ""
        created_table = False
        if not table_id:
            # 上次建了表但没来得及回写时，按业务名接上，不重复建表
            table_id = tables_by_name.get(spec.name) or ""
            if not table_id:
                table_id = await bitable.create_table(
                    app_token, spec.name, primary_field=spec.fields[0].field_name
                )
                created_table = True

        existing = {
            str(field["field_name"]): field for field in await bitable.list_fields(app_token, table_id)
        }
        field_ids: dict[str, str] = {}
        created_fields: list[str] = []
        for field in spec.fields:
            found = existing.get(field.field_name)
            if found is None:
                found = await bitable.create_field(app_token, table_id, field)
                created_fields.append(field.field_name)
            field_ids[field.field_name] = str(found["field_id"])

        patch_values[f"bitable_{spec.key}_table_id"] = table_id
        patch_values[f"bitable_{spec.key}_field_ids"] = field_ids
        result_tables.append(
            BootstrapTableOut(
                key=spec.key,
                name=spec.name,
                table_id=table_id,
                field_ids=field_ids,
                created_table=created_table,
                created_fields=created_fields,
            )
        )

    await settings_admin.update_settings(
        db, SafetySettingsIn(**patch_values), operator=operator, reason=BOOTSTRAP_REASON
    )
    if not same_base and settings.access_setup_error:
        # 出错信息说的也是旧 Base；这个键系统写入、不留痕，直接清
        await repository.upsert_raw_settings(db, {KEY_ACCESS_SETUP_ERROR: ""})
    return BootstrapResultOut(app_token=app_token, created_base=created_base, tables=result_tables)
