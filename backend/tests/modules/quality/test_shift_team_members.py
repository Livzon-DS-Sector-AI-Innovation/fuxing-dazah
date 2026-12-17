"""排班班组成员的部门限定：只能新加质量控制部的人，已经在班组里的历史成员不受影响。

直接调端点函数（与 test_peak_results_api 同一写法）：不连数据库，人员部门/姓名与班组读写
都换成假实现，只验证业务口径——哪些人放行、哪些人拦下、报错里点名的是谁。
"""

from __future__ import annotations

import uuid
from types import SimpleNamespace
from typing import Any, cast

import pytest
from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

import app.modules.quality.repository as quality_repository
from app.modules.quality.api import _env as api
from app.modules.quality.repository import members_outside_shift_department
from app.modules.quality.schemas import ShiftTeamIn
from app.platform.identity.models import User

QC = "质量控制部（QC部）"
OTHER = "设备工程部"
FAKE_USER = cast("User", SimpleNamespace(id=uuid.uuid4()))  # 端点只用到当前用户的 id
NO_DB = cast(AsyncSession, None)  # 班组读写都换成了假实现，端点不会真的用这个会话


class People:
    """假通讯录：按姓名记部门，顶替身份平台的「按 ID 取部门名 / 姓名」两个查询。"""

    def __init__(self, **name_to_department: str | None) -> None:
        self.ids: dict[str, uuid.UUID] = {name: uuid.uuid4() for name in name_to_department}
        self.departments = {self.ids[name]: dept for name, dept in name_to_department.items()}

    def id_of(self, *names: str) -> list[uuid.UUID]:
        return [self.ids[name] for name in names]

    async def departments_of(self, db: Any, user_ids: Any) -> dict[uuid.UUID, str | None]:
        return {uid: self.departments[uid] for uid in user_ids if uid in self.departments}

    async def names_of(self, db: Any, user_ids: Any) -> dict[uuid.UUID, str]:
        by_id = {uid: name for name, uid in self.ids.items()}
        return {uid: by_id[uid] for uid in user_ids if uid in by_id}


