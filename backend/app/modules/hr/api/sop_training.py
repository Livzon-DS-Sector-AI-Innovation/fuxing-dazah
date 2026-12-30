"""SOP 培训文件登记表 + 各部二级表路由（HTTP 层）。

业务逻辑见 service/sop_training.py：登记表增删改查与导出、提交并飞书通知、
二级表同步与材料生成、分类人员查询等均由 service 层实现。

登记认领（2026-12-24 口径，取代 12-22 的品种场次互相屏蔽）：二级表条目按登记认领人
归属——受限管理员看得到授权部门的全部公共条目（空壳/全量账号登记的/存量无归属的）和
自己登记的，其他受限管理员认领的条目看不见也碰不得（列表/导出/合并材料/满分设置
同口径），认领人账号软删后条目重归公共；品种限定只收窄「人」（名单屏蔽/选人池/材料
与台账收窄），不再参与条目可见性。分场次整批保存不删对方条目、乐观锁只比对可见条目、
自动编号给看不见的占名让位；直达接口（条目编辑/删除/题目/写台账）对别人认领的条目
403；一键写台账只写可见条目。全量数据权限账号零变化。
"""
from datetime import date
from typing import Any
from urllib.parse import quote
from uuid import UUID

from fastapi import APIRouter, Body, Depends, HTTPException, Query
from fastapi.responses import JSONResponse, StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.response import success_response
from app.modules.hr.deps import HrAccessContext, get_hr_scope
from app.modules.hr.service import sop_training as svc

router = APIRouter(tags=["HR-SOP培训"])


# ─── 登记表 ───


async def _ensure_record_manageable(
    session: AsyncSession, record_id: UUID, hr_scope: HrAccessContext,
) -> None:
    """登记记录编辑类操作门禁（2026-12-24「A 不可以修改 B 创建的登记」）。

    创建人本人或全量数据权限可操作；其余（含同部门其他人）403。适用于编辑、删除、
    转培训（提交会向所有涉及部门的培训管理员群发通知、影响各部门二级表）、存题、
    转训通知。生成材料/写台账不属编辑，走各自权限码 + service 里的范围校验。
    """
    from app.core.exceptions import ForbiddenException, NotFoundException
    from app.modules.hr.models import SopTrainingRecord

    record = await session.get(SopTrainingRecord, record_id)
    if record is None or record.is_deleted:
        raise NotFoundException("培训文件登记记录", str(record_id))
    if hr_scope.is_unrestricted:
        return
    if not svc.is_record_creator(hr_scope, record):
        raise ForbiddenException("只有登记创建人（或全量数据权限账号）可以操作这条登记")
    if record.creator_user_id is None:
        # 存量行没有认领人、按 created_by 姓名兜底比对（review 8）：同名多账号可能误判为
        # 创建人，姓名兜底只作放行辅助——这类行同时保留原来的发起部门范围校验，不替代范围门禁
        hr_scope.ensure_can_access_department(record.initiator_department)



@router.get("/sop-training-records/years", summary="登记年份列表")
async def list_sop_record_years(
    session: AsyncSession = Depends(get_db),
) -> JSONResponse:
    return success_response(data=await svc.list_sop_record_years(session))


@router.get("/sop-training-records/dept-trainers", summary="按部门查一级培训师（被培训人员）")
async def sop_record_dept_trainers(
    departments: list[str] = Query(..., description="部门列表"),
    session: AsyncSession = Depends(get_db),
) -> JSONResponse:
    """选择培训涉及部门后，自动关联各对应部门的一级培训师（即被培训人员）。"""
    return success_response(data=await svc.sop_record_dept_trainers(session, departments))


