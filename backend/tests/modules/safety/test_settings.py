"""模块设置（service/config.py）：缺省兜底、保存回读、坏值回退。

设置存 safety.module_settings 键值表；库里没有的键用代码默认值兜底。
"""

from __future__ import annotations

from datetime import date
from datetime import time as dtime

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.safety.models import ArchiveChangeLog, ModuleSetting
from app.modules.safety.repository import upsert_raw_settings
from app.modules.safety.service.config import load_settings


async def _clear_settings(db_session: AsyncSession) -> None:
    await db_session.execute(delete(ModuleSetting))


class _OtherSessionFactory:
    """真·另一个会话（同一条连接、同一个事务）：身份映射独立——读得到已 flush 的
    数据，读不到只挂在别的会话内存里、没提交的数据。整改 #4 的跨会话断言靠它：
    写入路径必须自己在传入的工厂会话里落库并提交。commit 与测试会话一样替换为
    flush（不会把测试事务提交掉），但**计数**——写入路径没自己提交的话计数不动，
    这正是整改前「写了却不提交」测不出来的那个口子。
    """

    def __init__(self, session: AsyncSession) -> None:
        self._session = session
        self._own: AsyncSession | None = None
        self.commits = 0

    def __call__(self) -> _OtherSessionFactory:
        return self

    async def __aenter__(self) -> AsyncSession:
        connection = await self._session.connection()
        own = AsyncSession(bind=connection)
        factory = self

        async def _commit() -> None:
            factory.commits += 1
            await own.flush()

        own.commit = _commit  # type: ignore[method-assign]
        self._own = own
        return own

    async def __aexit__(self, *exc_info: object) -> None:
        assert self._own is not None
        await self._own.close()
        return None


async def _warning_logs(db_session: AsyncSession) -> list[ArchiveChangeLog]:
    """收件人提示键的逐键留痕（换一个会话读，避免撞调用方的身份映射缓存）。"""
    factory = _OtherSessionFactory(db_session)
    async with factory() as own:
        rows = (
            (
                await own.execute(
                    select(ArchiveChangeLog).where(
                        ArchiveChangeLog.entity_id == "correction.recipient_warning"
                    )
                )
            )
            .scalars()
            .all()
        )
    return list(rows)


async def test_settings_fall_back_to_defaults_when_never_saved(
    db_session: AsyncSession,
) -> None:
    await _clear_settings(db_session)

    settings = await load_settings(db_session)

    assert settings.enabled_date is None
    assert settings.gray_departments == ()
    assert settings.pass_score == 80
    assert settings.pass_score_version == "2026-12-03"
    assert settings.remind_days == {"company": 3, "department": 5, "team": 10}
    assert settings.push_enabled is False
    # 欢迎卡默认 21:00–次日 09:00 不发
    assert (settings.quiet_start, settings.quiet_end) == (dtime(21, 0), dtime(9, 0))
    assert settings.company_trainer_name == ""
    assert settings.bitable_app_token == ""
    # 三张表的键始终齐全（值待 bootstrap 回写），调用方不必自己记表名
    assert settings.bitable_table_ids == {"progress": "", "level": "", "sign": ""}
    assert settings.bitable_field_ids == {"progress": {}, "level": {}, "sign": {}}
    assert settings.not_ready_reason == "未配置启用日期"
    assert settings.transit_ready is False
    # 跟进（M5）默认值：阈值表见 M5 任务书第四节第 5 项
    assert settings.followup_daily_time == dtime(9, 0)
    assert settings.followup_repeat_days == 7
    assert settings.followup_unreached_days == 1
    assert settings.followup_team_confirm_days == 2
    assert settings.followup_task_days == 2
    assert settings.followup_complete_days == 5
    assert settings.followup_exam_hours == 48
    assert settings.followup_no_exam_days == 3
    assert settings.followup_score_error_hours == 1
    assert settings.followup_sign_hours == 48
    assert settings.followup_work_cert_hours == 48
    assert settings.followup_last_run_date == ""
    assert settings.score_fetch_error_at == ""


async def test_auto_archive_reports_missing_gray_departments(
    db_session: AsyncSession,
) -> None:
    await upsert_raw_settings(
        db_session, {"archive.enabled_date": "2026-12-01"}
    )

    settings = await load_settings(db_session)

    assert settings.enabled_date == date(2026, 12, 1)
    assert settings.not_ready_reason == "未配置灰度部门名单"


async def test_saved_settings_round_trip(db_session: AsyncSession) -> None:
    await upsert_raw_settings(
        db_session,
        {
            "archive.enabled_date": "2026-12-01",
            "archive.gray_departments": '[" 一车间 ", "二车间", "一车间"]',
            "exam.pass_score": "90",
            "exam.pass_score_version": "v2",
            "followup.remind_days": '{"company": 2, "department": 4, "team": 8}',
            "push.enabled": "true",
            "push.quiet_start": "20:30",
            "push.quiet_end": "08:15",
            "trainer.company_name": "许垚鹏",
            "dept_officer.default_name": " 许垚鹏 ",
            "correction.recipient_name": "许康福",
            "bitable.app_token": "bascan",
            "bitable.progress_table_id": "tblp",
            "bitable.level_table_id": "tbll",
            "bitable.sign_table_id": "tbls",
            "bitable.progress_field_ids": '{"档案编号": "fld1"}',
            "bitable.level_field_ids": "{}",
            "bitable.sign_field_ids": '{"签字": "flds"}',
        },
    )

    settings = await load_settings(db_session)

    assert settings.enabled_date == date(2026, 12, 1)
    assert settings.gray_departments == ("一车间", "二车间")
    assert settings.pass_score == 90
    assert settings.pass_score_version == "v2"
    assert settings.remind_days == {"company": 2, "department": 4, "team": 8}
    assert settings.push_enabled is True
    assert (settings.quiet_start, settings.quiet_end) == (dtime(20, 30), dtime(8, 15))
    assert settings.company_trainer_name == "许垚鹏"
    assert settings.default_dept_officer_name == "许垚鹏"
    assert settings.correction_recipient_name == "许康福"
    assert settings.bitable_app_token == "bascan"
    assert settings.bitable_table_ids == {
        "progress": "tblp",
        "level": "tbll",
        "sign": "tbls",
    }
    assert settings.bitable_field_ids == {
        "progress": {"档案编号": "fld1"},
        "level": {},
        "sign": {"签字": "flds"},
    }
    assert settings.not_ready_reason is None
    assert settings.transit_ready is True


