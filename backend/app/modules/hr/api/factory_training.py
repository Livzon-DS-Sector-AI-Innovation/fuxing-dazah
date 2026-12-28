"""厂级培训两级管理路由：一级批次（含名单快照）+ 各部门二级转训记录。

一级培训 = 发起部门全员 + HR 勾选部门全员 + 一级培训师/部门负责人/安全员，
名单在批次创建时合成快照（可刷新、可手动补充）；授课人不是学员，不进名单；
二级培训 = 其余部门由参加一级培训的角色人转训（默认即该部门二级培训师），
参训人员直接从培训人员名单勾选（服务端按工号去重并剔除一级人员与授课人）
→ 登记后可生成材料（通知/签到表/评估表）→ 可一键写入培训台账；
一级培训同样可以一键生成一整套材料；覆盖核查点名漏训的人；
转训任务可按部门汇总，飞书通知各部门培训管理员。

权限（2026-12-09 起与 SOP 培训同一套口径，deps._HR_PATH_PERMISSIONS 同步登记）：
查看 = 培训查看、生成材料 = 培训文档、其余操作 = 培训管理；
单独的厂级培训权限（hr:training:factory）对全部接口照常有效。
此前所有接口只认 hr:training:factory，而这个权限码默认只有超管有，其他人打开页面直接 403。
数据范围（2026-12-10）：厂级培训对培训管理员开放——看和出材料（一级材料 / 各部门二级材料）不卡范围；
发起执行、改场次、调一级名单、选题，有部门范围就能做；二级转训登记、写台账按部门范围校验；
删除场次、通知各部门培训管理员转训会波及全厂，仅全量数据权限可操作。
登记认领（2026-12-24 口径，取代 12-22 的品种场次互相屏蔽）：二级转训场次按登记认领人
归属——受限管理员看得到授权部门的全部公共场次（空壳/全量账号登记的/存量无归属的）和
自己登记的，其他受限管理员认领的场次看不见也碰不得（批次详情/登记弹窗/材料导出/计数
同口径），认领人账号软删后场次重归公共；品种限定只收窄「人」（名单屏蔽/选人池/材料与
台账收窄），不再参与场次可见性。整批保存不删对方场次、乐观锁只比对可见场次；直达写
接口（单场编辑/题目/满分/写台账/材料）对别人认领的场次 403。全量数据权限账号零变化。
"""
import logging
from datetime import date as date_type
from io import BytesIO
from urllib.parse import quote

from fastapi import APIRouter, Body, Depends, Query
from fastapi.responses import JSONResponse, StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.response import success_response
from app.modules.hr.deps import HrAccessContext, require_hr_access
from app.modules.hr.schemas.factory_training import (
    BatchMaterialsBody,
    BatchQuestionsBody,
    DeptSessionsSyncBody,
    FactoryBatchCreateBody,
    FactoryBatchUpdateBody,
    FactoryRecordUpdateBody,
    FullScoreNamesBody,
    Level1ExclusionsBody,
    Level1ExtrasBody,
    Level1RosterPreviewBody,
    RecordMaterialsBody,
    RecordQuestionsBody,
)
from app.modules.hr.service import classification_people
from app.modules.hr.service import factory_training as svc

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/factory-training", tags=["HR-厂级培训"])


# ─── 只读计算接口（通知页复用） ───


@router.get("/suggest-level1-departments", summary="建议全员参加一级培训的部门")
async def suggest_level1_departments(
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(require_hr_access("hr:training:read", "hr:training:factory")),
) -> JSONResponse:
    """没有角色人参加一级培训的部门（开展不了二级转训），作发起时的预勾建议。

    departments 是培训人员名单上的体现部门清单（有可出席人员的部门）：一级名单
    按体现部门取人，发起部门/全员部门的下拉选项取它而不是部门表——名单里没有的
    部门名（新旧组织架构并存时常见）选了带不出人。
    """
    return success_response(data=await svc.suggest_level1_departments(session))


