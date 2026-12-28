"""问答考核场次的业务逻辑：建场次、列表/详情、成绩保存、随机赋分、同步培训台账、删除。

路由契约（HTTP 层）见 ``app.modules.hr.api.qa_assessments``；本模块只承载路由函数
体里的业务逻辑，含考核场次的部门数据范围校验（``_ensure_qa_assessment_access``，
考核材料导出路由共用同一份）。
"""

import json
from datetime import date
from typing import Any
from uuid import UUID, uuid4

from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import ForbiddenException
from app.modules.hr.deps import HrAccessContext
from app.modules.hr.employee_sync.variety_scope import row_visible
from app.modules.hr.schemas.qa_assessments import (
    QaAssessmentCreateBody,
    QaScoreSaveBody,
)
from app.modules.hr.service.assessment_questions import format_score
from app.modules.hr.service.training_attendees import name_lookup_scope


def _normalize_qa_lines(
    full_score: int | float | None, excellent_line: int | None, pass_line: int | None,
) -> tuple[int, int]:
    """把优秀/合格线收敛到 [1, 满分] 且合格线 < 优秀线（实现在 qa_auto_scores，导出材料自动生成得分共用一份）。"""
    from app.modules.hr.service.qa_auto_scores import normalize_score_lines

    return normalize_score_lines(full_score, excellent_line, pass_line)


def _ensure_qa_assessment_access(hr_scope: HrAccessContext, department: str | None) -> None:
    """考核场次数据范围校验：受限用户仅可访问授权部门场次（self_only 无对应场次）。"""
    if hr_scope.is_unrestricted:
        return
    if not hr_scope.scoped_departments:
        raise ForbiddenException("数据范围限制：仅可访问本人相关数据")
    if department not in hr_scope.scoped_departments:
        raise ForbiddenException("数据范围限制：仅可访问本部门考核场次")


async def create_qa_assessment(
    session: AsyncSession,
    hr_scope: HrAccessContext,
    payload: QaAssessmentCreateBody,
) -> dict[str, str]:
    """创建问答考核场次，含选题快照和受训人员名单（受限用户仅可建授权部门场次）。"""

    _ensure_qa_assessment_access(hr_scope, payload.department)

    total_score = sum((q.get("score", 10) or 10) for q in (payload.questions or []))
    if total_score == 0 and payload.full_score:
        total_score = payload.full_score
    excellent_line, pass_line = _normalize_qa_lines(
        total_score, payload.excellent_line, payload.pass_line,
    )

    def _date(v: str | None) -> date | None:
        if not v:
            return None
        try:
            return date.fromisoformat(v)
        except (ValueError, TypeError):
            return None

    result = await session.execute(
        text("""INSERT INTO hr.qa_assessments
            (subject, department, training_date, training_method, assessment_method, trainer,
             questions, question_count, full_score, excellent_line, pass_line, trainee_names,
             trainee_target)
            VALUES (:s, :d, :td, :tm, :am, :t, :q, :qc, :fs, :el, :pl, :tn, :tt)
            RETURNING id"""),
        {
            "s": payload.subject, "d": payload.department,
            "td": _date(payload.training_date), "tm": payload.training_method,
            "am": payload.assessment_method, "t": payload.trainer,
            "q": json.dumps(payload.questions, ensure_ascii=False) if payload.questions else None,
            "qc": payload.question_count,
            "fs": total_score, "el": excellent_line, "pl": pass_line,
            "tn": json.dumps(payload.trainee_names, ensure_ascii=False),
            "tt": (payload.trainee_target or "").strip() or None,
        },
    )
    assessment_id = result.scalar_one()
    await session.flush()
    return {"id": str(assessment_id)}