async def test_corrupt_stored_values_fall_back_to_defaults(
    db_session: AsyncSession,
) -> None:
    await upsert_raw_settings(
        db_session,
        {
            "archive.enabled_date": "不是日期",
            "archive.gray_departments": "不是JSON",
            "exam.pass_score": "abc",
            "followup.remind_days": "[1, 2]",
            "push.quiet_start": "晚上九点",
        },
    )

    settings = await load_settings(db_session)

    assert settings.enabled_date is None
    assert settings.gray_departments == ()
    assert settings.pass_score == 80
    assert settings.remind_days == {"company": 3, "department": 5, "team": 10}
    assert settings.quiet_start == dtime(21, 0)


async def test_recipient_resolves_by_employee_number_past_namesakes(
    db_session: AsyncSession,
) -> None:
    """收件人按工号解析：有同名干扰也命中配的那个人（第 8 项拍板）。"""
    from app.modules.safety.service.correction_cards import office_recipient
    from tests.modules.safety.test_repair_and_corrections import person

    await _clear_settings(db_session)
    await person(db_session, "M5TEST-张三", "u_first", number="M5NO-1")
    await person(db_session, "M5TEST-张三", "u_second", number="M5NO-2")
    await upsert_raw_settings(
        db_session, {"correction.recipient_employee_no": "M5NO-2"}
    )

    settings = await load_settings(db_session)
    factory = _OtherSessionFactory(db_session)

    assert (
        await office_recipient(db_session, settings, session_factory=factory)
        == "u_second"
    )


async def test_ambiguous_recipient_name_gives_up_and_warns(
    db_session: AsyncSession,
) -> None:
    """只配姓名且 HR 有同名在职：不再猜——返回 None 并在设置里留只读提示；配了工号即恢复。

    提示的读写都走另一个会话（整改 #4）：写在调用方会话里没提交时，这里读不到。
    """
    from app.modules.safety.service.correction_cards import office_recipient
    from tests.modules.safety.test_repair_and_corrections import person

    await _clear_settings(db_session)
    await person(db_session, "M5TEST-李四", "u_a", number="M5NO-3")
    await person(db_session, "M5TEST-李四", "u_b", number="M5NO-4")
    await upsert_raw_settings(
        db_session,
        {"correction.recipient_name": "M5TEST-李四"},
    )

    settings = await load_settings(db_session)
    factory = _OtherSessionFactory(db_session)
    assert (
        await office_recipient(db_session, settings, session_factory=factory) is None
    )  # 不猜
    async with factory() as own:
        assert "同名" in (await load_settings(own)).correction_recipient_warning
    assert factory.commits == 1  # 提示由写入路径自己提交（整改 #4）
    assert len(await _warning_logs(db_session)) == 1  # 每次变化一条逐键留痕

    # 配上工号：命中本人，提示清掉（同样提交、跨会话读得到）
    await upsert_raw_settings(
        db_session, {"correction.recipient_employee_no": "M5NO-4"}
    )
    settings = await load_settings(db_session)
    assert (
        await office_recipient(db_session, settings, session_factory=factory) == "u_b"
    )
    async with factory() as own:
        assert (await load_settings(own)).correction_recipient_warning == ""
    assert factory.commits == 2  # 清除也提交
    assert len(await _warning_logs(db_session)) == 2  # 清除也是一条变化

    # 再跑一轮（配置没变）：不写、不留痕
    settings = await load_settings(db_session)
    assert (
        await office_recipient(db_session, settings, session_factory=factory) == "u_b"
    )
    assert factory.commits == 2
    assert len(await _warning_logs(db_session)) == 2


async def test_unique_recipient_name_still_resolves_without_warning(
    db_session: AsyncSession,
) -> None:
    """只配姓名且唯一：行为不变，也不写提示。"""
    from app.modules.safety.service.correction_cards import office_recipient
    from tests.modules.safety.test_repair_and_corrections import person

    await _clear_settings(db_session)
    await person(db_session, "M5TEST-王五", "u_only", number="M5NO-5")
    await upsert_raw_settings(
        db_session, {"correction.recipient_name": "M5TEST-王五"}
    )

    settings = await load_settings(db_session)
    factory = _OtherSessionFactory(db_session)
    assert (
        await office_recipient(db_session, settings, session_factory=factory)
        == "u_only"
    )
    async with factory() as own:
        assert (await load_settings(own)).correction_recipient_warning == ""
    assert await _warning_logs(db_session) == []
