"""「员工花名册」导出的「备注」列 = 培训人员名单上的员工状态（在岗/产假/病假/事假）。

业务背景：花名册模板最后一列是「备注 Remarks」，数据行那一格原来填的是「人员状态」
（在职/试用期），2026-12-08 起改写名单上维护的「员工状态」；2026-12-11 起员工状态非在岗
（产假/病假/事假）的人不出在花名册上（人数由培训效果评估表的「缺席原因」栏去写），
所以导出的备注恒为「在岗」。此前上传过的自定义模板，备注格里仍是旧标记 {人员状态}，导出时按
同一口径兼容。共享开发库有真实名单，人员全部用随机工号/部门名隔离，断言只围绕自己造的数据。
"""

import zipfile
from datetime import date
from io import BytesIO

from docx import Document
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.hr.models import TrainingRosterProfile
from app.modules.hr.service.roster_generator import generate_roster_sync
from app.modules.hr.service.training_template_registry import get_template_def
from app.modules.hr.service.training_template_store import default_template_bytes
from tests.modules.hr.conftest import _rand

WORK_STATUS_MARKER = "{员工状态}"
LEGACY_MARKER = "{人员状态}"


async def _add_person(
    db_session: AsyncSession, *, name: str, department: str,
    status: str = "在职", work_status: str | None = "在岗",
) -> None:
    """往培训人员名单里放一个人；work_status 传 None 表示不指定（看默认值）。"""
    values = dict(
        employee_number=f"RW{_rand()}", name=name, department=department,
        position="操作工", status=status, hire_date=date(2020, 1, 1), education="本科",
    )
    if work_status is not None:
        values["work_status"] = work_status
    db_session.add(TrainingRosterProfile(**values))
    await db_session.flush()


def _remark_of(content: bytes, name: str) -> str:
    """花名册 docx 里某个姓名所在数据行的「备注」列文字；这个人不在花名册里直接判定失败。"""
    table = Document(BytesIO(content)).tables[0]
    header = [cell.text for cell in table.rows[0].cells]
    column = next(i for i, text in enumerate(header) if text.startswith("备注"))
    # 表尾还有「颁发人/日期 / 编制人/日期」等签字行：按姓名精确命中数据行，不按列位置数
    rows = [row for row in table.rows[1:] if any(cell.text.strip() == name for cell in row.cells)]
    assert rows, f"「{name}」不在花名册里"
    return rows[0].cells[column].text.strip()


def _legacy_template(raw: bytes) -> bytes:
    """把默认模板备注格的 {员工状态} 换回 2026-12 之前的 {人员状态}，模拟当时上传的自定义模板。"""
    out = BytesIO()
    with zipfile.ZipFile(BytesIO(raw)) as source, zipfile.ZipFile(out, "w") as target:
        for info in source.infolist():
            data = source.read(info.filename)
            if info.filename == "word/document.xml":
                assert WORK_STATUS_MARKER.encode() in data
                data = data.replace(WORK_STATUS_MARKER.encode(), LEGACY_MARKER.encode())
            target.writestr(info, data, compress_type=info.compress_type)
    return out.getvalue()


def test_default_template_remark_cell_uses_work_status_marker() -> None:
    """测试目标：仓库默认花名册模板的「备注」格用的是 {员工状态}——模板文件是二进制、
    改标记只能手工改文件，这条用例防它被旧版本盖回去（导出的备注悄悄变回人员状态）。"""
    table = Document(BytesIO(default_template_bytes("roster"))).tables[0]
    header = [cell.text for cell in table.rows[0].cells]
    column = next(i for i, text in enumerate(header) if text.startswith("备注"))
    template_row = table.rows[1].cells[column].text

    assert WORK_STATUS_MARKER in template_row
    assert LEGACY_MARKER not in template_row
    # 上传向导与「可用占位符」都读注册表：新标记在册，旧标记仍被认得（旧模板上传不报「不被识别」）
    template_def = get_template_def("roster")
    assert template_def is not None
    markers = {marker.name: marker for marker in template_def.markers}
    assert markers[WORK_STATUS_MARKER].required is False
    assert LEGACY_MARKER in markers


async def test_export_skips_people_not_on_duty(
    db_session: AsyncSession, client: AsyncClient,
) -> None:
    """测试目标：员工状态非在岗（产假/病假/事假）的人不出在花名册上（2026-12-11 用户口径）；
    人员状态是「试用期」但员工状态在岗的人照常在册，备注写「在岗」。"""
    dept, tag = f"花名册状态部{_rand()}", _rand()
    on_maternity, on_sick, on_leave, probationer = (
        f"产假人{tag}", f"病假人{tag}", f"事假人{tag}", f"试用期人{tag}",
    )
    await _add_person(db_session, name=on_maternity, department=dept, work_status="产假")
    await _add_person(db_session, name=on_sick, department=dept, work_status="病假")
    await _add_person(db_session, name=on_leave, department=dept, work_status="事假")
    await _add_person(db_session, name=probationer, department=dept, status="试用期")

    res = await client.get("/api/v1/hr/roster", params={"department": dept})
    assert res.status_code == 200, res.text

    names_in_roster = {
        cell.text.strip()
        for row in Document(BytesIO(res.content)).tables[0].rows
        for cell in row.cells
    }
    assert on_maternity not in names_in_roster
    assert on_sick not in names_in_roster
    assert on_leave not in names_in_roster
    # 人员状态是「试用期」的人：员工状态默认在岗，照常在册，备注写的是在岗
    assert _remark_of(res.content, probationer) == "在岗"


async def test_export_department_with_nobody_on_duty_is_404(
    db_session: AsyncSession, client: AsyncClient,
) -> None:
    """测试目标：一个部门的人全都不在岗时下载花名册，返回 404 并点名原因——
    不给一份占位符原样露出来的空模板。"""
    dept, tag = f"全员请假部{_rand()}", _rand()
    await _add_person(db_session, name=f"产假人{tag}", department=dept, work_status="产假")
    await _add_person(db_session, name=f"事假人{tag}", department=dept, work_status="事假")

    res = await client.get("/api/v1/hr/roster", params={"department": dept})
    assert res.status_code == 404, res.text
    assert "没有在岗人员" in res.json()["message"]


def test_legacy_marker_template_outputs_the_same_remark() -> None:
    """测试目标：备注格还是旧写法 {人员状态} 的自定义模板（2026-12 之前上传的），
    导出的备注同样是员工状态，不用重新上传模板；没带值的行按默认「在岗」写。"""
    dept = f"旧模板部{_rand()}"
    on_sick, no_status = f"旧模板人{_rand()}", f"无状态人{_rand()}"
    # 元组显式放宽到 roster_generator.generate_roster_sync 的入参类型（list 不变型）
    people: list[tuple[str | None, str | None, str | None, str | None, date | str | None, str | None]] = [
        (on_sick, dept, "女", "本科", date(2020, 1, 1), "病假"),
        (no_status, dept, "男", "大专", date(2021, 5, 1), None),
    ]
    default = default_template_bytes("roster")
    assert LEGACY_MARKER.encode() not in default  # 默认模板已是新写法，下面的「旧模板」才确实是旧写法

    for label, template in (("默认模板", default), ("旧写法模板", _legacy_template(default))):
        doc = generate_roster_sync(people, dept, template_bytes=template).read()
        assert _remark_of(doc, on_sick) == "病假", label
        assert _remark_of(doc, no_status) == "在岗", label