@router.post("/level1-roster", summary="合成厂级一级培训名单（预览，不落库）")
async def preview_level1_roster(
    payload: Level1RosterPreviewBody,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(require_hr_access("hr:training:read", "hr:training:factory")),
) -> JSONResponse:
    """培训通知页受训部门选「厂级」时的应出席名单：发起部门全员 + 勾选部门全员
    + 一级培训师/部门负责人/安全员，按工号去重（一人身兼数职只算一次）；
    授课人（讲课的人不是学员）不进 rows、单独在 lecturers 里给出；
    带 extras / exclusions 时并入手动补充、剔除手动移出，名单口径与培训执行批次快照一致。"""
    return success_response(data=await svc.preview_level1_roster(session, payload))


# ─── 批次 ───


@router.get("/batches", summary="厂级培训批次列表")
async def list_batches(
    year: int | None = Query(None),
    plan_item_id: str | None = Query(None),
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(require_hr_access("hr:training:read", "hr:training:factory")),
) -> JSONResponse:
    return success_response(data=await svc.list_batches(session, year, plan_item_id, hr_scope))


@router.post("/batches", summary="创建厂级培训批次", status_code=201)
async def create_batch(
    payload: FactoryBatchCreateBody,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(require_hr_access("hr:training:manage", "hr:training:factory")),
) -> JSONResponse:
    """创建批次并合成一级名单快照；走二级转训的部门自动生成待转训记录。"""
    data = await svc.create_batch(session, hr_scope, payload)
    return success_response(data=data, message="创建成功", status_code=201)


@router.get("/batches/{batch_id}", summary="厂级培训批次详情")
async def get_batch(
    batch_id: str,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(require_hr_access("hr:training:read", "hr:training:factory")),
) -> JSONResponse:
    return success_response(data=await svc.get_batch(session, hr_scope, batch_id))


@router.put("/batches/{batch_id}", summary="更新厂级培训批次")
async def update_batch(
    batch_id: str,
    payload: FactoryBatchUpdateBody,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(require_hr_access("hr:training:manage", "hr:training:factory")),
) -> JSONResponse:
    """更新批次；勾选的「全员部门」/发起部门/授课人变化后重算名单快照并同步二级记录。"""
    data = await svc.update_batch(session, hr_scope, batch_id, payload)
    return success_response(data=data, message="更新成功")


@router.post("/batches/{batch_id}/sync-plan-item", summary="按年度计划明细同步培训主题 / 一级培训日期 / 授课人")
async def sync_batch_plan_item(
    batch_id: str,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(require_hr_access("hr:training:manage", "hr:training:factory")),
) -> JSONResponse:
    """执行页「同步年度计划」：批次上三项全部按关联明细现在的值覆盖；带不过去的在 plan_sync.skipped 里说明。"""
    data = await svc.sync_batch_with_plan_item(session, hr_scope, batch_id)
    return success_response(data=data, message="已按年度计划同步")


@router.delete("/batches/{batch_id}", summary="删除厂级培训批次")
async def delete_batch(
    batch_id: str,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(require_hr_access("hr:training:manage", "hr:training:factory")),
) -> JSONResponse:
    await svc.delete_batch(session, hr_scope, batch_id)
    return success_response(message="删除成功")


@router.post("/batches/{batch_id}/roster/refresh", summary="刷新一级名单快照")
async def refresh_batch_roster(
    batch_id: str,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(require_hr_access("hr:training:manage", "hr:training:factory")),
) -> JSONResponse:
    """按当前名单/角色配置重新合成一级名单（保留手动补充），并同步二级记录。"""
    data = await svc.refresh_batch_roster(session, hr_scope, batch_id)
    return success_response(data=data, message="已按最新名单与角色配置刷新")