async def list_qa_assessments(
    session: AsyncSession,
    hr_scope: HrAccessContext,
    department: str | None,
    page: int,
    page_size: int,
) -> tuple[list[dict[str, Any]], int]:
    """按部门查询考核场次列表。"""
    if not hr_scope.is_unrestricted:
        if not hr_scope.scoped_departments:
            # self_only 用户对考核场次无意义
            raise ForbiddenException("数据范围限制：仅可访问本人相关数据")
        # 数据范围受限角色强制只看授权部门，忽略前端传入的 department 参数
        department = next(iter(hr_scope.scoped_departments)) if len(hr_scope.scoped_departments) == 1 else None
    where = "WHERE is_deleted = false"
    params: dict[str, Any] = {"lim": page_size, "off": (page - 1) * page_size}
    if department:
        where += " AND department = :dept"
        params["dept"] = department
    elif not hr_scope.is_unrestricted and hr_scope.scoped_departments and len(hr_scope.scoped_departments) > 1:
        placeholders = ", ".join(f":dept_{i}" for i in range(len(hr_scope.scoped_departments)))
        where += f" AND department IN ({placeholders})"
        for i, d in enumerate(hr_scope.scoped_departments):
            params[f"dept_{i}"] = d
    total = (await session.execute(
        text(f"SELECT count(*) FROM hr.qa_assessments {where}"),
        {k: v for k, v in params.items() if k != "lim" and k != "off"},
    )).scalar() or 0
    rows = (await session.execute(
        text(f"SELECT id, subject, department, training_date, training_method, assessment_method, trainer, question_count, created_at FROM hr.qa_assessments {where} ORDER BY created_at DESC LIMIT :lim OFFSET :off"),
        params,
    )).fetchall()
    data = [
        {
            "id": str(r[0]), "subject": r[1], "department": r[2],
            "training_date": str(r[3]) if r[3] else None,
            "training_method": r[4], "assessment_method": r[5], "trainer": r[6],
            "question_count": r[7], "created_at": str(r[8]) if r[8] else None,
        }
        for r in rows
    ]
    return data, total


async def get_qa_assessment(
    session: AsyncSession,
    hr_scope: HrAccessContext,
    assessment_id: UUID,
) -> dict[str, Any]:
    """获取考核详情，含题目和成绩。"""
    row = (await session.execute(
        text("SELECT id, subject, department, training_date, training_method, assessment_method, trainer, questions, question_count, full_score, excellent_line, pass_line, trainee_names, created_at FROM hr.qa_assessments WHERE id = :id AND is_deleted = false"),
        {"id": assessment_id},
    )).fetchone()
    if not row:
        raise HTTPException(404, "考核场次不存在")
    _ensure_qa_assessment_access(hr_scope, row[2])

    scores = (await session.execute(
        text("SELECT id, employee_name, employee_number, wrong_questions, total_score, grade, result_text, assessed_date FROM hr.qa_assessment_scores WHERE assessment_id = :aid AND is_deleted = false"),
        {"aid": assessment_id},
    )).fetchall()

    return {
        "assessment": {
            "id": str(row[0]), "subject": row[1], "department": row[2],
            "training_date": str(row[3]) if row[3] else None,
            "training_method": row[4], "assessment_method": row[5], "trainer": row[6],
            "questions": (row[7] if isinstance(row[7], list) else json.loads(row[7])) if row[7] else [],
            "question_count": row[8], "full_score": row[9],
            "excellent_line": row[10], "pass_line": row[11],
            "trainee_names": (row[12] if isinstance(row[12], list) else json.loads(row[12])) if row[12] else [],
            "created_at": str(row[13]) if row[13] else None,
        },
        "scores": [
            {
                "id": str(s[0]), "employee_name": s[1], "employee_number": s[2],
                "wrong_questions": (s[3] if isinstance(s[3], list) else (json.loads(s[3]) if s[3] else [])), "total_score": s[4],
                "grade": s[5], "result_text": s[6],
                "assessed_date": str(s[7]) if s[7] else None,
            }
            for s in scores
        ],
    }


