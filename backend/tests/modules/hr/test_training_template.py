"""培训导出模板自维护：注册表一致性 / 上传校验 / 版本化加载 / 标记化生成器端到端。"""

from io import BytesIO

import pytest
from docx import Document
from sqlalchemy import delete, insert, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppException
from app.modules.hr.docx_markers import find_missing_markers
from app.modules.hr.models import training as _training_models
from app.modules.hr.service import training_template_store as store
from app.modules.hr.service.training_template_registry import TEMPLATES
from app.modules.hr.template_utils import find_hr_template_bytes

# ───────────────────────── 注册表 ↔ 默认模板一致性 ─────────────────────────


class TestRegistryConsistency:
    def test_default_files_exist_with_required_markers(self) -> None:
        """每个注册模板的默认文件存在，且包含全部必填标记（防标记漂移）。

        用与上传校验同一份 find_missing_markers（兼容日期过滤器写法）。
        """
        for tdef in TEMPLATES:
            data = find_hr_template_bytes(tdef.key)
            assert data.startswith(b"PK"), f"{tdef.key} 默认文件不是 docx"
            missing = find_missing_markers(tdef.required_markers, data)
            assert not missing, f"{tdef.key} 默认模板缺少必填标记: {missing}"

    def test_keys_unique(self) -> None:
        """模板 key 全局唯一，上传与加载都按 key 定位，重复会串模板。"""
        keys = [t.key for t in TEMPLATES]
        assert len(keys) == len(set(keys))

    def test_section_and_usages_filled(self) -> None:
        """板块/导出入口映射字段必填（上传向导分组与卡片映射展示依赖）。"""
        for tdef in TEMPLATES:
            assert tdef.section, f"{tdef.key} 缺 section"
            assert tdef.usages, f"{tdef.key} 缺 usages"


# ───────────────────────── 占位符自动识别 ─────────────────────────


class TestExtractMarkers:
    def test_extract_notification_markers(self) -> None:
        """通知模板：全部 10 个标记按出现顺序识别。"""
        from app.modules.hr.service.training_template_registry import TEMPLATES_BY_KEY

        markers = store.extract_docx_markers(_default_bytes("training_notification"))
        required = TEMPLATES_BY_KEY["training_notification"].required_markers
        assert all(m in markers for m in required)
        assert len(markers) == len(required)

    def test_extract_double_brace_and_filter_forms(self) -> None:
        """试卷模板的双花括号、登记表/花名册的过滤器写法都能识别。"""
        exam = store.extract_docx_markers(_default_bytes("exam_paper"))
        assert exam == ["{{培训内容}}"]

        roster = store.extract_docx_markers(_default_bytes("roster"))
        assert "{$index+1}" in roster and "{姓名}" in roster
        assert any(m.startswith("{入职日期|") for m in roster)

    def test_plain_document_has_no_markers(self) -> None:
        """没有 {标记} 的普通文档返回空表。"""
        from docx import Document as _Doc

        buf = BytesIO()
        doc = _Doc()
        doc.add_paragraph("这是一份普通文档，只有（圆括号）和 [方括号]，没有任何占位符。")
        doc.save(buf)
        assert store.extract_docx_markers(buf.getvalue()) == []


# ───────────────────────── 默认模板自带标记（上传向导对照基准） ─────────────────────────