@router.put("/batches/{batch_id}/roster/extras", summary="手动补充一级名单人员")
async def set_batch_extras(
    batch_id: str,
    payload: Level1ExtrasBody,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(require_hr_access("hr:training:manage", "hr:training:factory")),
) -> JSONResponse:
    """规则名单之外手动补人（如勾选遗漏部门的关键人员）；保存后并入快照。"""
    data = await svc.set_batch_extras(session, hr_scope, batch_id, payload)
    return success_response(data=data, message="已保存手动补充名单")


@router.put("/batches/{batch_id}/roster/exclusions", summary="移出一级名单人员")
async def set_batch_exclusions(
    batch_id: str,
    payload: Level1ExclusionsBody,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(require_hr_access("hr:training:manage", "hr:training:factory")),
) -> JSONResponse:
    """把这场培训不需要的人移出一级名单（规则带进来的、手动补的都可以移）；传全量移出名单。

    移出的人不进一级名单和一级材料，刷新名单也不会回来，可随时恢复（恢复 = 下一次保存时不带他）；
    被移出的角色人不再是所在部门的二级培训师，保存后二级记录跟着重算。移出与手动补充互斥：
    手动补的人移出后记为「原本是手动补的」，恢复时补回手动补充。"""
    data, exclusions = await svc.set_batch_exclusions(session, hr_scope, batch_id, payload)
    return success_response(data=data, message=f"已移出 {len(exclusions)} 人")


@router.put("/batches/{batch_id}/questions", summary="保存这场培训的考核题目")
async def set_batch_questions(
    batch_id: str,
    payload: BatchQuestionsBody,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(require_hr_access("hr:training:manage", "hr:training:factory")),
) -> JSONResponse:
    """保存考核题目（一级材料的考核材料与考核矩阵共用这套题）；传全量题目，空列表=清除。"""
    data = await svc.set_batch_questions(session, hr_scope, batch_id, payload)
    return success_response(data=data, message="考核题目已保存")


@router.put("/batches/{batch_id}/level1-full-scores", summary="保存一级问答记录表的满分名单")
async def set_batch_full_scores(
    batch_id: str,
    payload: FullScoreNamesBody,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(require_hr_access("hr:training:manage", "hr:training:factory")),
) -> JSONResponse:
    """「满分设置」（12-16 用户）：一级问答实操记录表上恒满分的人——算进优秀人数、不参与随机。

    names 传全量名单（空列表=清除），不在一级名单里的人丢弃。保存时不改已定稿的成绩，
    下一次生成一级材料或写台账时按新名单重新定稿。"""
    data = await svc.set_batch_full_scores(session, hr_scope, batch_id, payload)
    return success_response(data=data, message="满分名单已保存")


@router.get("/batches/{batch_id}/question-pool", summary="二级转训可选的题目池")
async def get_batch_question_pool(
    batch_id: str,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(require_hr_access("hr:training:read", "hr:training:factory")),
) -> JSONResponse:
    """二级转训选题的题目池（12-10 用户口径：二级只能选一级培训生成的题库）：

    - 批次上存的那套题（一级材料印的就是它）；
    - 题库里按这场培训的培训主题归档的题（一级生成时存题库按主题/编号关联，这里按主题取回）。
    其他题库的题目不进这个池。题目重复时批次那套优先。看得到这场培训就能取池（同批次详情）。"""
    return success_response(data=await svc.get_batch_question_pool(session, batch_id))


@router.get("/batches/{batch_id}/coverage", summary="全厂覆盖核查")
async def get_batch_coverage(
    batch_id: str,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(require_hr_access("hr:training:read", "hr:training:factory")),
) -> JSONResponse:
    """在职名单对比 一级名单∪各部门二级名单，返回未覆盖人员（漏训点名）。

    品种限定下展示只出可见工号的人（核查计算仍全厂口径，见 svc.get_batch_coverage）。"""
    return success_response(data=await svc.get_batch_coverage(
        session, batch_id, visible=hr_scope.visible_employee_numbers,
    ))


