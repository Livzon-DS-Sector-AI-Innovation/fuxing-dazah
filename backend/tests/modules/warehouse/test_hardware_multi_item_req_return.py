"""五金库多物资领料审批摄取、多物资退料拆单与无实例号退料额度单测。

覆盖核心业务回归场景（全离线 mock，不触网、不依赖真实数据库）：
1. 飞书「五金库领料」人工明细表申报多行不同物料时，正常建单预扣并在
   APPROVED 终态自动发料实扣全部物料库存，不再按单物资拦截。
2. 无飞书 approval_instance_code 的领料单查询/校验退料额度时，UUID 不再
   触发 JSON 序列化异常，且正确统计行级 linked_code == str(req.id) 的已退量。
3. 同一退料请求含重复物料行且存在历史已退量时，不重复叠加历史已退量。
4. 多物资领料单在平台一次退多种物资时：飞书通道自动按物料拆单提交，
   中途失败尽力撤回已发出实例；manual 通道保留单张多行退料单。
5. 退料发起人 open_id 统一先经 identity.users.feishu_user_id 换取仓储应用
   作用域 open_id，避免跨应用 open_id 导致审批创建失败。
6. 飞书自建退料单通过校验后置为 pending，实例 APPROVED 时自动完成审批与
   验收回加。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import pytest

from app.modules.warehouse.hardware import approval_channel as ac
from app.modules.warehouse.hardware import approval_ingest as ai
from app.modules.warehouse.hardware import return_flow as rf
from app.modules.warehouse.hardware import service as hw_service


@dataclass
class _FakeMaterial:
    id: UUID
    name: str
    spec: str | None = None
    unit: str = "个"
    code: str | None = None
    category: str = "ABS管件"
    location_no: str | None = "G-4"


@dataclass
class _FakeReqItem:
    material_id: UUID
    need_qty: Decimal
    issued_qty: Decimal | None = None
    is_deleted: bool = False


@dataclass
class _FakeRequisition:
    id: UUID
    req_no: str
    status: str = "draft"
    dept_name: str = "AI创新部"
    applicant: str = "叶海斌"
    applicant_user_id: UUID | None = None
    applicant_open_id: str | None = None
    req_type: str = "normal"
    approval_channel: str | None = None
    approval_instance_code: str | None = None
    approval_status: str | None = None
    remark: str | None = None
    is_deleted: bool = False


@dataclass
class _FakeReturn:
    id: UUID
    return_no: str
    requisition_id: UUID | None = None
    requisition_instance_code: str | None = None
    returned_by_open_id: str | None = None
    approver_user_id: str | None = None
    approver_name: str | None = None
    approval_channel: str | None = None
    approval_instance_code: str | None = None
    approval_status: str | None = None
    status: str = "draft"
    leader_signed: bool = False
    leader_signed_by: str | None = None
    leader_signed_at: Any = None
    items: list[dict[str, Any]] = field(default_factory=list)
    remark: str | None = None
    created_by: UUID | None = None
    is_deleted: bool = False


class _ScalarListResult:
    def __init__(self, rows: list[Any]) -> None:
        self._rows = rows

    def scalars(self) -> _ScalarListResult:
        return self

    def all(self) -> list[Any]:
        return list(self._rows)

    def first(self) -> Any:
        return self._rows[0] if self._rows else None


class _FakeDB:
    """轻量假会话，按测试需要返回预设查询结果并记录 flush。"""

    def __init__(
        self,
        *,
        execute_results: list[Any] | None = None,
        objects: dict[UUID, Any] | None = None,
    ) -> None:
        self._results = list(execute_results or [])
        self._objects = dict(objects or {})
        self.executed: list[tuple[Any, Any]] = []
        self.flushed = 0

    async def execute(self, stmt: Any, params: Any = None) -> Any:
        self.executed.append((stmt, params))
        if self._results:
            return self._results.pop(0)
        return _ScalarListResult([])

    async def get(self, _model: Any, obj_id: UUID) -> Any:
        return self._objects.get(obj_id)

    async def flush(self) -> None:
        self.flushed += 1


class TestMultiItemFeishuRequisitionIngest:
    """飞书人工领料单多物资摄取：建单、预扣与 APPROVED 自动发料全链路。"""

    @pytest.mark.asyncio
    async def test_ingests_two_materials_and_auto_issues_on_approved(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """验证飞书人工领料单填报两种规格物料且已通过时，建单包含两项并完成预扣和自动发料。"""
        m1 = _FakeMaterial(id=uuid4(), name="ABS三通", spec="dn63*5.8mm", unit="个")
        m2 = _FakeMaterial(id=uuid4(), name="ABS三通", spec="dn110*10.0mm", unit="个")
        starter_uid = uuid4()
        created_payload: dict[str, Any] = {}
        call_order: list[str] = []
        req_holder: list[_FakeRequisition] = []

        async def _no_existing(_db: Any, _code: str) -> None:
            return None

        async def _fake_starter(_db: Any, _inst: dict[str, Any]) -> dict[str, str]:
            return {
                "name": "叶海斌",
                "dept": "AI创新部",
                "open_id": "ou_warehouse_1",
                "identity_id": str(starter_uid),
                "user_id": "yehaibin",
            }

        async def _fake_match(_db: Any, rows: list[dict[str, Any]]) -> list[tuple[Any, float]]:
            assert len(rows) == 2
            return [(m1, rows[0]["quantity"]), (m2, rows[1]["quantity"])]

        async def _fake_create_req(_db: Any, payload: Any) -> _FakeRequisition:
            created_payload["items"] = [
                (str(i.material_id), Decimal(str(i.need_qty))) for i in payload.items
            ]
            req = _FakeRequisition(id=uuid4(), req_no="WJK-LY-261203-002", status="draft")
            req_holder.append(req)
            call_order.append("create")
            return req

        async def _fake_submit_req(_db: Any, req_id: UUID) -> _FakeRequisition:
            req = req_holder[0]
            assert req.id == req_id
            req.status = "pending"
            call_order.append("submit")
            return req

        async def _fake_approve_req(
            _db: Any, req_id: UUID, *, approver: str, note: str
        ) -> _FakeRequisition:
            req = req_holder[0]
            assert req.id == req_id
            req.status = "approved"
            call_order.append(f"approve:{approver}")
            return req

        async def _fake_issue_req(
            _db: Any, req_id: UUID, *, issued_by: str, received_by: str
        ) -> _FakeRequisition:
            req = req_holder[0]
            assert req.id == req_id
            req.status = "issued"
            call_order.append(f"issue:{issued_by}:{received_by}")
            return req

        async def _fake_approver_name(_db: Any, _inst: dict[str, Any]) -> str:
            return "陈娇"

        monkeypatch.setattr(ai, "_find_requisition", _no_existing)
        monkeypatch.setattr(ai, "_find_return", _no_existing)
        monkeypatch.setattr(ai, "_find_scrap", _no_existing)
        monkeypatch.setattr(ai, "get_approval_code", lambda: "DEF-CODE")
        monkeypatch.setattr(ai, "_starter", _fake_starter)
        monkeypatch.setattr(ai, "_match_materials", _fake_match)
        monkeypatch.setattr(ai, "_approver_name", _fake_approver_name)
        monkeypatch.setattr(hw_service, "create_requisition", _fake_create_req)
        monkeypatch.setattr(hw_service, "submit_requisition", _fake_submit_req)
        monkeypatch.setattr(hw_service, "approve_requisition", _fake_approve_req)
        monkeypatch.setattr(hw_service, "issue_requisition", _fake_issue_req)

        instance = {
            "approval_code": "DEF-CODE",
            "status": "APPROVED",
            "form": [
                {
                    "id": ai.KIND_WIDGET_ID,
                    "name": "领/退料",
                    "type": "radioV2",
                    "value": "五金库领料",
                    "option": {"key": ai.KIND_VALUE_REQUISITION, "text": "五金库领料"},
                },
                {
                    "id": ai.URGENT_WIDGET_ID,
                    "name": "是否紧急",
                    "type": "radioV2",
                    "value": "否",
                },
                {
                    "id": ai.DETAIL_WIDGET_ID,
                    "name": "五金库领料明细",
                    "type": "fieldList",
                    "value": [
                        [
                            {"name": "物资名称", "value": "ABS三通"},
                            {"name": "规格型号", "value": "dn63*5.8mm"},
                            {"name": "计量单位", "value": "个"},
                            {"name": "领料量", "value": 6},
                        ],
                        [
                            {"name": "物资名称", "value": "ABS三通"},
                            {"name": "规格型号", "value": "dn110*10.0mm"},
                            {"name": "计量单位", "value": "个"},
                            {"name": "领料量", "value": 350},
                        ],
                    ],
                },
            ],
        }

        db = _FakeDB()
        result = await ai.ingest_instance(db, "INST-MULTI-001", instance=instance)  # type: ignore[arg-type]

        assert result == {
            "action": "ingested",
            "kind": "领料",
            "doc_no": "WJK-LY-261203-002",
            "status": "issued",
        }
        assert created_payload["items"] == [
            (str(m1.id), Decimal("6.0")),
            (str(m2.id), Decimal("350.0")),
        ]
        assert req_holder[0].applicant_user_id == starter_uid
        assert req_holder[0].approval_instance_code == "INST-MULTI-001"
        assert call_order == [
            "create",
            "submit",
            "approve:陈娇",
            "issue:陈娇·仓管办理:叶海斌",
        ]


class TestReturnQuotaAndManualRequisition:
    """退料可退额度计算：无实例号手工单 UUID 序列化与多行重复物料不重复扣减。"""

    @pytest.mark.asyncio
    async def test_manual_requisition_without_instance_code_collects_quota(self) -> None:
        """验证无 approval_instance_code 的手工领料单可正常查询可退额度，且正确归集行级 linked_code 已退量。"""
        req_id = uuid4()
        m1 = uuid4()
        req = _FakeRequisition(
            id=req_id,
            req_no="WJK-LY-261203-001",
            status="issued",
            approval_channel="manual",
            approval_instance_code=None,
        )
        prior_return = _FakeReturn(
            id=uuid4(),
            return_no="WJK-TK-261203-001",
            requisition_id=req_id,
            requisition_instance_code=None,
            status="pending",
            items=[{"material_id": str(m1), "quantity": 2.0, "linked_code": str(req_id)}],
        )
        db = _FakeDB(
            execute_results=[
                _ScalarListResult([_FakeReqItem(material_id=m1, need_qty=Decimal("5"), issued_qty=Decimal("5"))]),
                _ScalarListResult([prior_return]),
            ]
        )

        quota = await rf.collect_requisition_quota(db, req)  # type: ignore[arg-type]

        assert quota == {str(m1): {"issued": 5.0, "returned": 2.0}}
        # 确认传给 JSONB @> 的参数已将 UUID 转为字符串，不会抛 TypeError
        assert db.executed[1][1] == {"jq": f'[{{"linked_code": "{req_id}"}}]'}

    @pytest.mark.asyncio
    async def test_validate_return_quota_does_not_double_count_prior_returned(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """验证同一退料单含同物料多行且存在历史已退量时，不会将历史已退量重复计入第二行校验。"""
        m1 = uuid4()
        req = _FakeRequisition(id=uuid4(), req_no="WJK-LY-261203-009", status="issued")

        async def _fake_quota(_db: Any, _req: Any) -> dict[str, dict[str, float]]:
            # 实发 10，历史已退 4，剩余可退 6
            return {str(m1): {"issued": 10.0, "returned": 4.0}}

        monkeypatch.setattr(rf, "collect_requisition_quota", _fake_quota)
        db = _FakeDB()

        # 两行共退 3 + 3 = 6，恰好等于可退量 6，应当通过校验
        problem_ok = await rf.validate_return_quota(
            db,  # type: ignore[arg-type]
            req,  # type: ignore[arg-type]
            [
                {"material_id": str(m1), "name": "ABS三通", "quantity": 3},
                {"material_id": str(m1), "name": "ABS三通", "quantity": 3},
            ],
        )
        assert problem_ok == ""

        # 两行共退 3 + 4 = 7，超过可退量 6，应当报错
        problem_over = await rf.validate_return_quota(
            db,  # type: ignore[arg-type]
            req,  # type: ignore[arg-type]
            [
                {"material_id": str(m1), "name": "ABS三通", "quantity": 3},
                {"material_id": str(m1), "name": "ABS三通", "quantity": 4},
            ],
        )
        assert "超可退" in problem_over


class TestMultiItemPlatformReturnSplit:
    """平台从多物资领料单发起退料：飞书通道自动按物料拆单，失败回滚撤回。"""

    @pytest.mark.asyncio
    async def test_splits_into_per_material_returns_when_feishu_enabled(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """验证飞书退料通道启用且一次退两种物资时，自动合并同物料并拆成两张独立退料单提交。"""
        req_id = uuid4()
        m1, m2 = uuid4(), uuid4()
        req = _FakeRequisition(id=req_id, req_no="WJK-LY-261203-002", status="issued")
        created_batches: list[list[dict[str, Any]]] = []
        submitted_ids: list[UUID] = []

        async def _ok_quota(_db: Any, _req: Any, _rows: list[dict[str, Any]]) -> str:
            return ""

        async def _fake_create(
            _db: Any,
            _req_id: UUID,
            *,
            items: list[dict[str, Any]],
            **_kw: Any,
        ) -> _FakeReturn:
            created_batches.append(items)
            return _FakeReturn(
                id=uuid4(),
                return_no=f"WJK-TK-261203-00{len(created_batches)}",
                requisition_id=_req_id,
                items=items,
            )

        async def _fake_submit(_db: Any, ret_id: UUID, **_kw: Any) -> _FakeReturn:
            submitted_ids.append(ret_id)
            return _FakeReturn(
                id=ret_id,
                return_no=f"WJK-TK-261203-00{len(submitted_ids)}",
                approval_channel="feishu",
                status="pending",
            )

        monkeypatch.setattr(rf, "validate_return_quota", _ok_quota)
        monkeypatch.setattr(rf, "create_return_from_requisition", _fake_create)
        monkeypatch.setattr(rf, "submit_return", _fake_submit)
        monkeypatch.setattr(ac, "get_return_approval_channel", lambda: object())

        db = _FakeDB(objects={req_id: req})
        # 故意把 m1 传两行（2 + 4 = 6），验证同物料先合并再拆单
        res = await rf.create_and_submit_returns_from_requisition(
            db,  # type: ignore[arg-type]
            req_id,
            returned_by="叶海斌",
            approver_user_id="chenjiao",
            approver_name="陈娇",
            items=[
                {"material_id": str(m1), "quantity": 2},
                {"material_id": str(m1), "quantity": 4},
                {"material_id": str(m2), "quantity": 10},
            ],
        )

        assert len(res) == 2
        assert len(created_batches) == 2
        assert created_batches[0] == [{"material_id": str(m1), "quantity": "6"}]
        assert created_batches[1] == [{"material_id": str(m2), "quantity": "10"}]

    @pytest.mark.asyncio
    async def test_cancels_prior_feishu_return_if_second_split_fails(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """验证多物资拆单第二张提交飞书失败时，会尽力撤回第一张已建飞书审批实例并抛出错误。"""
        req_id = uuid4()
        m1, m2 = uuid4(), uuid4()
        req = _FakeRequisition(id=req_id, req_no="WJK-LY-261203-002", status="issued")
        cancelled: list[str] = []
        created: list[_FakeReturn] = []

        async def _ok_quota(_db: Any, _req: Any, _rows: list[dict[str, Any]]) -> str:
            return ""

        async def _fake_create(_db: Any, _req_id: UUID, *, items: list[dict[str, Any]], **_kw: Any) -> _FakeReturn:
            ret = _FakeReturn(id=uuid4(), return_no=f"WJK-TK-{len(created) + 1}", items=items)
            created.append(ret)
            return ret

        async def _fake_submit(_db: Any, ret_id: UUID, **_kw: Any) -> _FakeReturn:
            if ret_id == created[0].id:
                created[0].status = "pending"
                created[0].approval_channel = "feishu"
                created[0].approval_instance_code = "INST-1"
                return created[0]
            raise hw_service.HardwareError("飞书审批发起失败", status_code=502)

        async def _fake_cancel(_db: Any, ret: Any) -> bool:
            cancelled.append(ret.return_no)
            return True

        monkeypatch.setattr(rf, "validate_return_quota", _ok_quota)
        monkeypatch.setattr(rf, "create_return_from_requisition", _fake_create)
        monkeypatch.setattr(rf, "submit_return", _fake_submit)
        monkeypatch.setattr(ac, "get_return_approval_channel", lambda: object())
        monkeypatch.setattr(ac, "cancel_return_approval", _fake_cancel)

        db = _FakeDB(objects={req_id: req})
        with pytest.raises(hw_service.HardwareError, match="飞书审批发起失败"):
            await rf.create_and_submit_returns_from_requisition(
                db,  # type: ignore[arg-type]
                req_id,
                returned_by="叶海斌",
                approver_user_id="chenjiao",
                items=[
                    {"material_id": str(m1), "quantity": 1},
                    {"material_id": str(m2), "quantity": 2},
                ],
            )
        assert cancelled == ["WJK-TK-1"]

    @pytest.mark.asyncio
    async def test_keeps_single_return_when_manual_channel(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """验证未启用飞书退料通道（manual 模式）时，多物资退料仍合并保留为单张多行退料单。"""
        req_id = uuid4()
        m1, m2 = uuid4(), uuid4()
        req = _FakeRequisition(id=req_id, req_no="WJK-LY-261203-002", status="issued")
        created_batches: list[list[dict[str, Any]]] = []

        async def _ok_quota(_db: Any, _req: Any, _rows: list[dict[str, Any]]) -> str:
            return ""

        async def _fake_create(_db: Any, _req_id: UUID, *, items: list[dict[str, Any]], **_kw: Any) -> _FakeReturn:
            created_batches.append(items)
            return _FakeReturn(id=uuid4(), return_no="WJK-TK-MANUAL-1", items=items)

        async def _fake_submit(_db: Any, ret_id: UUID, **_kw: Any) -> _FakeReturn:
            return _FakeReturn(id=ret_id, return_no="WJK-TK-MANUAL-1", approval_channel="manual", status="pending")

        monkeypatch.setattr(rf, "validate_return_quota", _ok_quota)
        monkeypatch.setattr(rf, "create_return_from_requisition", _fake_create)
        monkeypatch.setattr(rf, "submit_return", _fake_submit)
        monkeypatch.setattr(ac, "get_return_approval_channel", lambda: None)

        db = _FakeDB(objects={req_id: req})
        res = await rf.create_and_submit_returns_from_requisition(
            db,  # type: ignore[arg-type]
            req_id,
            returned_by="叶海斌",
            items=[
                {"material_id": str(m1), "quantity": 1},
                {"material_id": str(m2), "quantity": 2},
            ],
        )

        assert len(res) == 1
        assert len(created_batches) == 1
        assert len(created_batches[0]) == 2


class TestReturnStarterOpenIdAndFeishuReturnIngest:
    """退料发起人跨应用 open_id 转换与飞书自建退料单状态流转。"""

    @pytest.mark.asyncio
    async def test_resolves_warehouse_scope_open_id_via_feishu_user_id(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """验证退料单持有平台作用域 ou_ 时，先反查 feishu_user_id 再换出仓储作用域 open_id。"""
        ret = _FakeReturn(
            id=uuid4(),
            return_no="WJK-TK-001",
            returned_by_open_id="ou_other_app_scope",
        )
        db = _FakeDB(execute_results=[_ScalarListResult([("yehaibin",)])])
        resolved_calls: list[str] = []

        async def _fake_resolve(uid: str) -> str:
            resolved_calls.append(uid)
            return "ou_warehouse_scope_123"

        monkeypatch.setattr(ac, "_resolve_warehouse_scope_open_id", _fake_resolve)

        oid = await ac._resolve_return_starter_open_id(db, ret)  # type: ignore[arg-type]
        assert oid == "ou_warehouse_scope_123"
        assert resolved_calls == ["yehaibin"]

    @pytest.mark.asyncio
    async def test_feishu_self_initiated_return_sets_pending_and_applies_approved(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """验证飞书自建退料单摄取后状态置为 pending，实例为 APPROVED 时自动触发 approve + accept 回加库存。"""
        m1 = _FakeMaterial(id=uuid4(), name="ABS三通", spec="dn63*5.8mm")
        linked_req = _FakeRequisition(
            id=uuid4(),
            req_no="WJK-LY-261203-002",
            status="issued",
            approval_instance_code="INST-REQ-1",
        )
        ret_obj = _FakeReturn(
            id=uuid4(),
            return_no="WJK-TK-261203-009",
            status="draft",
            items=[{"material_id": str(m1.id), "quantity": 2.0}],
        )
        applied_calls: list[tuple[str, str]] = []

        async def _find_req(_db: Any, code: str) -> Any:
            return linked_req if code == "INST-REQ-1" else None

        async def _no_existing(_db: Any, _code: str) -> None:
            return None

        async def _fake_starter(_db: Any, _inst: dict[str, Any]) -> dict[str, str]:
            return {
                "name": "叶海斌",
                "dept": "AI创新部",
                "open_id": "ou_warehouse_1",
                "identity_id": "",
                "user_id": "yehaibin",
            }

        async def _fake_match(_db: Any, rows: list[dict[str, Any]]) -> list[tuple[Any, float]]:
            return [(m1, rows[0]["quantity"])]

        async def _ok_validate(_db: Any, _rows: Any, _matched: Any) -> str:
            return ""

        async def _fake_create_return(_db: Any, **_kw: Any) -> _FakeReturn:
            return ret_obj

        async def _fake_default_lot(_db: Any, _req: Any, _mid: UUID) -> UUID:
            return uuid4()

        async def _fake_apply_return_status(
            _db: Any, ret: _FakeReturn, status: str, *, instance: Any = None
        ) -> None:
            applied_calls.append((ret.status, status))
            assert ret.status == "pending"
            assert ret.approval_channel == "feishu"
            ret.status = "accepted"

        from app.modules.warehouse.hardware import stocktake

        monkeypatch.setattr(ai, "_find_requisition", _find_req)
        monkeypatch.setattr(ai, "_find_return", _no_existing)
        monkeypatch.setattr(ai, "_find_scrap", _no_existing)
        monkeypatch.setattr(ai, "get_approval_code", lambda: "DEF-CODE")
        monkeypatch.setattr(ai, "_starter", _fake_starter)
        monkeypatch.setattr(ai, "_match_materials", _fake_match)
        monkeypatch.setattr(ai, "_validate_return_rows", _ok_validate)
        monkeypatch.setattr(ai, "_apply_return_status", _fake_apply_return_status)
        monkeypatch.setattr(stocktake, "create_return", _fake_create_return)
        monkeypatch.setattr(rf, "_default_return_lot_id", _fake_default_lot)

        instance = {
            "approval_code": "DEF-CODE",
            "status": "APPROVED",
            "form": [
                {
                    "id": ai.KIND_WIDGET_ID,
                    "name": "领/退料",
                    "type": "radioV2",
                    "value": "五金库退料",
                    "option": {"key": ai.KIND_VALUE_RETURN, "text": "五金库退料"},
                },
                {
                    "id": "widget17950492860480001",
                    "name": "五金库退料明细",
                    "type": "fieldList",
                    "value": [
                        [
                            {"name": "关联审批", "value": ["INST-REQ-1"]},
                            {"name": "物资名称", "value": "ABS三通"},
                            {"name": "规格型号", "value": "dn63*5.8mm"},
                            {"name": "计量单位", "value": "个"},
                            {"name": "退料量", "value": 2},
                        ]
                    ],
                },
            ],
        }

        db = _FakeDB()
        result = await ai.ingest_instance(db, "INST-RET-1", instance=instance)  # type: ignore[arg-type]

        assert result["action"] == "ingested"
        assert result["status"] == "accepted"
        assert ret_obj.requisition_id == linked_req.id
        assert ret_obj.items[0].get("preferred_lot_id") is not None
        assert applied_calls == [("pending", "APPROVED")]

    @pytest.mark.asyncio
    async def test_human_scrap_pending_marks_stock_dirty_for_mirror_sync(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """验证飞书「报废出库-填报」多物资进入 pending 预扣时，会登记镜像三值刷新以同步飞书多维表。"""
        from app.modules.warehouse.hardware import mirror_sync
        from app.modules.warehouse.hardware import scrap as scrap_service

        m1 = _FakeMaterial(id=uuid4(), name="ABS三通", spec="dn20*2.4mm")
        m2 = _FakeMaterial(id=uuid4(), name="ABS三通", spec="dn110*10.0mm")

        @dataclass
        class _FakeScrap:
            id: UUID
            scrap_no: str
            status: str = "draft"
            approval_channel: str | None = None
            approval_instance_code: str | None = None
            approval_status: str | None = None
            remark: str | None = None

        scrap_obj = _FakeScrap(id=uuid4(), scrap_no="WJK-BF-TEST-001")
        dirty_marked: list[UUID] = []

        async def _fake_starter(_db: Any, _inst: dict[str, Any]) -> dict[str, str]:
            return {
                "name": "叶海斌",
                "dept": "AI创新部",
                "open_id": "ou_warehouse_1",
                "identity_id": "",
                "user_id": "yehaibin",
            }

        async def _fake_match(_db: Any, rows: list[dict[str, Any]]) -> list[tuple[Any, float]]:
            return [(m1, rows[0]["quantity"]), (m2, rows[1]["quantity"])]

        async def _fake_create_scrap(_db: Any, **_kw: Any) -> _FakeScrap:
            return scrap_obj

        async def _fake_available(_db: Any, _mid: UUID) -> Decimal:
            return Decimal("50")

        async def _noop_apply_scrap(_db: Any, _scrap: Any, _status: str, *, instance: Any = None) -> None:
            return None

        monkeypatch.setattr(ai, "_starter", _fake_starter)
        monkeypatch.setattr(ai, "_match_materials", _fake_match)
        monkeypatch.setattr(ai, "_apply_scrap_status", _noop_apply_scrap)
        monkeypatch.setattr(scrap_service, "create_scrap", _fake_create_scrap)
        monkeypatch.setattr(hw_service, "available_of_material", _fake_available)
        monkeypatch.setattr(mirror_sync, "mark_stock_dirty", lambda *ids: dirty_marked.extend(ids))

        parsed = ai.ParsedForm(
            kind=ai.KIND_SCRAP,
            rows=[
                {"name": "ABS三通", "spec": "dn20*2.4mm", "quantity": 1.0, "unit": "个"},
                {"name": "ABS三通", "spec": "dn110*10.0mm", "quantity": 2.0, "unit": "个"},
            ],
            platform=True,
            scrap_reason_note="测试破损",
        )
        db = _FakeDB(execute_results=[_ScalarListResult([("chenjiao", "陈娇")])])
        res = await ai._ingest_human_scrap(
            db,  # type: ignore[arg-type]
            "INST-SCRAP-FILL-1",
            parsed,
            {"status": "PENDING"},
        )

        assert res["action"] == "ingested"
        assert scrap_obj.status == "pending"
        assert dirty_marked == [m1.id, m2.id]