async def save_qa_scores(
    session: AsyncSession,
    hr_scope: HrAccessContext,
    assessment_id: UUID,
    payload: QaScoreSaveBody,
) -> None:
    """保存或更新考核成绩（含同步培训台账）。"""
    from datetime import date as _date

    score_emp_nos = [str(s.get("employee_number") or "").strip() for s in payload.scores]
    score_emp_nos = [no for no in score_emp_nos if no]

    # 受限用户：一次查询校验所有工号的名单部门（防向其他部门人员插台账）；
    # 授权带品种限定时再按行可见规则拦（与名单列表同一规则）；
    # 授权里「指定人员」的人两道校验都放行
    if not hr_scope.is_unrestricted:
        if hr_scope.data_scope == "self_only":
            if any(no != hr_scope.employee_number for no in score_emp_nos):
                raise HTTPException(403, "数据范围限制：仅可访问本人记录")
        else:
            if not hr_scope.scoped_departments:
                raise HTTPException(403, "数据范围限制：仅可访问本人相关数据")
            if score_emp_nos:
                roster_rows = (await session.execute(
                    text("SELECT employee_number, department, actual_department, "
                         "variety, concurrent_variety "
                         "FROM hr.training_roster_profiles "
                         "WHERE employee_number = ANY(:nos) AND is_deleted = false"),
                    {"nos": score_emp_nos},
                )).fetchall()
                roster_map = {r[0]: r for r in roster_rows}
                for no in score_emp_nos:
                    roster_row = roster_map.get(no)
                    if roster_row is None:
                        raise HTTPException(400, f"工号 {no} 不在培训人员名单中，无法保存成绩")
                    if hr_scope.is_named_person(no):
                        continue
                    if not any(d and d in hr_scope.scoped_departments for d in roster_row[1:3]):
                        raise HTTPException(403, f"数据范围限制：工号 {no}（{roster_row[1]}）不在授权部门内")
                    if hr_scope.scoped_varieties and not row_visible(
                        department=roster_row[1],
                        actual_department=roster_row[2],
                        variety=roster_row[3],
                        concurrent_variety=roster_row[4],
                        scoped_departments=hr_scope.scoped_departments,
                        restrictions=hr_scope.scoped_varieties,
                    ):
                        raise HTTPException(403, f"数据范围限制：工号 {no} 不在授权品种关联的人员内")

    def _d(v: str | None) -> date | None:
        if not v:
            return None
        try:
            return _date.fromisoformat(v)
        except (ValueError, TypeError):
            return None

    # 获取考核场次题目信息用于准确计分
    assess_row = (await session.execute(
        text("SELECT questions, full_score, excellent_line, pass_line, department FROM hr.qa_assessments WHERE id = :id AND is_deleted = false"),
        {"id": assessment_id},
    )).fetchone()
    if not assess_row:
        raise HTTPException(404, "考核场次不存在或已删除")
    _ensure_qa_assessment_access(hr_scope, assess_row[4])
    questions_data: list[dict[str, Any]] = []
    full_score_val = 100
    if assess_row:
        qs = assess_row[0]
        questions_data = qs if isinstance(qs, list) else (json.loads(qs) if isinstance(qs, str) else [])
        full_score_val = assess_row[1] or 100

    # 更新考核日期
    if payload.assessed_date:
        await session.execute(
            text("UPDATE hr.qa_assessments SET training_date = :d WHERE id = :id"),
            {"d": _d(payload.assessed_date), "id": assessment_id},
        )

    el, pl = _normalize_qa_lines(full_score_val, assess_row[2] or 90, assess_row[3] or 80)
    score_date = _d(payload.assessed_date)

    # 一次载入已有成绩：有工号按工号匹配（同名不同人互不覆盖），无工号才按姓名
    existing_rows = (await session.execute(
        text("SELECT id, employee_number, employee_name FROM hr.qa_assessment_scores "
             "WHERE assessment_id = :aid AND is_deleted = false"),
        {"aid": assessment_id},
    )).fetchall()
    by_emp = {r[1]: r[0] for r in existing_rows if r[1]}
    by_name: dict[str, list[tuple[UUID, str | None]]] = {}
    for r in existing_rows:
        by_name.setdefault(r[2], []).append((r[0], r[1]))

    score_updates: list[dict[str, Any]] = []
    score_inserts: list[dict[str, Any]] = []
    scored_rows: list[tuple[str, str, int | float]] = []
    for s in payload.scores:
        name = str(s.get("employee_name") or "").strip()
        if not name:
            continue
        emp_no = str(s.get("employee_number") or "").strip()
        wrong = [i for i in (s.get("wrong_questions") or []) if isinstance(i, int)]
        # 根据实际题目分值计算总分（题目分值可为 x.5，总分可为小数）
        score: int | float
        if questions_data:
            deduction = sum(
                (questions_data[i - 1].get("score", 10) if isinstance(questions_data[i - 1], dict) else 10)
                for i in wrong if 1 <= i <= len(questions_data)
            )
            score = max(0, full_score_val - deduction)
        else:
            per_q = full_score_val / max(len(questions_data) or 10, 1)
            score = max(0, full_score_val - len(wrong) * int(per_q))

        grade = "优秀" if score >= el else ("合格" if score >= pl else "不合格")
        result_text = f"第{'、'.join(str(i) for i in sorted(wrong))}题错误" if wrong else "全对"
        existing_id = by_emp.get(emp_no) if emp_no else None
        if existing_id is None:
            name_only = [rid for rid, en in by_name.get(name, []) if not en]
            if len(name_only) == 1:
                existing_id = name_only[0]
        params = {
            "en": emp_no, "wq": json.dumps(wrong), "ts": score,
            "g": grade, "rt": result_text, "ad": score_date, "nm": name,
        }
        if existing_id:
            params.pop("nm", None)
            params["id"] = existing_id
            score_updates.append(params)
        else:
            sid = uuid4()
            params.update({"sid": sid, "aid": assessment_id})
            score_inserts.append(params)
            if emp_no:
                by_emp[emp_no] = sid
        scored_rows.append((name, emp_no, score))

    if score_updates:
        await session.execute(
            text("UPDATE hr.qa_assessment_scores SET wrong_questions=:wq, total_score=:ts, "
                 "assessed_date=:ad, grade=:g, result_text=:rt, "
                 "employee_number=COALESCE(NULLIF(:en,''), employee_number) WHERE id=:id"),
            score_updates,
        )
    if score_inserts:
        await session.execute(
            text("INSERT INTO hr.qa_assessment_scores "
                 "(id, assessment_id, employee_name, employee_number, wrong_questions, "
                 " total_score, grade, result_text, assessed_date) "
                 "VALUES (:sid, :aid, :nm, :en, :wq, :ts, :g, :rt, :ad)"),
            score_inserts,
        )

    await session.flush()

    # 同步写入培训台账（批量预载 + executemany，避免逐人往返）
    assessment = (await session.execute(
        text("SELECT subject, training_date, training_method, trainer FROM hr.qa_assessments WHERE id = :id"),
        {"id": assessment_id},
    )).fetchone()
    if assessment:
        subj, train_date, method, trainer = assessment
        ledger_date = score_date or train_date or _date.today()
        missing_names = sorted({name for name, no, _ in scored_rows if not no})
        name_to_no: dict[str, str] = {}
        if missing_names:
            dept_sql, dept_params = name_lookup_scope(hr_scope, assess_row[4] or None)
            roster_rows = (await session.execute(
                text("SELECT name, employee_number FROM hr.training_roster_profiles "
                     "WHERE name = ANY(:names) AND is_deleted = false "
                     + dept_sql +
                     "ORDER BY CASE WHEN status = '在职' THEN 0 ELSE 1 END, employee_number"),
                {"names": missing_names, **dept_params},
            )).fetchall()
            grouped: dict[str, list[str]] = {}
            for nm, no in roster_rows:
                if no:
                    grouped.setdefault(nm, []).append(no)
            # 同名多人时不做猜测，跳过该行
            name_to_no = {nm: nos[0] for nm, nos in grouped.items() if len(nos) == 1}
        resolved: dict[str, int | float] = {}
        for name, emp_no, score in scored_rows:
            emp_no = emp_no or name_to_no.get(name, "")
            if emp_no:
                resolved[emp_no] = score

        existing_ledger: dict[str, object] = {}
        if resolved:
            ledger_rows = (await session.execute(
                text("SELECT id, employee_number FROM hr.training_ledgers "
                     "WHERE employee_number = ANY(:nos) AND training_date = :td "
                     "AND training_subject = :ts AND is_deleted = false"),
                {"nos": list(resolved), "td": ledger_date, "ts": subj},
            )).fetchall()
            existing_ledger = {r[1]: r[0] for r in ledger_rows}

        ledger_updates: list[dict[str, Any]] = []
        ledger_inserts: list[dict[str, Any]] = []
        for emp_no, score in resolved.items():
            if emp_no in existing_ledger:
                ledger_updates.append({
                    "ar": format_score(score), "tm": method, "t": trainer, "id": existing_ledger[emp_no],
                })
            else:
                ledger_inserts.append({
                    "en": emp_no, "td": ledger_date, "ts": subj,
                    "tm": method, "t": trainer, "ar": format_score(score),
                })
        if ledger_updates:
            await session.execute(
                text("UPDATE hr.training_ledgers SET assessment_result = :ar, training_method = :tm, "
                     "trainer = :t, updated_at = now() WHERE id = :id"),
                ledger_updates,
            )
        if ledger_inserts:
            await session.execute(
                text("INSERT INTO hr.training_ledgers (id, employee_number, training_date, training_subject, "
                     "training_method, trainer, assessment_result, source_type) "
                     "VALUES (gen_random_uuid(), :en, :td, :ts, :tm, :t, :ar, 'qa_assessment')"),
                ledger_inserts,
            )

    await session.commit()