@router.get("/classification-options", summary="分类标签选项（按分类分批转训用）")
async def classification_options(
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(require_hr_access("hr:training:read", "hr:training:factory")),
) -> JSONResponse:
    """当前用户在员工档案里的分类（清单+打过的标签）与各分类人数。

    与 SOP 二级表同一套口径（共享 classification_people）：只认本人创建的分类、
    跨部门联动、受限用户只统计授权部门内的人员。二级转训登记里按分类拉人分批次用。"""
    return success_response(
        data=await classification_people.classification_options(session, hr_scope)
    )


@router.get("/classification-personnel", summary="按分类标签拉人")
async def classification_personnel(
    classification: list[str] = Query(..., description="分类名，可传多个取并集"),
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(require_hr_access("hr:training:read", "hr:training:factory")),
) -> JSONResponse:
    """所选分类（并集）的人员清单：跨部门联动、只认本人打的标签，排除离职/待审批与非在岗。
    与 SOP 二级表同一套口径（共享 classification_people），数据范围同培训名单。"""
    return success_response(
        data=await classification_people.personnel_by_classifications(session, hr_scope, classification)
    )


# ─── 二级转训记录 ───


@router.put("/batches/{batch_id}/records/{record_id}", summary="更新二级转训记录")
async def update_record(
    batch_id: str,
    record_id: str,
    payload: FactoryRecordUpdateBody,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(require_hr_access("hr:training:manage", "hr:training:factory")),
) -> JSONResponse:
    """改二级培训师/转训日期/名单/状态/场次名。二级培训师须已参加一级培训，不在名单会校验拦截；
    名单里已在一级或属于授课人的人被服务端剔除。"""
    data = await svc.update_record(session, hr_scope, batch_id, record_id, payload)
    return success_response(data=data, message="更新成功")


@router.put("/batches/{batch_id}/dept-sessions", summary="分场次安排：一个部门的场次按「日期+标签/单独点人」整批保存")
async def sync_dept_sessions(
    batch_id: str,
    payload: DeptSessionsSyncBody,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(require_hr_access("hr:training:manage", "hr:training:factory")),
) -> JSONResponse:
    """分场次安排弹窗一次保存：每行一个场次（日期 + 分类标签 → 保存时按标签快照该场名单）。
    带 record_id=改已有场、不带=新建；列表里没有的已有场次按「待转训+没写台账+无附件」
    口径软删，删不动的 422 报出场次名。返回批次详情（带全量 records）+ trainees_dropped。"""
    data = await svc.sync_dept_sessions(session, hr_scope, batch_id, payload)
    return success_response(data=data, message="分场次安排已保存")


@router.put("/batches/{batch_id}/records/{record_id}/questions", summary="保存这个部门的考核题目")
async def set_record_questions(
    batch_id: str,
    record_id: str,
    payload: RecordQuestionsBody,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(require_hr_access("hr:training:manage", "hr:training:factory")),
) -> JSONResponse:
    """二级转训的考核题目按部门存：这个部门自己选过用自己的，没选过用批次（一级）那套。

    questions 传列表 = 存这套（空列表 = 明确清空，问答考题区空白手写、笔试不出试卷）；
    不传（null）= 回到用批次那套。二级转训考的是同一场培训的内容，大多数部门不用动。
    权限与二级登记同一口径：按部门范围校验，越界 403。"""
    data = await svc.set_record_questions(session, hr_scope, batch_id, record_id, payload)
    return success_response(data=data, message="考核题目已保存")