class TestDefaultMarkers:
    def test_template_def_carries_full_default_markers(self) -> None:
        """HR 把官方默认模板原样传回来时，向导不该把它自带的标记报成「不被识别」。

        模板清单下发的 default_markers 必须是该导出默认模板的完整标记清单（每个导出逐个核对），
        前端据此把默认模板自带的标记排除在误报之外。
        """
        for tdef in TEMPLATES:
            def_dict = store.template_def_dict(tdef, None, 0)
            assert def_dict["default_markers"] == store.extract_docx_markers(_default_bytes(tdef.key)), tdef.key

    def test_unregistered_default_markers_are_covered(self) -> None:
        """签到表默认模板里的两个历史循环定界符注册表没登记，必须落在 default_markers 里。

        这对标记是误报的来源：用户下载默认模板改完传回，向导曾提示
        「有 2 个标记不被该导出识别」。
        """
        from app.modules.hr.service.training_template_registry import TEMPLATES_BY_KEY

        tdef = TEMPLATES_BY_KEY["training_signin_sheet"]
        legacy = {"{#记录_签到表}", "{/记录_签到表}"}
        assert not legacy & {m.name for m in tdef.markers}  # 前提：注册表确实没登记
        assert legacy <= set(store.template_def_dict(tdef, None, 0)["default_markers"])

    def test_scan_cache_follows_file_content(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """扫描结果按文件字节缓存：默认模板文件改了，default_markers 跟着变，不吐旧清单。"""
        def _doc_with(marker: str) -> bytes:
            doc = Document()
            doc.add_paragraph(marker)
            buf = BytesIO()
            doc.save(buf)
            return buf.getvalue()

        key = "training_notification"
        monkeypatch.setattr(store, "default_template_bytes", lambda _key: _doc_with("{第一版}"))
        assert store.default_template_markers(key) == ["{第一版}"]
        monkeypatch.setattr(store, "default_template_bytes", lambda _key: _doc_with("{第二版}"))
        assert store.default_template_markers(key) == ["{第二版}"]


# ───────────────────────── 自动生成占位符 ─────────────────────────


class TestAutofillMarkers:
    @staticmethod
    def _build_blank_form() -> bytes:
        """画一张没有 {标记} 的空白签到表：标签格 + 空白格 + 表头下空白行。

        没有「培训目的」行——2026-12-25 口径：签到表模板本身没有这个项目，
        注册表也不再要求 {培训目的} 标记。
        """
        from docx import Document as _Doc

        doc = _Doc()
        table = doc.add_table(rows=6, cols=4)
        table.rows[0].cells[0].text = "培训内容"
        table.rows[1].cells[0].text = "培训对象"
        table.rows[1].cells[2].text = "培训方式"
        table.rows[2].cells[0].text = "课时"
        table.rows[2].cells[2].text = "考核方式"
        table.rows[3].cells[0].text = "培训日期"
        table.rows[4].cells[0].text = "姓名"
        table.rows[4].cells[1].text = "部门"
        table.rows[4].cells[2].text = "签名"
        buf = BytesIO()
        doc.save(buf)
        return buf.getvalue()

    def test_autofill_places_all_required_markers(self) -> None:
        """空白签到表自动补齐全部 8 个必填标记：各标记落在对应标签右侧 / 姓名行下方，标签格不被写坏。"""
        new_bytes, placements, missing = store.autofill_markers(
            "training_signin_sheet", self._build_blank_form(),
        )
        placed_names = [p["marker"] for p in placements]
        # 8 个必填全部补上（autofill 按注册表标记顺序落位，{培训目的} 已不在清单）
        assert placed_names == [
            "{培训内容}", "{培训对象}", "{培训方式}", "{课时}", "{考核方式}",
            "{实施日期}", "{姓名}", "{体现部门}",
        ]
        assert missing == []
        # 内容落在正确位置：「培训内容」右侧 / 「姓名」表头下方
        from docx import Document as _Doc

        table = _Doc(BytesIO(new_bytes)).tables[0]
        assert table.rows[0].cells[1].text == "{培训内容}"
        assert table.rows[1].cells[1].text == "{培训对象}"
        assert table.rows[1].cells[3].text == "{培训方式}"
        assert table.rows[2].cells[1].text == "{课时}"
        assert table.rows[5].cells[0].text == "{姓名}"
        assert table.rows[5].cells[1].text == "{体现部门}"
        # 标签格本身不被写坏
        assert table.rows[0].cells[0].text == "培训内容"

    def test_autofill_skips_when_markers_already_present(self) -> None:
        """默认模板已含全部标记：不产生任何插入。"""
        new_bytes, placements, missing = store.autofill_markers(
            "training_signin_sheet", _default_bytes("training_signin_sheet"),
        )
        assert placements == []
        assert missing == []
        assert new_bytes == _default_bytes("training_signin_sheet")

    def test_unplaceable_markers_stay_missing(self) -> None:
        """无标签可对照的标记（培训地点这类表格外标记）保留在缺失清单里。"""
        doc_bytes = self._build_blank_form()
        _p, _placements, missing = store.autofill_markers("training_notification", doc_bytes)
        assert "{培训地点}" in missing


# ───────────────────────── 上传校验 ─────────────────────────


def _default_bytes(key: str) -> bytes:
    return find_hr_template_bytes(key)


class TestUploadValidation:
    async def test_non_docx_rejected(self, db_session: AsyncSession) -> None:
        """上传非 Word 文件被拒，提示仅支持 docx 模板。"""
        with pytest.raises(AppException, match="仅支持"):
            await store.upload_training_template(db_session, "training_notification", "x.txt", b"hello")

    async def test_corrupt_docx_rejected(self, db_session: AsyncSession) -> None:
        """伪造成 PK 头但解析不动的损坏文件上传被拒（魔数校验兜底）。"""
        # PK 头都凑不齐：魔数校验直接拒绝（能过魔数但解析失败的路径由 validate_upload 拦截）
        with pytest.raises(AppException, match="损坏|无法解析"):
            await store.upload_training_template(
                db_session, "training_notification", "x.docx", b"PK\x03\x04 not a zip",
            )

    async def test_missing_required_marker_rejected(self, db_session: AsyncSession) -> None:
        """删掉 {授课单位_培训师} 标记后上传必须被拒，且提示缺失标记名。"""
        from app.modules.hr.docx_markers import replace_markers

        doc = Document(BytesIO(_default_bytes("training_notification")))
        replace_markers(doc, {"{授课单位_培训师}": ""})
        buf = BytesIO()
        doc.save(buf)
        with pytest.raises(AppException, match="授课单位_培训师"):
            await store.upload_training_template(
                db_session, "training_notification", "坏模板.docx", buf.getvalue(),
            )

    async def test_unknown_key_404(self, db_session: AsyncSession) -> None:
        """上传用了注册表里不存在的模板 key 时抛 AppException（前端表现为 404）。"""
        data = _default_bytes("training_notification")
        with pytest.raises(AppException):
            await store.upload_training_template(db_session, "no_such_key", "x.docx", data)


# ───────────────────────── 版本行快照/恢复（共享开发库保护） ─────────────────────────


async def _snapshot_template_versions(
    db: AsyncSession, key: str,
) -> list[dict[str, object]]:
    """快照某模板 key 的全部版本行（含软删行），供测试后原样重建。"""
    rows = (await db.execute(
        select(_training_models.TrainingExportTemplateVersion).where(
            _training_models.TrainingExportTemplateVersion.template_key == key,
        )
    )).scalars().all()
    return [
        {
            "id": r.id, "template_key": r.template_key, "version_no": r.version_no,
            "is_current": r.is_current, "storage_key": r.storage_key,
            "file_name": r.file_name, "content_type": r.content_type, "size": r.size,
            "remark": r.remark, "created_by": r.created_by, "updated_by": r.updated_by,
            "created_at": r.created_at, "updated_at": r.updated_at, "is_deleted": r.is_deleted,
        }
        for r in rows
    ]


async def _restore_template_versions(
    db: AsyncSession, key: str, snapshot: list[dict[str, object]],
) -> None:
    """按快照原样重建版本行：硬删当前全部行，再按快照插回（含原 id 与时间戳）。"""
    await db.execute(delete(_training_models.TrainingExportTemplateVersion).where(
        _training_models.TrainingExportTemplateVersion.template_key == key,
    ))
    await db.flush()
    if snapshot:
        await db.execute(insert(_training_models.TrainingExportTemplateVersion).values(snapshot))
    await db.commit()


# ───────────────────────── 版本化加载 ─────────────────────────


class TestLoaderAndVersions:
    async def test_fallback_to_default_without_custom(self, db_session: AsyncSession) -> None:
        """没上传过自定义版本时，加载回退仓库默认模板（source=default）。

        共享开发库可能已有真实自定义模板（如「培训花名册-页眉修正」）：先把
        全部版本转历史再断言，结束后按快照恢复，不动真实数据。
        """
        snapshot = await _snapshot_template_versions(db_session, "roster")
        try:
            await db_session.execute(
                update(_training_models.TrainingExportTemplateVersion)
                .where(_training_models.TrainingExportTemplateVersion.template_key == "roster")
                .values(is_current=False)
            )
            await db_session.commit()
            data, source = await store.load_training_template_bytes(db_session, "roster")
            assert source == "default"
            assert data == _default_bytes("roster")
        finally:
            await _restore_template_versions(db_session, "roster", snapshot)

    async def test_upload_creates_version_and_loader_prefers_custom(self, db_session: AsyncSession) -> None:
        """上传自定义模板建版本 1 并优先于默认被加载：再传一版递增且旧版转历史，可回滚激活，恢复默认后加载回退仓库模板。

        共享开发库已有真实版本行时，先快照硬删（场景要求空状态），结束后按快照
        原样重建，不破坏真实数据。
        """
        from app.core.file_storage import delete_object

        snapshot = await _snapshot_template_versions(db_session, "roster")
        storage_keys: list[str] = []
        try:
            await db_session.execute(
                delete(_training_models.TrainingExportTemplateVersion).where(
                    _training_models.TrainingExportTemplateVersion.template_key == "roster",
                )
            )
            await db_session.commit()
            # 改造默认模板：插入自定义静态文案（保留全部标记）
            doc = Document(BytesIO(_default_bytes("roster")))
            first_para = doc.paragraphs[0] if doc.paragraphs else None
            if first_para is not None:
                first_para.add_run("自定义版本测试标记XYZ")
            buf = BytesIO()
            doc.save(buf)
            payload = buf.getvalue()

            row = await store.upload_training_template(
                db_session, "roster", "花名册自定义模板.docx", payload, remark="测试",
            )
            storage_keys.append(row.storage_key)
            assert row.version_no == 1 and row.is_current
            assert row.file_name == "花名册自定义模板.docx"

            data, source = await store.load_training_template_bytes(db_session, "roster")
            assert source == "custom" and data == payload

            # 再传一版：版本号递增、旧版转历史
            row2 = await store.upload_training_template(db_session, "roster", "v2.docx", payload)
            storage_keys.append(row2.storage_key)
            assert row2.version_no == 2 and row2.is_current
            await db_session.flush()
            versions = await store.list_versions(db_session, "roster")
            assert [v.version_no for v in versions] == [2, 1]
            assert versions[0].is_current and not versions[1].is_current

            # 回滚激活 v1
            await store.activate_version(db_session, "roster", row.id)
            current = await store.get_current_version(db_session, "roster")
            assert current is not None and current.version_no == 1

            # 恢复默认 → 无当前版，加载回退仓库模板
            await store.restore_default(db_session, "roster")
            assert await store.get_current_version(db_session, "roster") is None
            data, source = await store.load_training_template_bytes(db_session, "roster")
            assert source == "default" and data == _default_bytes("roster")
        finally:
            # 本地上传目录里的对象文件手动清理；DB 行按快照重建
            for key in storage_keys:
                delete_object(store.MODULE, key)
            await _restore_template_versions(db_session, "roster", snapshot)


# ───────────────────────── 标记化生成器端到端 ─────────────────────────


class TestMarkerGeneratorsWithCustomTemplate:
    def _modified_notification(self, extra_text: str) -> bytes:
        doc = Document(BytesIO(_default_bytes("training_notification")))
        doc.paragraphs[0].add_run(extra_text)
        buf = BytesIO()
        doc.save(buf)
        return buf.getvalue()

    def test_notification_uses_custom_static_text(self) -> None:
        """自定义模板的静态文案出现在导出里（证明字节真正被采用）。"""
        from datetime import date

        from app.modules.hr.service.notification_document_generator import (
            TrainingNotificationInput,
            generate_training_notification,
        )

        payload = TrainingNotificationInput(
            department="发酵车间", training_date=date(2026, 12, 15), subject="GMP 培训",
            time_slots=[{"date": "2026-12-15", "start": "08:00", "end": "12:00"}],
        )
        custom_bytes = self._modified_notification("自定义文案XYZ")
        doc = Document(BytesIO(generate_training_notification(payload, template_bytes=custom_bytes).getvalue()))
        assert "自定义文案XYZ" in doc.paragraphs[0].text
        assert "GMP 培训" in doc.tables[0].rows[0].cells[1].text

        # 默认模板不含该文案
        doc2 = Document(BytesIO(generate_training_notification(payload).getvalue()))
        assert "自定义文案XYZ" not in doc2.paragraphs[0].text

    def test_evaluation_rate_sentence_hidden_when_both_rates_missing(self) -> None:
        """评估表没填参与率/合格率时「参训人员参与率」整句隐藏，且单元格不残留标记。"""
        from datetime import date

        from app.modules.hr.service.evaluation_document_generator import (
            TrainingEvaluationInput,
            generate_training_evaluation,
        )

        doc = Document(BytesIO(generate_training_evaluation(TrainingEvaluationInput(
            subject="GMP", training_date=date(2026, 12, 15),
        )).getvalue()))
        cell_text = doc.tables[0].rows[15].cells[1].text
        assert "参训人员参与率" not in cell_text  # 整句隐藏
        assert "{" not in cell_text  # 无残留标记

    def test_qa_record_with_questions_and_blank_rows(self) -> None:
        """问答记录表：有题时逐题填入并带上培训目的，无题时保留空白行，两种情况都不残留标记。"""
        from app.modules.hr.service.qa_record_generator import generate_qa_record

        # 记录表是「考题表 + 得分表」两张表，考题与受训人行各在一张——两张表的格子都查
        doc = Document(BytesIO(generate_qa_record(
            training_content="GMP", training_purpose="目的X", training_date=None,
            questions=[
                {"file_no": "SOP.1", "question": "Q1", "answer": "A1", "score": 5},
                {"file_no": "SOP.2", "question": "Q2", "answer": "A2", "score": 5},
            ],
            trainee_names=["张三"],
        ).getvalue()))
        texts = [c.text for table in doc.tables for row in table.rows for c in row.cells]
        assert any("Q1" in t for t in texts) and any("Q2" in t for t in texts)
        assert any("目的X" in t for t in texts)
        assert not any("{" in t for t in texts)  # 无残留标记

        # 无题：保留 5 个空白行
        doc2 = Document(BytesIO(generate_qa_record(training_content="GMP").getvalue()))
        texts2 = [c.text for table in doc2.tables for row in table.rows for c in row.cells]
        assert not any("{" in t for t in texts2)
