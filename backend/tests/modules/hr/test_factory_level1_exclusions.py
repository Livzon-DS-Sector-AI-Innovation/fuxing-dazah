"""厂级一级名单手动移出：移出/恢复、刷新后保留、与手动补充互斥、二级培训师跟着变、覆盖核查单列。

业务背景：一级名单按规则合成（发起部门全员 + 勾选部门全员 + 角色），个别人这场培训不需要
（长期不在岗、岗位不相关等），HR 要能把他移出。刷新名单是按规则重算的，移出必须记下来才不会回来。
共享开发库有真实名单，断言一律围绕自己造的人做成员式判断。
"""

from typing import Any

from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.hr.models import TrainingRosterProfile
from app.modules.hr.service.factory_training import (
    apply_exclusions,
    build_dept_plan,
    normalize_exclusions,
)
from tests.modules.hr.conftest import _rand
from tests.modules.hr.test_factory_training import (
    _add_profile,
    _add_role_config,
    _batch_record,
    _unique_dept,
)

_EXCLUSIONS_URL = "/api/v1/hr/factory-training/batches/{batch_id}/roster/exclusions"


async def _create_batch(client: AsyncClient, initiator: str, **fields: Any) -> str:
    """发起一个厂级培训批次（发起部门全员参加一级），返回批次 ID。"""
    res = await client.post("/api/v1/hr/factory-training/batches", json={
        "year": 2026, "subject": f"移出培训{_rand()}", "initiator_department": initiator, **fields,
    })
    assert res.status_code == 201, res.text
    batch_id: str = res.json()["data"]["id"]
    return batch_id


async def _detail(client: AsyncClient, batch_id: str) -> dict[str, Any]:
    """批次详情（一级名单、移出名单、二级记录都在里面）。"""
    res = await client.get(f"/api/v1/hr/factory-training/batches/{batch_id}")
    assert res.status_code == 200, res.text
    data: dict[str, Any] = res.json()["data"]
    return data


async def _set_exclusions(
    client: AsyncClient, batch_id: str, exclusions: list[dict[str, Any]]
) -> dict[str, Any]:
    """保存移出名单（全量），返回批次详情。"""
    res = await client.put(_EXCLUSIONS_URL.format(batch_id=batch_id), json={"exclusions": exclusions})
    assert res.status_code == 200, res.text
    data: dict[str, Any] = res.json()["data"]
    return data


def _row(profile: TrainingRosterProfile) -> dict[str, Any]:
    """名单里的一行（移出接口要的就是名单行的形状）。"""
    return {
        "employee_number": profile.employee_number, "name": profile.name,
        "department": profile.department, "roles": [], "reasons": ["发起部门全员"],
    }


def _numbers(rows: list[dict[str, Any]]) -> set[str]:
    return {row["employee_number"] for row in rows}