@router.put("/batches/{batch_id}/records/{record_id}/full-scores", summary="保存这场二级转训问答记录表的满分名单")
async def set_record_full_scores(
    batch_id: str,
    record_id: str,
    payload: FullScoreNamesBody,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(require_hr_access("hr:training:manage", "hr:training:factory")),
) -> JSONResponse:
    """「满分设置」（12-16 用户）：这场二级转训的问答实操记录表上恒满分的人——算进优秀人数、不参与随机。

    names 传全量名单（空列表=清除），不在参训名单里的人丢弃。下一次生成这个部门的材料或
    写台账时按新名单重新定稿。权限与二级登记同一口径：按部门范围校验，越界 403。"""
    data = await svc.set_record_full_scores(session, hr_scope, batch_id, record_id, payload)
    return success_response(data=data, message="满分名单已保存")


@router.post("/batches/{batch_id}/records/{record_id}/write-ledger", summary="二级名单写入培训台账")
async def write_record_ledgers(
    batch_id: str,
    record_id: str,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(require_hr_access("hr:training:manage", "hr:training:factory")),
) -> JSONResponse:
    """逐人写培训台账（方式取年度计划明细的培训方式、与二级材料同口径，讲师=该部门二级培训师），
    同工号+同日期+同主题查重跳过。"""
    data, result = await svc.write_record_ledgers(session, hr_scope, batch_id, record_id)
    message = f"已写入 {result['written']} 条台账记录"
    if result["skipped"]:
        message += f"，{result['skipped']} 条已存在跳过"
    return success_response(data=data, message=message)


@router.post("/batches/{batch_id}/write-level1-ledger", summary="一级名单写入培训台账")
async def write_batch_level1_ledgers(
    batch_id: str,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(require_hr_access("hr:training:manage", "hr:training:factory")),
) -> JSONResponse:
    """按一级名单（含手动补充人员、不含授课人）逐人写培训台账（方式取年度计划明细的
    培训方式、讲师=授课人），同工号+同日期+同主题查重跳过；需先填一级培训日期。
    批次级动作，数据范围口径同编辑批次。"""
    result = await svc.write_batch_level1_ledgers(session, hr_scope, batch_id)
    message = f"已写入 {result['written']} 条台账记录"
    if result["skipped"]:
        message += f"，{result['skipped']} 条已存在跳过"
    return success_response(data=result, message=message)


# ─── 二级转训材料 ───


def _safe_filename(text: str, limit: int = 40) -> str:
    """zip 文件名里的主题/部门：去掉文件名不允许的字符并限长。"""
    cleaned = "".join("_" if ch in '\\/:*?"<>|\r\n\t' else ch for ch in text).strip(" .")
    return cleaned[:limit] or "未命名"


def _zip_response(buf: BytesIO, filename: str) -> StreamingResponse:
    buf.seek(0)
    return StreamingResponse(
        buf,
        media_type="application/zip",
        headers={"Content-Disposition": f"attachment; filename*=utf-8''{quote(filename)}"},
    )


@router.post("/batches/{batch_id}/materials", summary="打包全部二级转训材料")
async def export_batch_materials(
    batch_id: str,
    payload: BatchMaterialsBody | None = Body(default=None),
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(require_hr_access("hr:training:document", "hr:training:factory")),
) -> StreamingResponse:
    """已登记（转训日期+参训名单）的部门各出一套材料，按部门分文件夹打包 zip；未登记的部门跳过。
    每套 = 培训通知+签到表+效果评估表，外加按考核方式出的考核材料（问答→问答实操记录表、
    笔试→试卷+参考答案，题目这个部门自己选过用自己那套、没选过用批次那套）。评估表默认按
    全员实到预填统计（优秀 20%~60% 随机、其余合格），可按部门传入改过的统计或整体留空。
    出材料不算改动、不卡数据范围：看得到这场培训就能下（含各部门的二级材料）。"""
    buf, subject = await svc.export_batch_materials(session, batch_id, payload, hr_scope)
    return _zip_response(
        buf,
        f"二级转训材料_{_safe_filename(subject)}_{date_type.today().strftime('%Y%m%d')}.zip",
    )


