"""责任书 Base bootstrap：为独立 Base「责任书签署」幂等建出「责任书签字表」并回写 id。

幂等：resp_base_app_token 为空才新建 Base；表按业务名找、字段按字段名补缺，只建缺的；
id 只在有变化时经 settings_admin.update_system_settings 写回（逐键留痕，操作人＝系统）。
所以第二次调用不再创建任何 Base／表／字段，也不产生变更记录。

建表照中转表 bootstrap 的模式：只带主字段「责任书编号」，其余字段逐个 POST fields——
签字/附件/系统字段内联建会报 99992402。
"""

from __future__ import annotations

from dataclasses import dataclass, field

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.safety.constants import (
    RESP_BASE_NAME,
    RESP_FIELD_ATTACHMENT,
    RESP_FIELD_DEPARTMENT,
    RESP_FIELD_MODIFIED_BY,
    RESP_FIELD_NAME,
    RESP_FIELD_RESP_NO,
    RESP_FIELD_SIGNATURE,
    RESP_FIELD_SIGNED_PDF,
    RESP_FIELD_SIGNER,
    RESP_FIELD_TEMPLATE_VERSION,
    RESP_FIELD_UPDATED_AT,
    RESP_FIELD_YEAR,
    RESP_TABLE_NAME,
)
from app.modules.safety.feishu.bitable_client import (
    BitableClient,
    FieldSpec,
    open_bitable,
)
from app.modules.safety.service import settings_admin
from app.modules.safety.service.change_log import Operator
from app.modules.safety.service.config import (
    KEY_RESP_BASE_APP_TOKEN,
    KEY_RESP_TABLE_ID,
    load_settings,
)

#: 回写 id 时变更记录的原因
RESP_BOOTSTRAP_REASON = "责任书表初始化"


def _text(name: str) -> FieldSpec:
    return FieldSpec(name, 1)


#: 责任书签字表的字段清单（名字与顺序照设计文档 §4；第一个字段随表建为主字段）
RESP_FIELDS: tuple[FieldSpec, ...] = (
    _text(RESP_FIELD_RESP_NO),
    FieldSpec(RESP_FIELD_SIGNER, 11),
    _text(RESP_FIELD_NAME),
    _text(RESP_FIELD_DEPARTMENT),
    _text(RESP_FIELD_YEAR),
    _text(RESP_FIELD_TEMPLATE_VERSION),
    FieldSpec(RESP_FIELD_ATTACHMENT, 17),
    FieldSpec(RESP_FIELD_SIGNATURE, 17, ui_type="Signature"),
    FieldSpec(RESP_FIELD_SIGNED_PDF, 17),
    FieldSpec(
        RESP_FIELD_UPDATED_AT, 1002, field_property={"date_formatter": "yyyy-MM-dd HH:mm"}
    ),
    FieldSpec(RESP_FIELD_MODIFIED_BY, 1004),
)


@dataclass(slots=True)
class RespBootstrapResult:
    """一次责任书 bootstrap 的结果；几个「是否」只在这次真的建了对象时为 True。"""

    app_token: str
    table_id: str
    field_ids: dict[str, str] = field(default_factory=dict)
    created_base: bool = False
    created_table: bool = False
    created_fields: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, object]:
        return {
            "app_token": self.app_token,
            "table_id": self.table_id,
            "field_ids": self.field_ids,
            "created_base": self.created_base,
            "created_table": self.created_table,
            "created_fields": self.created_fields,
        }


async def bootstrap(
    db: AsyncSession,
    *,
    operator: Operator,
    client: BitableClient | None = None,
) -> RespBootstrapResult:
    """幂等地建好责任书 Base 与签字表并回写 id；client 缺省按 Settings 凭证取（凭证缺失抛 400）。

    resp_base_app_token 为空时新建 Base「责任书签署」；已配置时直接用（表没了会按业务名
    接回或重建）。中途失败直接抛错：设置里的 id 只在对象真正建成后才回写。
    """
    bitable = client if client is not None else open_bitable()
    settings = await load_settings(db)

    created_base = False
    app_token = settings.resp_base_app_token
    if not app_token:
        app_token = await bitable.create_base(RESP_BASE_NAME)
        created_base = True

    tables_by_name = {
        table["name"]: str(table["table_id"]) for table in await bitable.list_tables(app_token)
    }
    same_base = app_token == settings.resp_base_app_token
    configured = settings.resp_table_id if same_base else ""
    table_id = configured if configured in tables_by_name.values() else ""
    created_table = False
    if not table_id:
        # 上次建了表但没来得及回写时，按业务名接上，不重复建表
        table_id = tables_by_name.get(RESP_TABLE_NAME) or ""
        if not table_id:
            table_id = await bitable.create_table(
                app_token, RESP_TABLE_NAME, primary_field=RESP_FIELD_RESP_NO
            )
            created_table = True

    existing = {
        str(item["field_name"]): item for item in await bitable.list_fields(app_token, table_id)
    }
    field_ids: dict[str, str] = {}
    created_fields: list[str] = []
    for spec in RESP_FIELDS:
        found = existing.get(spec.field_name)
        if found is None:
            found = await bitable.create_field(app_token, table_id, spec)
            created_fields.append(spec.field_name)
        field_ids[spec.field_name] = str(found["field_id"])

    await settings_admin.update_system_settings(
        db,
        {KEY_RESP_BASE_APP_TOKEN: app_token, KEY_RESP_TABLE_ID: table_id},
        operator=operator,
        reason=RESP_BOOTSTRAP_REASON,
    )
    return RespBootstrapResult(
        app_token=app_token,
        table_id=table_id,
        field_ids=field_ids,
        created_base=created_base,
        created_table=created_table,
        created_fields=created_fields,
    )