class TestExcludeAndRestore:
    async def test_excluded_member_leaves_roster_and_stays_out_after_refresh(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """移出发起部门的一个人：他不在一级名单里；按规则刷新名单后仍然不在，移出记录留着。"""
        d_init = _unique_dept("安环")
        kept = await _add_profile(db_session, name=f"在训{_rand()}", department=d_init)
        gone = await _add_profile(db_session, name=f"不在{_rand()}", department=d_init)
        batch_id = await _create_batch(client, d_init)
        assert gone.employee_number in _numbers((await _detail(client, batch_id))["level1_roster"])

        data = await _set_exclusions(client, batch_id, [_row(gone)])
        roster = _numbers(data["level1_roster"])
        assert kept.employee_number in roster and gone.employee_number not in roster
        assert [(x["employee_number"], x["name"], x["department"]) for x in data["level1_exclusions"]] == [
            (gone.employee_number, gone.name, d_init)
        ]

        res = await client.post(f"/api/v1/hr/factory-training/batches/{batch_id}/roster/refresh")
        assert res.status_code == 200, res.text
        refreshed = res.json()["data"]
        assert gone.employee_number not in _numbers(refreshed["level1_roster"])
        assert kept.employee_number in _numbers(refreshed["level1_roster"])
        assert [x["employee_number"] for x in refreshed["level1_exclusions"]] == [gone.employee_number]

    async def test_excluded_person_is_not_on_level1_sign_in_sheet(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """生成一级材料时签到表上没有已移出的人（材料和名单是同一份）。"""
        import zipfile
        from io import BytesIO

        from docx import Document

        d_init = _unique_dept("安环")
        kept = await _add_profile(db_session, name=f"在训{_rand()}", department=d_init)
        gone = await _add_profile(db_session, name=f"不在{_rand()}", department=d_init)
        batch_id = await _create_batch(client, d_init, level1_date="2026-06-01", subject=f"移出培训{_rand()}")
        await _set_exclusions(client, batch_id, [_row(gone)])

        res = await client.post(f"/api/v1/hr/factory-training/batches/{batch_id}/level1-materials")
        assert res.status_code == 200, res.text
        with zipfile.ZipFile(BytesIO(res.content)) as zf:
            sign_in = Document(BytesIO(zf.read("培训签到表.docx")))
        text = "\n".join(cell.text for table in sign_in.tables for row in table.rows for cell in row.cells)
        assert kept.name in text and gone.name not in text

    async def test_restore_brings_person_back(self, db_session: AsyncSession, client: AsyncClient) -> None:
        """恢复 = 从移出名单里去掉：规则名单里还有他，重算后回到一级名单。"""
        d_init = _unique_dept("安环")
        await _add_profile(db_session, name=f"在训{_rand()}", department=d_init)
        gone = await _add_profile(db_session, name=f"不在{_rand()}", department=d_init)
        batch_id = await _create_batch(client, d_init)
        await _set_exclusions(client, batch_id, [_row(gone)])

        data = await _set_exclusions(client, batch_id, [])
        assert data["level1_exclusions"] == []
        assert gone.employee_number in _numbers(data["level1_roster"])

    async def test_exclusions_are_deduplicated_and_missing_name_filled(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """移出名单按工号去重；没带姓名的按培训名单补上，「已移出」列表才显示得出是谁。"""
        d_init = _unique_dept("安环")
        await _add_profile(db_session, name=f"在训{_rand()}", department=d_init)
        gone = await _add_profile(db_session, name=f"不在{_rand()}", department=d_init)
        batch_id = await _create_batch(client, d_init)

        data = await _set_exclusions(client, batch_id, [
            {"employee_number": gone.employee_number},
            {"employee_number": gone.employee_number, "name": gone.name},
            {"employee_number": "  "},
        ])
        assert data["level1_exclusions"] == [{
            "employee_number": gone.employee_number, "name": gone.name,
            "department": "", "roles": [], "reasons": [], "was_extra": False,
        }]
        assert gone.employee_number not in _numbers(data["level1_roster"])


class TestExclusionVsExtras:
    async def test_manual_extra_excluded_is_listed_and_restored_as_extra(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """手动补进来的人也能移出：从补充名单拿掉、记进移出名单（覆盖核查才知道他不是漏训）；恢复时补回手动补充。"""
        d_init, d_other = _unique_dept("安环"), _unique_dept("仓储")
        member = await _add_profile(db_session, name=f"在训{_rand()}", department=d_init)
        extra = await _add_profile(db_session, name=f"补进{_rand()}", department=d_other)
        batch_id = await _create_batch(client, d_init)
        res = await client.put(
            f"/api/v1/hr/factory-training/batches/{batch_id}/roster/extras",
            json={"extras": [{"employee_number": extra.employee_number, "name": extra.name}]},
        )
        assert extra.employee_number in _numbers(res.json()["data"]["level1_roster"])

        data = await _set_exclusions(client, batch_id, [_row(extra)])
        roster = _numbers(data["level1_roster"])
        assert member.employee_number in roster and extra.employee_number not in roster
        assert data["level1_extras"] == []
        assert [(x["employee_number"], x["was_extra"]) for x in data["level1_exclusions"]] == [
            (extra.employee_number, True)
        ]

        restored = await _set_exclusions(client, batch_id, [])
        assert restored["level1_exclusions"] == []
        assert extra.employee_number in _numbers(restored["level1_roster"])  # 规则带不回来，靠补回手动补充
        assert [e["employee_number"] for e in restored["level1_extras"]] == [extra.employee_number]

    async def test_re_adding_excluded_person_via_extras_clears_the_exclusion(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """移出过的人又在「手动补人」里选回来：以最后一次操作为准，他参加一级培训，移出记录清掉。"""
        d_init = _unique_dept("安环")
        await _add_profile(db_session, name=f"在训{_rand()}", department=d_init)
        gone = await _add_profile(db_session, name=f"不在{_rand()}", department=d_init)
        batch_id = await _create_batch(client, d_init)
        await _set_exclusions(client, batch_id, [_row(gone)])

        res = await client.put(
            f"/api/v1/hr/factory-training/batches/{batch_id}/roster/extras",
            json={"extras": [{"employee_number": gone.employee_number, "name": gone.name}]},
        )
        data = res.json()["data"]
        assert gone.employee_number in _numbers(data["level1_roster"])
        assert data["level1_exclusions"] == []

        # 之后再刷新：规则会把他带回来，而移出记录已经清了，不会再被挡掉
        refreshed = (await client.post(
            f"/api/v1/hr/factory-training/batches/{batch_id}/roster/refresh"
        )).json()["data"]
        assert gone.employee_number in _numbers(refreshed["level1_roster"])


class TestExcludedRoleHolder:
    async def test_excluded_trainer_stops_being_level2_trainer_and_restore_recreates(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """移出某部门唯一的一级培训师：他不再当该部门的二级培训师；没登记过的二级任务撤掉，恢复后重建。"""
        d_train, d_init = _unique_dept("提炼"), _unique_dept("安环")
        trainer = await _add_profile(db_session, name=f"训师{_rand()}", department=d_train)
        await _add_profile(db_session, name=f"员一{_rand()}", department=d_train)
        await _add_profile(db_session, name=f"发一{_rand()}", department=d_init)
        await _add_role_config(db_session, display_department=d_train, trainer=trainer.name)
        batch_id = await _create_batch(client, d_init)
        record = await _batch_record(client, batch_id, d_train)
        assert [t["employee_number"] for t in record["trainers"]] == [trainer.employee_number]

        data = await _set_exclusions(client, batch_id, [
            {"employee_number": trainer.employee_number, "name": trainer.name,
             "department": d_train, "roles": ["一级培训师"], "reasons": [f"一级培训师（{d_train}）"]},
        ])
        # 这个部门开展不了二级了：未登记的二级任务撤掉，部门归属标成「none」
        assert data["level1_meta"]["dept_plan"][d_train]["mode"] == "none"
        assert all(r["department"] != d_train for r in (await _detail(client, batch_id))["records"])
        assert trainer.employee_number not in _numbers(data["level1_roster"])

        restored = await _set_exclusions(client, batch_id, [])
        assert restored["level1_meta"]["dept_plan"][d_train]["mode"] == "level2"
        record_again = await _batch_record(client, batch_id, d_train)
        assert record_again["id"] == record["id"]  # 复活的是撤掉的那条，不是新插的（批次+部门是唯一约束）
        assert [t["employee_number"] for t in record_again["trainers"]] == [trainer.employee_number]

    async def test_excluded_person_can_be_trained_at_level2_of_their_department(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """移出一级的人可以回本部门的二级转训：登记二级名单时带得上，覆盖核查算他已覆盖。"""
        d_train, d_init = _unique_dept("提炼"), _unique_dept("安环")
        trainer = await _add_profile(db_session, name=f"训师{_rand()}", department=d_train)
        other = await _add_profile(db_session, name=f"训乙{_rand()}", department=d_train)
        member = await _add_profile(db_session, name=f"员一{_rand()}", department=d_train)
        await _add_profile(db_session, name=f"发一{_rand()}", department=d_init)
        await _add_role_config(
            db_session, display_department=d_train, trainer=f"{trainer.name},{other.name}"
        )
        # 登记二级转训日期 2026-12-10：一级日期须更早（2026-12-14 起后端校验二级不得早于一级）
        batch_id = await _create_batch(client, d_init, level1_date="2026-12-01")
        await _set_exclusions(client, batch_id, [
            {"employee_number": trainer.employee_number, "name": trainer.name},
        ])
        record = await _batch_record(client, batch_id, d_train)  # 还有一位一级培训师撑着二级
        assert record is not None

        res = await client.put(
            f"/api/v1/hr/factory-training/batches/{batch_id}/records/{record['id']}",
            json={"training_date": "2026-12-10", "trainees": [
                {"employee_number": trainer.employee_number, "name": trainer.name},
                {"employee_number": member.employee_number, "name": member.name},
            ]},
        )
        assert res.status_code == 200, res.text
        assert res.json()["data"]["trainees_dropped"] == 0  # 移出一级后不再是「已参加一级」，带得上

        coverage = (await client.get(
            f"/api/v1/hr/factory-training/batches/{batch_id}/coverage"
        )).json()["data"]
        # 移出一级后在二级学了 = 已覆盖：既不算漏训，也不列在「已移出」里
        assert trainer.employee_number not in _numbers(coverage["uncovered"])
        assert trainer.employee_number not in _numbers(coverage["excluded"])


    async def test_removed_record_is_revived_instead_of_inserted_again(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """部门的二级任务撤掉后又恢复：复活原来那条记录。(批次, 部门) 是唯一约束，软删的行还占着位，再插一条会撞约束。"""
        d_train, d_init = _unique_dept("提炼"), _unique_dept("安环")
        trainer = await _add_profile(db_session, name=f"训师{_rand()}", department=d_train)
        await _add_profile(db_session, name=f"员一{_rand()}", department=d_train)
        await _add_profile(db_session, name=f"发一{_rand()}", department=d_init)
        await _add_role_config(db_session, display_department=d_train, trainer=trainer.name)
        batch_id = await _create_batch(client, d_init)
        first = await _batch_record(client, batch_id, d_train)

        # 一个角色都不带：该部门开展不了二级，未登记的二级任务撤掉
        res = await client.put(f"/api/v1/hr/factory-training/batches/{batch_id}", json={"include_roles": []})
        assert res.status_code == 200, res.text
        assert d_train in res.json()["data"]["level2_removed"]

        res2 = await client.put(f"/api/v1/hr/factory-training/batches/{batch_id}", json={"include_roles": ["一级培训师"]})
        assert res2.status_code == 200, res2.text
        assert d_train in res2.json()["data"]["level2_created"]
        again = await _batch_record(client, batch_id, d_train)
        assert again["id"] == first["id"]  # 复活的是同一条，不是新插的
        assert again["status"] == "待转训"
        assert [t["employee_number"] for t in again["trainers"]] == [trainer.employee_number]


class TestCoverageListsExcluded:
    async def test_excluded_are_listed_separately_and_not_counted_as_missed(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """覆盖核查：已移出的人单列在 excluded 里、不算漏训；没培训的照常点名；三项加起来等于在职人数。"""
        d_init, d_none = _unique_dept("安环"), _unique_dept("仓储")
        kept = await _add_profile(db_session, name=f"在训{_rand()}", department=d_init)
        gone = await _add_profile(db_session, name=f"不在{_rand()}", department=d_init)
        missed = await _add_profile(db_session, name=f"漏训{_rand()}", department=d_none)
        batch_id = await _create_batch(client, d_init)

        before = (await client.get(
            f"/api/v1/hr/factory-training/batches/{batch_id}/coverage"
        )).json()["data"]
        # 没移出时口径不变：已覆盖 + 未覆盖 = 在职
        assert before["total_active"] == before["covered_count"] + len(before["uncovered"])
        assert gone.employee_number not in _numbers(before["uncovered"])  # 发起部门全员，本来就覆盖了

        await _set_exclusions(client, batch_id, [_row(gone), _row(kept)])
        coverage = (await client.get(
            f"/api/v1/hr/factory-training/batches/{batch_id}/coverage"
        )).json()["data"]
        assert {kept.employee_number, gone.employee_number} <= set(_numbers(coverage["excluded"]))
        assert missed.employee_number in _numbers(coverage["uncovered"])
        assert kept.employee_number not in _numbers(coverage["uncovered"])
        assert coverage["excluded_count"] == len(coverage["excluded"])
        assert coverage["total_active"] == coverage["covered_count"] + len(coverage["uncovered"]) + coverage["excluded_count"]


class TestPreviewFollowsExclusions:
    async def test_preview_drops_excluded_and_keeps_lecturer_role_holder_cascadable(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """通知页重算一级名单带移出名单：移出的人不带；同时是角色人的授课人不进学员名单，但照常是该部门的二级培训师。"""
        d_init, d_x = _unique_dept("安环"), _unique_dept("提炼")
        member = await _add_profile(db_session, name=f"在训{_rand()}", department=d_init)
        gone = await _add_profile(db_session, name=f"不在{_rand()}", department=d_init)
        lecturer = await _add_profile(db_session, name=f"安讲{_rand()}", department=d_x)
        await _add_profile(db_session, name=f"员一{_rand()}", department=d_x)
        await _add_role_config(db_session, display_department=d_x, safety=lecturer.name)

        res = await client.post("/api/v1/hr/factory-training/level1-roster", json={
            "initiator_department": d_init, "level1_all_departments": [],
            "exclusions": [{"employee_number": gone.employee_number, "name": gone.name}],
            "trainer_text": lecturer.name,
        })
        assert res.status_code == 200, res.text
        data = res.json()["data"]
        rows = _numbers(data["rows"])
        assert member.employee_number in rows and gone.employee_number not in rows and lecturer.employee_number not in rows
        assert data["dept_plan"][d_x] == {"mode": "level2", "trainers": [lecturer.name], "member_count": 2}
        assert [item["employee_number"] for item in data["lecturers"]] == [lecturer.employee_number]

    async def test_preview_excluding_only_role_holder_leaves_department_unable_to_cascade(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """通知页重算时移出某部门唯一的角色人：该部门归属跟着变成开展不了二级（与批次快照同一口径）。"""
        d_init, d_train = _unique_dept("安环"), _unique_dept("提炼")
        trainer = await _add_profile(db_session, name=f"训师{_rand()}", department=d_train)
        await _add_profile(db_session, name=f"员一{_rand()}", department=d_train)
        await _add_profile(db_session, name=f"发一{_rand()}", department=d_init)
        await _add_role_config(db_session, display_department=d_train, trainer=trainer.name)

        body = {"initiator_department": d_init, "level1_all_departments": []}
        without = (await client.post("/api/v1/hr/factory-training/level1-roster", json=body)).json()["data"]
        assert without["dept_plan"][d_train]["mode"] == "level2"

        excluded = (await client.post("/api/v1/hr/factory-training/level1-roster", json={
            **body, "exclusions": [{"employee_number": trainer.employee_number, "name": trainer.name}],
        })).json()["data"]
        assert excluded["dept_plan"][d_train]["mode"] == "none"
        assert d_train in excluded["suggested_departments"]
        assert trainer.employee_number not in _numbers(excluded["rows"])


class TestWriteResponsesCarryLevel2Records:
    async def test_write_endpoints_return_records_like_detail(self, db_session: AsyncSession, client: AsyncClient) -> None:
        """移出 / 恢复 / 改考核方式 / 存题目 / 刷新名单的返回要带各部门二级记录，和详情接口一致：
        前端拿到写接口的返回会直接替换页面上的批次，不带 records 的话「二级转训登记」页签会空到重新进入为止。"""
        d_train, d_init = _unique_dept("提炼"), _unique_dept("安环")
        trainer = await _add_profile(db_session, name=f"训师{_rand()}", department=d_train)
        await _add_profile(db_session, name=f"员一{_rand()}", department=d_train)
        member = await _add_profile(db_session, name=f"发一{_rand()}", department=d_init)
        await _add_role_config(db_session, display_department=d_train, trainer=trainer.name)
        batch_id = await _create_batch(client, d_init)
        base = f"/api/v1/hr/factory-training/batches/{batch_id}"

        def record_keys(data: dict[str, Any]) -> list[tuple[Any, ...]]:
            return sorted((r["department"], r["status"]) for r in data["records"])

        expected = record_keys(await _detail(client, batch_id))
        assert (d_train, "待转训") in expected  # 这个部门有一级培训师，建批次时就生成了二级任务

        excluded = await _set_exclusions(client, batch_id, [_row(member)])
        assert record_keys(excluded) == expected
        assert member.employee_number not in _numbers(excluded["level1_roster"])
        restored = await _set_exclusions(client, batch_id, [])
        assert record_keys(restored) == expected

        res = await client.put(base, json={"assessment_method": "问答"})
        assert res.status_code == 200, res.text
        assert record_keys(res.json()["data"]) == expected
        assert res.json()["data"]["assessment_method"] == "问答"

        res = await client.put(f"{base}/questions", json={"questions": [{"question": "培训后做什么？", "answer": "记录"}]})
        assert res.status_code == 200, res.text
        assert record_keys(res.json()["data"]) == expected
        assert len(res.json()["data"]["assessment_questions"]) == 1

        res = await client.post(f"{base}/roster/refresh")
        assert res.status_code == 200, res.text
        assert record_keys(res.json()["data"]) == expected


class TestPureHelpers:
    def test_apply_exclusions_by_number_and_tolerates_unknown_numbers(self) -> None:
        """移出按工号认；名单里没有的工号（人已离职、角色配置变了）不报错，留着也不影响。"""
        rows = [{"employee_number": "A1"}, {"employee_number": "B2"}]
        assert apply_exclusions(rows, [{"employee_number": "A1"}]) == [{"employee_number": "B2"}]
        assert apply_exclusions(rows, [{"employee_number": "  "}, {"employee_number": "Z9"}]) == rows
        assert apply_exclusions(rows, None) == rows

    def test_normalize_exclusions_keeps_display_fields(self) -> None:
        """移出名单规整：按工号去重，姓名/部门/身份/缘由留着给「已移出」列表展示。"""
        assert normalize_exclusions([
            {"employee_number": " A1 ", "name": "张三", "department": " 提炼 ", "roles": ["安全员"], "reasons": ["安全员（提炼）"]},
            {"employee_number": "A1", "name": "张三"},
            {"name": "没有工号"},
        ]) == [{
            "employee_number": "A1", "name": "张三", "department": "提炼",
            "roles": ["安全员"], "reasons": ["安全员（提炼）"], "was_extra": False,
        }]
        assert normalize_exclusions([{"employee_number": "B2", "was_extra": True}])[0]["was_extra"] is True

    def test_build_dept_plan_modes(self) -> None:
        """部门归属按传进来的名单算：全员部门恒为一级；其余部门看名单里有没有该部门的角色人。"""
        profiles = [
            TrainingRosterProfile(employee_number="1", name="甲一", department="甲"),
            TrainingRosterProfile(employee_number="2", name="甲二", department="甲"),
            TrainingRosterProfile(employee_number="3", name="乙一", department="乙"),
        ]
        trainer_row = {"employee_number": "T1", "name": "训师", "reasons": ["一级培训师（乙）"]}
        plan = build_dept_plan(profiles, [trainer_row], ["甲"])
        assert plan["甲"]["mode"] == "level1_all" and plan["甲"]["member_count"] == 2
        assert plan["乙"] == {"mode": "level2", "trainers": ["训师"], "member_count": 1}
        # 把训师从名单里拿掉，乙就开展不了二级了
        assert build_dept_plan(profiles, [], ["甲"])["乙"]["mode"] == "none"