@router.post("/batches/{batch_id}/records/{record_id}/materials", summary="生成单个部门的二级转训材料")
async def export_record_materials(
    batch_id: str,
    record_id: str,
    payload: RecordMaterialsBody | None = Body(default=None),
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(require_hr_access("hr:training:document", "hr:training:factory")),
) -> StreamingResponse:
    """一个部门的 培训通知+签到表+效果评估表 + 按考核方式出的考核材料 打包成 zip（根目录平铺）；
    须先登记转训日期与参训名单。考核材料同一级口径：问答→问答实操记录表、笔试→试卷+参考答案
    （题目这个部门自己选过用自己那套、没选过用批次那套）。
    评估表默认按全员实到预填统计，可传入改过的统计或留空。出材料不算改动、不卡数据范围：
    培训管理员要能下载各部门的二级材料（2026-12-10）；登记、写台账才按部门范围校验。"""
    buf, department, training_date, session_name = await svc.export_record_materials(
        session, batch_id, record_id, payload, hr_scope
    )
    # 同部门多场时 zip 名带场次段区分；默认场次（空场次名）保持原命名
    parts = [_safe_filename(department)]
    if session_name:
        parts.append(_safe_filename(session_name, limit=20))
    parts.append(str(training_date))
    return _zip_response(buf, f"二级转训材料_{'_'.join(parts)}.zip")


# ─── 一级培训材料 ───


@router.post("/batches/{batch_id}/level1-materials", summary="生成一级培训材料")
async def export_level1_materials(
    batch_id: str,
    payload: RecordMaterialsBody | None = Body(default=None),
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(require_hr_access("hr:training:document", "hr:training:factory")),
) -> StreamingResponse:
    """一级培训的一套材料打包成 zip（根目录平铺），做法同二级材料。

    培训通知+签到表+效果评估表，外加按考核方式出的考核材料（问答→问答实操记录表；
    笔试→试卷+单独一份参考答案；其他不出）。名单取批次的一级名单快照（授课人不在其中）；
    培训方式/地点/课时取年度计划明细，考核方式见 resolve_assessment_method，题目取批次上存的
    那套（PUT /batches/{id}/questions）。评估表默认按全员实到预填统计，可传入改过的统计或留空。
    出材料不算改动、不卡数据范围：看得到这场培训就能下。"""
    buf, subject, level1_date = await svc.export_level1_materials(
        session, batch_id, payload, hr_scope,
    )
    return _zip_response(
        buf,
        f"一级培训材料_{_safe_filename(subject)}_{level1_date}.zip",
    )


# ─── 转训通知（飞书通知各部门培训管理员） ───


@router.get("/plans/{plan_id}/cascade-notify-preview", summary="转训通知预览")
async def get_cascade_notify_preview(
    plan_id: str,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(require_hr_access("hr:training:read", "hr:training:factory")),
) -> JSONResponse:
    """这份年度计划下各部门的待转训内容与培训管理员（发送前确认清单）。

    一个部门一条：已发起执行、该部门二级记录仍是「待转训」的培训内容汇总在一起；
    培训管理员标注能否在飞书找到（没登录过系统的人收不到）。"""
    return success_response(data=await svc.get_cascade_notify_preview(session, hr_scope, plan_id))


@router.post("/plans/{plan_id}/cascade-notify", summary="飞书通知各部门培训管理员转训")
async def send_cascade_notification(
    plan_id: str,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(require_hr_access("hr:training:manage", "hr:training:factory")),
) -> JSONResponse:
    """把各部门的待转训内容用飞书卡片发给该部门培训管理员，返回谁收到了、哪些部门没人可收。

    按部门汇总：一个部门一条消息，列出该部门所有仍待转训的培训内容；可随时重新下发，
    内容随执行进度更新。全厂性质，仅全量数据权限可操作。"""
    return success_response(data=await svc.send_cascade_notification(session, hr_scope, plan_id))