@router.get("/sop-training-records", summary="培训文件登记表列表")
async def list_sop_records(
    year: str | None = Query(None, description="年份筛选"),
    color: str | None = Query(None, description="变更类型筛选：新增/撤销/修改（多选行按包含匹配）"),
    keyword: str | None = Query(None, description="文件名称/编号关键词"),
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    return success_response(
        data=await svc.list_sop_records(session, hr_scope, year, color, keyword),
    )


@router.post("/sop-training-records", summary="登记培训文件（保存为草稿）")
async def create_sop_record(
    payload: dict[str, Any],
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    """登记培训文件，默认保存为草稿；点「提交/通知」后才生成二级表并通知各部门培训管理员。

    带 files（[{file_name, file_no}]）时为合并登记：一条记录含多份文件，
    file_name/file_no 存「；」连接的展示串，结构化访问走 files。
    """
    return success_response(
        data=await svc.create_sop_record(session, hr_scope, payload),
        message="已保存草稿", status_code=201,
    )


@router.post("/sop-training-records/{record_id}/submit", summary="提交并通知")
async def submit_sop_record(
    record_id: UUID,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    """转培训：自动收录到相关部门二级表，并飞书通知对应培训管理员（返回通知名单）。"""
    await _ensure_record_manageable(session, record_id, hr_scope)
    data, message = await svc.submit_sop_record(session, record_id)
    return success_response(data=data, message=message)


@router.get("/sop-training-records/{record_id}/training-admins", summary="登记记录涉及的培训管理员预览")
async def get_record_training_admins(
    record_id: UUID,
    session: AsyncSession = Depends(get_db),
) -> JSONResponse:
    """转培训前的确认清单：返回涉及部门的培训管理员姓名列表。"""
    return success_response(data=await svc.get_record_training_admins(session, record_id))


@router.get("/sop-training-records/{record_id}/transfer-notify-preview", summary="转训通知预览：各部门待转训内容与培训管理员")
async def preview_transfer_notify(
    record_id: UUID,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    """「通知转训」确认清单：这条登记下还没写台账的部门/场次 + 各部门培训管理员
    （含飞书可达性预检）。对照厂级 cascade-notify-preview 同构实现。"""
    await _ensure_record_manageable(session, record_id, hr_scope)
    from app.modules.hr.service import sop_training_notify as notify_svc

    return success_response(data=await notify_svc.preview_transfer_notify(session, record_id, hr_scope))


@router.post("/sop-training-records/{record_id}/transfer-notify", summary="飞书通知各部门培训管理员转训")
async def send_transfer_notify(
    record_id: UUID,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    """登记创建人随时重新下发转训提醒：按部门汇总待转训场次，飞书卡片通知各部门
    培训管理员（一人管多部门合并一条）。可重复发送。"""
    await _ensure_record_manageable(session, record_id, hr_scope)
    from app.modules.hr.service import sop_training_notify as notify_svc

    return success_response(data=await notify_svc.send_transfer_notify(session, record_id, hr_scope))


@router.put("/sop-training-records/{record_id}", summary="编辑登记记录")
async def update_sop_record(
    record_id: UUID,
    payload: dict[str, Any],
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    await _ensure_record_manageable(session, record_id, hr_scope)
    await svc.update_sop_record(session, record_id, payload)
    return success_response(message="已更新")


@router.put("/sop-training-records/{record_id}/questions", summary="登记表考核题目（12-17 生成材料选题赋分）：null=按文件编号自动带出，列表=存这套")
async def set_sop_record_questions(
    record_id: UUID,
    payload: dict[str, Any],
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    """登记表的考核题目与分值按记录存快照：在生成材料弹窗的选题里赋分后保存。
    之后全套材料/二级表材料/写台账优先用这套题与分值（重新定稿按新题目与分值）。

    数据范围与编辑/删除登记同口径（2026-12-24 起按创建人判）：只有登记创建人和
    全量数据权限账号可以改快照。"""
    await _ensure_record_manageable(session, record_id, hr_scope)
    questions = payload.get("questions")
    if questions is not None and not isinstance(questions, list):
        raise HTTPException(400, "questions 需为题目列表或 null")
    data = await svc.set_sop_record_questions(session, hr_scope, record_id, questions)
    return success_response(data=data, message="考核题目已保存")


@router.delete("/sop-training-records/{record_id}", summary="删除登记记录")
async def delete_sop_record(
    record_id: UUID,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    await _ensure_record_manageable(session, record_id, hr_scope)
    await svc.delete_sop_record(session, record_id)
    return success_response(message="已删除")


@router.get("/sop-training-records/export", summary="导出培训文件登记表（对齐模板）")
async def export_sop_records(
    year: str | None = Query(None, description="年份筛选"),
    session: AsyncSession = Depends(get_db),
) -> StreamingResponse:
    """导出对齐 010版 登记表版式的 Excel（含颜色标注：黄=新增/灰=撤销/红=修改）。"""
    buf, filename = await svc.export_sop_records(session, year)
    return StreamingResponse(
        buf,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f"attachment; filename*=utf-8''{quote(filename)}"},
    )


# ─── 各部二级表 ───


@router.get("/sop-training-entries", summary="SOP培训二级表列表")
async def list_sop_entries(
    record_id: str | None = Query(None, description="登记记录筛选"),
    department: str | None = Query(None, description="部门筛选"),
    status: str | None = Query(None, description="状态筛选：待生成/已生成"),
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    return success_response(
        data=await svc.list_sop_entries(session, hr_scope, record_id, department, status),
    )


@router.post("/sop-training-records/{record_id}/write-ledgers", summary="登记表一键写台账（全部条目的台账行一次写完）")
async def write_record_ledgers(
    record_id: UUID,
    payload: dict[str, Any],
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    """登记表一键写台账：与各条目单独写台账同口径（查重跳过、问答成绩与纸面一致）。"""
    raw = payload.get("training_date")
    try:
        training_date = date.fromisoformat(str(raw)) if raw else date.today()
    except ValueError:
        raise HTTPException(400, "培训日期格式应为 YYYY-MM-DD")
    data = await svc.write_record_ledgers(session, hr_scope, record_id, training_date)
    return success_response(
        data=data,
        message=f"已写入 {data['written']} 条、跳过 {data['skipped']} 条（{data['entries']} 个场次条目）",
    )


@router.put("/sop-training-records/{record_id}/entry-sessions", summary="分场次安排：一个部门的场次按「日期+标签/单独点人」整批保存")
async def sync_sop_entry_sessions(
    record_id: UUID,
    payload: dict[str, Any],
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    """分场次安排弹窗一次保存：每行一个场次（日期 + 分类标签/单独点选人员，可混合取并集，
    都空 = 该部门全量人员）→ 保存时按标签/点选快照该场人员。带 entry_id=改已有条目、
    不带=新建；列表里没有的已有条目删除（2026-12-25「做错可纠」：已生成/已写台账的也能删，
    该场次写的台账行连带软删）。
    每行可带 method 自选培训方式（2026-12-29）：R/T 覆盖一级，空=跟随一级（key 缺省不动现值）。
    返回该部门刷新后的条目列表 + trainees_dropped + trainees_missing。"""
    data = await svc.sync_sop_entry_sessions(session, hr_scope, str(record_id), payload)
    return success_response(data=data, message="分场次安排已保存")


@router.put("/sop-training-entries/{entry_id}/questions", summary="条目考核题目（12-17 选题赋分）：null=按编号自动带出，列表=存这套")
async def set_sop_entry_questions(
    entry_id: UUID,
    payload: dict[str, Any],
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    """二级表条目的考核题目与分值按条目存：在生成材料弹窗的选题里赋分后保存。
    之后生成材料/写台账用这套题与分值（重新定稿按新题目与分值）。"""
    questions = payload.get("questions")
    if questions is not None and not isinstance(questions, list):
        raise HTTPException(400, "questions 需为题目列表或 null")
    data = await svc.set_sop_entry_questions(session, hr_scope, entry_id, questions)
    return success_response(data=data, message="考核题目已保存")


@router.delete("/sop-training-entries/{entry_id}", summary="删除场次（连带清掉它写的台账行）")
async def delete_sop_entry(
    entry_id: UUID,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    """删掉场次条目（软删）。已生成/已写台账的也能删（2026-12-25「做错可纠」）——
    该场次写进台账的行连带软删，不留对不上场次的旧记录。"""
    await svc.delete_sop_entry(session, hr_scope, entry_id)
    return success_response(message="已删除")


@router.put("/sop-training-entries/full-scores", summary="保存二级表条目问答记录表的满分名单（可一次多条）")
async def set_entries_full_scores(
    payload: dict[str, Any] = Body(...),
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    """「满分设置」（12-16 用户）：二级表条目的问答实操记录表上恒满分的人——算进优秀人数、不参与随机。

    ids 是这次勾选的条目、names 是全量姓名（空列表=清除）：选的人按姓名落到各自所在的条目上，
    一个人同时在几条里就几条都设。保存时不改已定稿的成绩，下一次生成材料或写台账时按新名单
    重新定稿。数据范围与生成材料同一口径（逐条校验）。
    必须注册在 PUT /sop-training-entries/{entry_id} 之前：FastAPI 按注册顺序匹配，
    放在后面会被那条路径参数路由接走、把「full-scores」当成条目 ID 校验成 422。"""
    data = await svc.set_entries_full_scores(session, hr_scope, payload or {})
    return success_response(data=data, message="满分名单已保存")


@router.put("/sop-training-entries/{entry_id}", summary="编辑二级表（分类/人员/培训师/完成时间/场次名/培训方式）")
async def update_sop_entry(
    entry_id: UUID,
    payload: dict[str, Any],
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    await svc.update_sop_entry(session, hr_scope, entry_id, payload)
    return success_response(message="已更新")


@router.post("/sop-training-entries/{entry_id}/write-ledger", summary="二级表写入培训台账")
async def write_sop_entry_ledgers(
    entry_id: UUID,
    payload: dict[str, Any] = Body(...),
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    """二级表条目逐人写培训台账：配了分类人员按人员写，没配按该部门培训名单在册参训
    人员写（与生成材料同口径），同工号+同日期+同主题查重跳过。"""
    raw = str((payload or {}).get("training_date") or "").strip()
    if not raw:
        raise HTTPException(422, "请先选择培训日期")
    try:
        training_date = date.fromisoformat(raw)
    except ValueError:
        raise HTTPException(422, "培训日期格式不正确") from None
    result = await svc.write_ledgers_for_entry(session, hr_scope, entry_id, training_date)
    message = f"已写入 {result['written']} 条台账记录"
    if result["skipped"]:
        message += f"，{result['skipped']} 条已存在跳过"
    return success_response(data=result, message=message)


@router.post("/sop-training-records/{record_id}/materials", summary="统筹总表一键生成全套培训材料")
async def generate_record_materials(
    record_id: UUID,
    payload: dict[str, Any] | None = Body(default=None),
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> StreamingResponse:
    """按登记表涉及部门生成全套材料 zip：通知+签到表+评估，考核记录按考核方式加（问答→问答实操记录表，笔试→试卷，题库有题才含）。

    培训对象统一写「发起部门 全体员工及「参训部门」培训师」（service._sop_trainee_group，四份材料同一句）。
    """
    await _ensure_record_manageable(session, record_id, hr_scope)
    buf, filename = await svc.generate_record_materials(session, hr_scope, record_id, payload)
    return StreamingResponse(
        buf,
        media_type="application/zip",
        headers={"Content-Disposition": f"attachment; filename*=utf-8''{quote(filename)}"},
    )


@router.get("/sop-training-records/{record_id}/materials-preview", summary="全套材料·评估表统计基数预览")
async def preview_record_materials(
    record_id: UUID,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    """弹窗预填用：返回单条材料导出时的应到人数（主办部门名单∪涉及部门一级培训师）与病产假数。

    名单与 materials 接口同出一份（_record_trainees）。另带出考核方式、受训人员名单和已设的
    满分名单——生成材料弹窗的「满分设置」用。
    """
    await _ensure_record_manageable(session, record_id, hr_scope)
    return success_response(data=await svc.preview_record_materials(session, hr_scope, record_id))


@router.put("/sop-training-records/{record_id}/full-scores", summary="保存总表全套材料问答记录表的满分名单")
async def set_record_full_scores(
    record_id: UUID,
    payload: dict[str, Any] = Body(...),
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    """「满分设置」（12-16 用户）：总表全套材料的问答实操记录表上恒满分的人——算进优秀人数、不参与随机。

    names 传全量姓名（空列表=清除），不在受训人员里的丢弃。保存时不改已定稿的成绩，
    下一次生成全套材料时按新名单重新定稿。数据范围与生成全套材料同一口径。"""
    await _ensure_record_manageable(session, record_id, hr_scope)
    data = await svc.set_record_full_scores(session, hr_scope, record_id, (payload or {}).get("names"))
    return success_response(data=data, message="满分名单已保存")


@router.post("/sop-training-entries/materials-preview", summary="一套材料·评估表统计基数预览")
async def preview_batch_materials(
    payload: dict[str, Any],
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    """弹窗预填用：返回勾选条目一套材料的应到人数（分类人员并集）与部门病产假数。

    未选分类人员时 expected_count 返回 0（导出接口会拦，弹窗先提示）。另带出考核方式、
    受训人员并集和已设的满分名单——生成材料弹窗的「满分设置」用。
    """
    return success_response(data=await svc.preview_batch_materials(session, hr_scope, payload))


@router.post("/sop-training-entries/batch-materials", summary="多条SOP生成一套培训材料")
async def batch_generate_materials(
    payload: dict[str, Any],
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> StreamingResponse:
    """勾选二级表记录（1..n 条）生成**一套**培训材料。

    生成即完成：成功生成后条目状态置「已生成」，自动带出本部门一级培训师并关联分类标签
    （重复生成幂等，状态不回退）。
    人员 = 各选中条目「分类人员」的并集（条目未选分类人员时直接 400 提示先选人）；
    选中多条时培训内容并列体现多个文件名称，共用同一套通知/签到表/考核记录/评估表
    （考核记录按登记的考核方式：问答→问答实操记录表、笔试→试卷（有题才含）、阅读并理解→无）。
    培训对象：默认「xx部门 全体成员」；条目按标签选人时写「xx部门 标签名」（如「xx部门 班组长」），
    此时省略全部门口径的病产假附注。
    """
    buf, filename = await svc.batch_generate_materials(session, hr_scope, payload)
    return StreamingResponse(
        buf,
        media_type="application/zip",
        headers={"Content-Disposition": f"attachment; filename*=utf-8''{quote(filename)}"},
    )


@router.get("/sop-training-entries/classifications", summary="部门自定义分类选项")
async def sop_entry_classifications(
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    """二级表分类选项 = 当前用户在员工档案里的分类（清单 + 打过的标签）。

    员工档案「分类管理」建的清单即使尚未打标签（0 人）也展示；
    直接在员工行上打的标签（如「分类1/分类2」）同样出现——都是本人创建的
    分类，按创建人过滤，看不到别人的分类/测试数据。
    人数按标签全量统计（分类人员跨部门联动，不按二级表记录的部门过滤）；
    受限用户只统计授权部门内的人员。
    """
    return success_response(data=await svc.sop_entry_classifications(session, hr_scope))


@router.get("/sop-training-entries/personnel", summary="分类人员查询")
async def sop_entry_personnel(
    classification: list[str] = Query(..., description="自定义分类（可多选，取并集）"),
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    """按自定义分类拉取人员（可传多个分类取并集；标签可多打，人员可重复分类）。

    分类人员跨部门联动：只认本人打的标签，不按二级表记录的部门过滤；
    受限用户只返回授权部门内的人员。排除离职/待审批/病假/产假。
    """
    return success_response(data=await svc.sop_entry_personnel(session, hr_scope, classification))


@router.get("/sop-training-entries/export", summary="导出培训清单")
async def export_sop_entries(
    record_id: str | None = Query(None, description="登记记录筛选"),
    department: str | None = Query(None, description="部门筛选"),
    status: str | None = Query(None, description="状态筛选：待生成/已生成"),
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> StreamingResponse:
    """导出二级表培训清单（xlsx）。"""
    buf, filename = await svc.export_sop_entries(session, hr_scope, record_id, department, status)
    return StreamingResponse(
        buf,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f"attachment; filename*=utf-8''{quote(filename)}"},
    )