async def random_qa_scores(
    session: AsyncSession,
    hr_scope: HrAccessContext,
    assessment_id: UUID,
    excellent_ratio: float,
    pass_ratio: float | None,
    excellent_line: int | None,
    pass_line: int | None,
) -> list[dict[str, Any]]:
    """按优秀/合格比例随机赋分。

    优秀率+合格率由人员自行填写，余量自动为不合格（分数落在合格线以下）。
    优秀档每人的总分恒严格大于合格档每人（12-14 用户要求，与导出材料
    自动生成分共用一套口径，见 qa_auto_scores）。
    """
    import random as _random
    asmt = (await session.execute(
        text("SELECT id, full_score, excellent_line, pass_line, trainee_names, questions, department FROM hr.qa_assessments WHERE id = :id AND is_deleted = false"),
        {"id": assessment_id},
    )).fetchone()
    if not asmt:
        raise HTTPException(404, "考核场次不存在")
    _ensure_qa_assessment_access(hr_scope, asmt[6])
    full_score_val = asmt[1] or 100
    el = excellent_line if excellent_line is not None else (asmt[2] or 90)
    pl = pass_line if pass_line is not None else (asmt[3] or 80)
    questions_raw = asmt[5]
    questions = questions_raw if isinstance(questions_raw, list) else (json.loads(questions_raw) if questions_raw else [])
    trainee_raw = asmt[4]
    all_names = trainee_raw if isinstance(trainee_raw, list) else (json.loads(trainee_raw) if trainee_raw else [])

    # 去重 + 保证顺序
    unique_names = list(dict.fromkeys(str(n).strip() for n in all_names if str(n).strip()))
    total = len(unique_names)
    if total == 0:
        raise HTTPException(400, "没有受训人员")
    if pass_ratio is not None and excellent_ratio + pass_ratio > 1:
        raise HTTPException(400, "优秀率与合格率之和不能超过 1")
    # 历史场次可能仍是 90/80 而满分不足 90，收敛后再生成
    el, pl = _normalize_qa_lines(full_score_val, el, pl)
    # 一次载入姓名→工号（限定本场次部门，这条授权里指定的人员算本场次部门的成员；同名多人不猜测）
    dept_sql, dept_params = name_lookup_scope(hr_scope, asmt[6] or None)
    roster_rows = (await session.execute(
        text("SELECT name, employee_number FROM hr.training_roster_profiles "
             "WHERE name = ANY(:names) AND is_deleted = false "
             + dept_sql +
             "ORDER BY CASE WHEN status = '在职' THEN 0 ELSE 1 END, employee_number"),
        {"names": unique_names, **dept_params},
    )).fetchall()
    grouped: dict[str, list[str]] = {}
    for nm, no in roster_rows:
        if no:
            grouped.setdefault(nm, []).append(no)
    name_to_no = {nm: nos[0] for nm, nos in grouped.items() if len(nos) == 1}
    # 四舍五入分配人数：默认 0.3/0.7 在 7 人场次应为 2 优 5 合格，
    # 截断会把余量静默打成不合格
    excellent_count = int(total * excellent_ratio + 0.5)
    pass_count = int(total * (pass_ratio or 0) + 0.5)
    indices = list(range(total))
    _random.shuffle(indices)
    excellent_set = set(indices[:excellent_count])
    pass_set: set[int] = set()
    if pass_ratio is not None:
        pass_set = set(indices[excellent_count:excellent_count + pass_count])

    scores: list[dict[str, Any]] = []
    q_scores = [q.get("score", 10) if isinstance(q, dict) else 10 for q in questions]
    today = date.today()

    # 随机选择错题直到分数落到目标区间（取分实现在 qa_auto_scores，导出自动生成分共用）；
    # 题目分值较粗导致无组合落入区间时（如 4 题×25 分目标 [80,89]），
    # 取距区间最近的兜底组合，避免目标合格的学员直接得满分（优秀）
    from app.modules.hr.service.qa_auto_scores import pick_wrong_for_band

    # 先逐人按档位随机取分，再统一施加「优秀 > 合格」约束
    rng = _random.Random()
    picks: list[dict[str, Any]] = []
    for i, name in enumerate(unique_names):
        is_excellent = i in excellent_set
        is_fail = pass_ratio is not None and i not in excellent_set and i not in pass_set
        # 目标区间：优秀 [el, 满分]，合格 [pl, el-1]，不合格 [0, pl-1]
        if is_fail:
            kind, min_target, max_target = "fail", 0, pl - 1
        elif is_excellent:
            kind, min_target, max_target = "excellent", el, full_score_val
        else:
            kind, min_target, max_target = "pass", pl, el - 1
        wrong, deduction = pick_wrong_for_band(q_scores, min_target, max_target, rng, full=full_score_val)
        picks.append({"name": name, "kind": kind, "wrong": wrong, "score": max(0, full_score_val - deduction)})

    # 优秀档每人的总分必须严格大于合格档每人：合格档有人因分值粗兜底落到
    # 优秀档最低分之上时，重新取分并强制压到合格线下方（不合格档维持原口径）
    excellent_floor = min((p["score"] for p in picks if p["kind"] == "excellent"), default=None)
    if excellent_floor is not None:
        for p in picks:
            if p["kind"] == "pass" and p["score"] >= excellent_floor:
                wrong, deduction = pick_wrong_for_band(
                    q_scores, pl, el - 1, rng, full=full_score_val, prefer_below=True,
                )
                p["wrong"], p["score"] = wrong, max(0, full_score_val - deduction)

    for p in picks:
        emp_no = name_to_no.get(p["name"], "")
        wrong = sorted(p["wrong"])
        score = p["score"]
        result_text = f"第{'、'.join(str(i) for i in wrong)}题错误" if wrong else "全对"
        scores.append({
            "employee_name": p["name"],
            "employee_number": emp_no,
            "wrong_questions": wrong,
            "total_score": score,
            "grade": "优秀" if score >= el else ("合格" if score >= pl else "不合格"),
            "result_text": result_text,
            "assessed_date": today,
        })

    # 批量写入数据库（有工号按工号匹配，无工号才按姓名）
    existing_rows = (await session.execute(
        text("SELECT id, employee_number, employee_name FROM hr.qa_assessment_scores "
             "WHERE assessment_id = :aid AND is_deleted = false"),
        {"aid": assessment_id},
    )).fetchall()
    by_emp = {r[1]: r[0] for r in existing_rows if r[1]}
    by_name: dict[str, list[tuple[UUID, str | None]]] = {}
    for r in existing_rows:
        by_name.setdefault(r[2], []).append((r[0], r[1]))
    updates: list[dict[str, Any]] = []
    inserts: list[dict[str, Any]] = []
    for s in scores:
        emp_no = s["employee_number"]
        existing_id = by_emp.get(emp_no) if emp_no else None
        if existing_id is None:
            name_only = [rid for rid, en in by_name.get(s["employee_name"], []) if not en]
            if len(name_only) == 1:
                existing_id = name_only[0]
        params = {
            "en": emp_no, "wq": json.dumps(s["wrong_questions"]),
            "ts": s["total_score"], "g": s["grade"], "rt": s["result_text"],
            "ad": s["assessed_date"], "nm": s["employee_name"],
        }
        if existing_id:
            params.pop("nm", None)
            params["id"] = existing_id
            updates.append(params)
        else:
            sid = uuid4()
            params.update({"sid": sid, "aid": assessment_id})
            inserts.append(params)
            if emp_no:
                by_emp[emp_no] = sid
    if updates:
        await session.execute(
            text("UPDATE hr.qa_assessment_scores SET wrong_questions=:wq, total_score=:ts, "
                 # 与 save_qa_scores 同口径：空工号不覆盖原值（防行从此匹配不上人）
                 "employee_number=COALESCE(NULLIF(:en,''), employee_number), "
                 "assessed_date=:ad, grade=:g, result_text=:rt WHERE id=:id"),
            updates,
        )
    if inserts:
        await session.execute(
            text("INSERT INTO hr.qa_assessment_scores "
                 "(id, assessment_id, employee_name, employee_number, wrong_questions, "
                 " total_score, grade, result_text, assessed_date) "
                 "VALUES (:sid, :aid, :nm, :en, :wq, :ts, :g, :rt, :ad)"),
            inserts,
        )
    await session.commit()
    return scores