@pytest.fixture
def saved_teams(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """当前用户没编入任何班组（不限组），班组保存不落库；返回值收集每次保存的入参。"""
    saved: list[dict[str, Any]] = []

    async def unrestricted(db: Any, user_id: uuid.UUID) -> set[str]:
        return set()

    async def upsert(db: Any, tid: uuid.UUID | None, data: dict[str, Any]) -> Any:
        saved.append(data)
        return SimpleNamespace(id=uuid.uuid4(), name=data["name"])

    monkeypatch.setattr(quality_repository, "user_shift_groups", unrestricted)
    monkeypatch.setattr(quality_repository, "upsert_shift_team", upsert)
    return saved


def use_people(monkeypatch: pytest.MonkeyPatch, people: People) -> None:
    """让端点从假通讯录查部门和姓名。"""
    monkeypatch.setattr(api, "get_user_departments", people.departments_of)
    monkeypatch.setattr(api, "get_user_names", people.names_of)


def existing_team(monkeypatch: pytest.MonkeyPatch, people: People, *member_names: str) -> None:
    """库里的现有班组：成员是指定的这几个人。"""
    member_ids = [str(people.ids[name]) for name in member_names]
    monkeypatch.setattr(
        quality_repository, "get_shift_team",
        lambda db, tid: _async(SimpleNamespace(id=tid, group_key="理化组", member_ids=member_ids)),
    )


def _async(value: Any) -> Any:
    async def getter() -> Any:
        return value

    return getter()


async def create(*members: uuid.UUID) -> Any:
    return await api.create_shift_team_endpoint(
        ShiftTeamIn(name="甲班", group_key="理化组", member_ids=list(members)), NO_DB, FAKE_USER,
    )


async def update(*members: uuid.UUID) -> Any:
    return await api.update_shift_team_endpoint(
        uuid.uuid4(), ShiftTeamIn(name="甲班", group_key="理化组", member_ids=list(members)), NO_DB, FAKE_USER,
    )


class TestMembersOutsideShiftDepartment:
    def test_department_name_prefix_is_the_rule(self) -> None:
        """部门名以「质量控制部」开头的都算范围内，带不带「（QC部）」后缀都认。"""
        people = People(甲=QC, 乙="质量控制部")
        assert members_outside_shift_department(people.id_of("甲", "乙"), people.departments) == []

    def test_other_departments_blank_and_unknown_are_outside(self) -> None:
        """别的部门（含名字相近的质量保证部）、没部门的、通讯录里查不到的，都算范围外，且保持传入顺序。"""
        people = People(甲="质量保证部（QA部）", 乙="检测组", 丙=None, 丁=QC)
        ids = people.id_of("丁", "甲", "丙", "乙")
        unknown = uuid.uuid4()  # 通讯录里没有的人
        ids.insert(2, unknown)
        assert members_outside_shift_department(ids, people.departments) == [
            ids[1], ids[2], ids[3], ids[4],
        ]


class TestCreateTeam:
    async def test_member_from_another_department_is_rejected(
        self, monkeypatch: pytest.MonkeyPatch, saved_teams: list[dict[str, Any]],
    ) -> None:
        """新建班组时带了别的部门的人：整次保存被拦下，报错点名是谁、哪个部门，班组不落库。"""
        people = People(甲=QC, 乙=OTHER, 丙=OTHER)
        use_people(monkeypatch, people)

        with pytest.raises(HTTPException) as caught:
            await create(*people.id_of("甲", "乙", "丙"))

        assert caught.value.status_code == 400
        assert "只能是质量控制部的人员" in str(caught.value.detail)
        assert "乙（设备工程部）、丙（设备工程部）" in str(caught.value.detail)
        assert saved_teams == []

    async def test_quality_control_members_are_accepted(
        self, monkeypatch: pytest.MonkeyPatch, saved_teams: list[dict[str, Any]],
    ) -> None:
        """成员全是质量控制部的：放行，成员按原样存进班组。"""
        people = People(甲=QC, 乙=QC)
        use_people(monkeypatch, people)
        member_ids = people.id_of("甲", "乙")

        await create(*member_ids)

        assert saved_teams[0]["member_ids"] == [str(uid) for uid in member_ids]

    async def test_empty_team_needs_no_member_lookup(
        self, monkeypatch: pytest.MonkeyPatch, saved_teams: list[dict[str, Any]],
    ) -> None:
        """先建空班组、以后再配成员：放行，而且不去查人员部门。"""
        async def must_not_query(db: Any, user_ids: Any) -> dict[uuid.UUID, str | None]:
            raise AssertionError("空班组不应查人员部门")

        monkeypatch.setattr(api, "get_user_departments", must_not_query)

        await create()

        assert saved_teams[0]["member_ids"] == []

    async def test_unknown_member_is_rejected(
        self, monkeypatch: pytest.MonkeyPatch, saved_teams: list[dict[str, Any]],
    ) -> None:
        """成员里有通讯录查不到的人（已删除或不存在）：按部门不明拦下。"""
        use_people(monkeypatch, People())

        with pytest.raises(HTTPException) as caught:
            await create(uuid.uuid4())

        assert caught.value.status_code == 400
        assert "未知部门" in str(caught.value.detail)
        assert saved_teams == []


class TestUpdateTeam:
    async def test_legacy_member_can_stay_while_adding_quality_control(
        self, monkeypatch: pytest.MonkeyPatch, saved_teams: list[dict[str, Any]],
    ) -> None:
        """班组里早就有别的部门的人：新加质量控制部的人时放行，历史成员原样保留。"""
        people = People(老人=OTHER, 新人=QC)
        use_people(monkeypatch, people)
        existing_team(monkeypatch, people, "老人")

        await update(*people.id_of("老人", "新人"))

        assert saved_teams[0]["member_ids"] == [str(people.ids["老人"]), str(people.ids["新人"])]

    async def test_removing_legacy_member_only_is_allowed(
        self, monkeypatch: pytest.MonkeyPatch, saved_teams: list[dict[str, Any]],
    ) -> None:
        """只把历史成员移除、不新加任何人：放行。"""
        people = People(老人=OTHER, 本组=QC)
        use_people(monkeypatch, people)
        existing_team(monkeypatch, people, "老人", "本组")

        await update(*people.id_of("本组"))

        assert saved_teams[0]["member_ids"] == [str(people.ids["本组"])]

    async def test_adding_another_outsider_names_only_the_new_one(
        self, monkeypatch: pytest.MonkeyPatch, saved_teams: list[dict[str, Any]],
    ) -> None:
        """已有历史成员的班组里再新加一个别的部门的人：拦下，报错只点名新加的那个，不冤枉历史成员。"""
        people = People(老人=OTHER, 新人=OTHER, 本组=QC)
        use_people(monkeypatch, people)
        existing_team(monkeypatch, people, "老人", "本组")

        with pytest.raises(HTTPException) as caught:
            await update(*people.id_of("老人", "本组", "新人"))

        assert "新人（设备工程部）" in str(caught.value.detail)
        assert "老人" not in str(caught.value.detail)
        assert saved_teams == []

    async def test_legacy_member_cannot_be_readded_once_removed(
        self, monkeypatch: pytest.MonkeyPatch, saved_teams: list[dict[str, Any]],
    ) -> None:
        """历史成员不在这次提交里就算「新加」：别的部门的人移除后加不回来，只进不出。"""
        people = People(老人=OTHER, 本组=QC)
        use_people(monkeypatch, people)
        existing_team(monkeypatch, people, "本组")

        with pytest.raises(HTTPException) as caught:
            await update(*people.id_of("老人", "本组"))

        assert caught.value.status_code == 400
        assert saved_teams == []

    async def test_missing_team_is_404(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """更新不存在的班组：返回 404，不再往保存里走。"""
        monkeypatch.setattr(quality_repository, "get_shift_team", lambda db, tid: _async(None))

        with pytest.raises(HTTPException) as caught:
            await update()

        assert caught.value.status_code == 404