async def sync_qa_to_ledger(
    session: AsyncSession,
    hr_scope: HrAccessContext,
    assessment_id: UUID,
) -> tuple[dict[str, Any], str]:
    """将考核场次的成绩批量同步到培训台账；返回（data, message）供路由拼响应。"""
    from datetime import date as _date

    # 获取考核场次
    assess = (await session.execute(
        text("SELECT subject, training_date, training_method, trainer, department FROM hr.qa_assessments WHERE id = :id AND is_deleted = false"),
        {"id": assessment_id},
    )).fetchone()
    if not assess:
        raise HTTPException(404, "考核场次不存在")
    _ensure_qa_assessment_access(hr_scope, assess[4])

    subj, train_date, method, trainer = assess[0], assess[1], assess[2], assess[3]
    td = train_date or _date.today()

    # 获取所有成绩
    scores = (await session.execute(
        text("SELECT employee_name, employee_number, total_score FROM hr.qa_assessment_scores WHERE assessment_id = :aid AND is_deleted = false"),
        {"aid": assessment_id},
    )).fetchall()

    if not scores:
        raise HTTPException(400, "该考核场次还没有成绩记录，请先保存成绩")

    synced = 0
    updated = 0
    no_emp = 0
    no_emp_names: list[str] = []

    missing_names = sorted({name for name, emp_no, _ in scores if not emp_no and name})
    name_to_no: dict[str, str] = {}
    if missing_names:
        dept_sql, dept_params = name_lookup_scope(hr_scope, assess[4] or None)
        roster_rows = (await session.execute(
            text("SELECT name, employee_number FROM hr.training_roster_profiles "
                 "WHERE name = ANY(:names) AND is_deleted = false "
                 + dept_sql +
                 "ORDER BY CASE WHEN status = '在职' THEN 0 ELSE 1 END, employee_number"),
            {"names": missing_names, **dept_params},
        )).fetchall()
        grouped: dict[str, list[str]] = {}
        for nm, no in roster_rows:
            if no:
                grouped.setdefault(nm, []).append(no)
        # 同名多人时不做猜测
        name_to_no = {nm: nos[0] for nm, nos in grouped.items() if len(nos) == 1}

    resolved: dict[str, int] = {}
    for name, emp_no, score in scores:
        emp_no = emp_no or name_to_no.get(name, "")
        if not emp_no:
            no_emp += 1
            no_emp_names.append(name or "?")
            continue
        resolved[emp_no] = score or 0

    existing_ledger: dict[str, object] = {}
    if resolved:
        ledger_rows = (await session.execute(
            text("SELECT id, employee_number FROM hr.training_ledgers "
                 "WHERE employee_number = ANY(:nos) AND training_date = :td "
                 "AND training_subject = :ts AND is_deleted = false"),
            {"nos": list(resolved), "td": td, "ts": subj},
        )).fetchall()
        existing_ledger = {r[1]: r[0] for r in ledger_rows}

    ledger_updates: list[dict[str, Any]] = []
    ledger_inserts: list[dict[str, Any]] = []
    for emp_no, score in resolved.items():
        # 成绩文本按分值打印口径（x.5 保留、整数不带 .0）：QaAssessmentScore 转 Float 后
        # 库里读出来是 95.0，直接 str() 会把「95」写成「95.0」
        score_text = format_score(score) or str(score)
        if emp_no in existing_ledger:
            ledger_updates.append({
                "ar": score_text, "tm": method or "", "t": trainer or "",
                "id": existing_ledger[emp_no],
            })
        else:
            ledger_inserts.append({
                "en": emp_no, "td": td, "ts": subj,
                "tm": method or "", "t": trainer or "", "ar": score_text,
            })
    if ledger_updates:
        await session.execute(
            text("UPDATE hr.training_ledgers SET assessment_result = :ar, "
                 "training_method = :tm, trainer = :t, updated_at = now() WHERE id = :id"),
            ledger_updates,
        )
        updated = len(ledger_updates)
    if ledger_inserts:
        await session.execute(
            text("INSERT INTO hr.training_ledgers (id, employee_number, training_date, "
                 "training_subject, training_method, trainer, assessment_result, source_type) "
                 "VALUES (gen_random_uuid(), :en, :td, :ts, :tm, :t, :ar, 'qa_assessment')"),
            ledger_inserts,
        )
        synced = len(ledger_inserts)

    await session.commit()

    msg = f"已同步 {synced} 人到培训台账"
    if updated:
        msg += f"，更新 {updated} 人已有成绩"
    if no_emp:
        msg += f"，{no_emp} 人缺工号未同步"
        if no_emp_names:
            msg += f"（{'、'.join(no_emp_names[:5])}{'...' if len(no_emp_names) > 5 else ''}）"

    return {"synced": synced, "updated": updated, "skipped": 0, "no_emp": no_emp}, msg


async def delete_qa_assessment(
    session: AsyncSession,
    hr_scope: HrAccessContext,
    assessment_id: UUID,
) -> None:
    """软删除考核场次及关联成绩（受限用户仅可删除授权部门场次）。"""
    row = (await session.execute(
        text("SELECT department FROM hr.qa_assessments WHERE id = :id AND is_deleted = false"),
        {"id": assessment_id},
    )).fetchone()
    if not row:
        raise HTTPException(404, "考核场次不存在")
    _ensure_qa_assessment_access(hr_scope, row[0])
    await session.execute(text("UPDATE hr.qa_assessments SET is_deleted = true WHERE id = :id"), {"id": assessment_id})
    await session.execute(text("UPDATE hr.qa_assessment_scores SET is_deleted = true WHERE assessment_id = :id"), {"id": assessment_id})
    await session.flush()
