"""Модуль генерации нормативных документов (.docx): Акт категорирования и форма ФСТЭК № 236."""

from __future__ import annotations

from datetime import date
from io import BytesIO
from pathlib import Path

from docx import Document
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.shared import Cm, Pt

from core.criteria_evaluator import CategorizationResult
from core.graph_model import InfrastructureModel
from core.simulator import SimulationResult
from core.spof_analyzer import FullRiskAnalysis


def _setup_document() -> Document:
    """Создает документ Word с ГОСТ-подобными полями и шрифтом Times New Roman."""
    doc = Document()
    section = doc.sections[0]
    section.top_margin = Cm(2.0)
    section.bottom_margin = Cm(2.0)
    section.left_margin = Cm(3.0)
    section.right_margin = Cm(1.5)

    style = doc.styles["Normal"]
    style.font.name = "Times New Roman"
    style.font.size = Pt(12)
    return doc


def _add_heading(doc: Document, text: str, align: WD_ALIGN_PARAGRAPH = WD_ALIGN_PARAGRAPH.LEFT, size: int = 13) -> None:
    p = doc.add_paragraph()
    p.alignment = align
    p.paragraph_format.space_before = Pt(10)
    p.paragraph_format.space_after = Pt(4)
    run = p.add_run(text)
    run.bold = True
    run.font.name = "Times New Roman"
    run.font.size = Pt(size)


def _add_paragraph(doc: Document, text: str, bold_prefix: str = "") -> None:
    p = doc.add_paragraph()
    p.paragraph_format.line_spacing = 1.15
    p.paragraph_format.space_after = Pt(4)
    if bold_prefix:
        r_pre = p.add_run(bold_prefix)
        r_pre.bold = True
        r_pre.font.name = "Times New Roman"
        r_pre.font.size = Pt(12)
    r_txt = p.add_run(text)
    r_txt.font.name = "Times New Roman"
    r_txt.font.size = Pt(12)


def _add_styled_table(doc: Document, headers: list[str], rows: list[list[str]]) -> None:
    table = doc.add_table(rows=1, cols=len(headers))
    table.style = "Table Grid"
    table.alignment = WD_TABLE_ALIGNMENT.CENTER

    hdr_cells = table.rows[0].cells
    for idx, text in enumerate(headers):
        hdr_cells[idx].text = text
        for p in hdr_cells[idx].paragraphs:
            for r in p.runs:
                r.bold = True
                r.font.name = "Times New Roman"
                r.font.size = Pt(10)

    for row_data in rows:
        row_cells = table.add_row().cells
        for idx, val in enumerate(row_data):
            row_cells[idx].text = str(val)
            for p in row_cells[idx].paragraphs:
                for r in p.runs:
                    r.font.name = "Times New Roman"
                    r.font.size = Pt(10)


def _doc_to_bytes(doc: Document) -> bytes:
    buf = BytesIO()
    doc.save(buf)
    buf.seek(0)
    return buf.getvalue()


def generate_categorization_act(
    model: InfrastructureModel,
    sim_result: SimulationResult,
    cat_result: CategorizationResult,
    risk_analysis: FullRiskAnalysis,
    out_path: str | Path | None = None,
) -> bytes:
    """Формирует Акт категорирования объекта КИИ в формате .docx."""
    doc = _setup_document()
    today_str = date.today().strftime("%d.%m.%Y")

    # Гриф утверждения
    p_approve = doc.add_paragraph()
    p_approve.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    r_app = p_approve.add_run(
        f"УТВЕРЖДАЮ\nРуководитель {model.organization}\n"
        f"__________________ / _______________ /\n«___» ____________ {date.today().year} г."
    )
    r_app.font.name = "Times New Roman"
    r_app.font.size = Pt(11)

    _add_heading(
        doc,
        "АКТ КАТЕГОРИРОВАНИЯ\nОБЪЕКТА КРИТИЧЕСКОЙ ИНФОРМАЦИОННОЙ ИНФРАСТРУКТУРЫ",
        align=WD_ALIGN_PARAGRAPH.CENTER,
        size=14,
    )
    _add_paragraph(doc, f"Дата составления: {today_str} г.")

    # Раздел 1
    _add_heading(doc, "1. Общие сведения об объекте КИИ")
    _add_paragraph(doc, model.organization, bold_prefix="Субъект КИИ: ")
    _add_paragraph(doc, model.object_name, bold_prefix="Наименование объекта КИИ: ")
    _add_paragraph(doc, model.object_type, bold_prefix="Тип объекта КИИ: ")
    _add_paragraph(doc, model.sphere, bold_prefix="Сфера деятельности: ")
    if model.description:
        _add_paragraph(doc, model.description, bold_prefix="Назначение и описание: ")

    # Раздел 2
    _add_heading(doc, "2. Состав программно-аппаратных средств и сервисов")
    asset_rows = [
        [
            attrs.get("name", nid),
            "Актив (ПАК/Сеть)",
            f"RTO ~ {attrs.get('recovery_hours', 4)} ч.",
            attrs.get("description", ""),
        ]
        for nid, attrs in model.get_nodes_by_layer("asset")
    ]
    service_rows = [
        [
            attrs.get("name", nid),
            f"Сервис (логика {attrs.get('dependency_mode', 'OR')})",
            "—",
            attrs.get("description", ""),
        ]
        for nid, attrs in model.get_nodes_by_layer("service")
    ]
    _add_styled_table(
        doc,
        ["Наименование компонента", "Уровень / Режим", "Время восст.", "Описание"],
        asset_rows + service_rows,
    )

    # Раздел 3
    _add_heading(doc, "3. Сведения о моделируемом сценарии и оценке критериев значимости (ПП РФ № 127)")
    failed_asset_names = ", ".join(model.get_node_name(aid) for aid in sim_result.failed_assets) or "Нет"
    failed_proc_names = ", ".join(model.get_node_name(pid) for pid in sim_result.failed_processes) or "Нет"
    _add_paragraph(doc, failed_asset_names, bold_prefix="Смоделированный отказ активов: ")
    _add_paragraph(doc, failed_proc_names, bold_prefix="Затронутые технологические/бизнес-процессы: ")

    crit_rows = [
        [
            ev.code,
            ev.group,
            ev.name,
            f"{ev.value} {ev.unit}",
            ev.category_label,
            ev.threshold_info,
        ]
        for ev in cat_result.evaluations
        if ev.value > 0 or ev.category is not None
    ]
    if not crit_rows:
        crit_rows = [["—", "Все группы", "Ущерб по показателям ПП РФ № 127 не выявлен", "0", "Без категории", "Ниже порогов III кат."]]

    _add_styled_table(
        doc,
        ["Код", "Группа критериев", "Показатель значимости", "Расчетное значение", "Категория", "Порог ПП № 127"],
        crit_rows,
    )

    # Раздел 4
    _add_heading(doc, "4. Выявленные единые точки отказа (SPOF) и рекомендации")
    if risk_analysis.spof_assets:
        spof_rows = [
            [
                r.asset_name,
                ", ".join(r.failed_process_names),
                r.resulting_category_label,
                r.recommendation,
            ]
            for r in risk_analysis.spof_assets
        ]
        _add_styled_table(
            doc,
            ["Критический актив (SPOF)", "Останавливаемые процессы", "Итоговая категория", "Рекомендация"],
            spof_rows,
        )
    else:
        _add_paragraph(doc, "Одиночных точек отказа (SPOF), останавливающих процессы, не выявлено (присутствует резервирование).")

    # Раздел 5
    _add_heading(doc, "5. Заключение комиссии по категорированию")
    _add_paragraph(
        doc,
        cat_result.final_category_label.upper(),
        bold_prefix="Присвоенная категория значимости объекта КИИ: ",
    )
    if cat_result.determining_criteria:
        det_str = "; ".join(f"{c.code} «{c.name}» ({c.value} {c.unit})" for c in cat_result.determining_criteria)
        _add_paragraph(doc, det_str, bold_prefix="Определяющие показатели: ")

    _add_paragraph(doc, "\nПредседатель комиссии: ___________________ / _______________ /")
    _add_paragraph(doc, "Члены комиссии:        ___________________ / _______________ /")

    data = _doc_to_bytes(doc)
    if out_path:
        Path(out_path).write_bytes(data)
    return data


def generate_fstec_236_form(
    model: InfrastructureModel,
    sim_result: SimulationResult,
    cat_result: CategorizationResult,
    out_path: str | Path | None = None,
) -> bytes:
    """Формирует Сведения о результатах категорирования по форме Приказа ФСТЭК России № 236."""
    doc = _setup_document()

    _add_heading(
        doc,
        "СВЕДЕНИЯ\nо результатах присвоения объекту критической информационной инфраструктуры "
        "одной из категорий значимости либо об отсутствии необходимости присвоения ему одной из таких категорий\n"
        "(по форме Приказа ФСТЭК России от 22.12.2017 № 236)",
        align=WD_ALIGN_PARAGRAPH.CENTER,
        size=12,
    )

    processes_desc = "; ".join(
        f"{attrs.get('name', pid)} ({attrs.get('description', '')})"
        for pid, attrs in model.get_nodes_by_layer("process")
    )
    assets_desc = "; ".join(
        attrs.get("name", aid) for aid, attrs in model.get_nodes_by_layer("asset")
    )
    services_desc = "; ".join(
        attrs.get("name", sid) for sid, attrs in model.get_nodes_by_layer("service")
    )

    info_rows = [
        ["1", "Наименование субъекта КИИ", model.organization],
        ["2", "Сфера деятельности субъекта КИИ (ст. 2 № 187-ФЗ)", model.sphere],
        ["3", "Наименование объекта КИИ", model.object_name],
        ["4", "Тип объекта КИИ (ИС / АСУ / ИТКС)", model.object_type],
        ["5", "Критически важные процессы, обеспечиваемые объектом", processes_desc or "Не указаны"],
        ["6", "Программно-аппаратные средства (активы) объекта", assets_desc or "Не указаны"],
        ["7", "Прикладные и инфраструктурные сервисы", services_desc or "Не указаны"],
        ["8", "Присвоенная категория значимости", cat_result.final_category_label],
    ]
    _add_styled_table(doc, ["№", "Реквизит сведений", "Значение"], info_rows)

    _add_heading(doc, "Значения показателей критериев значимости (Приложение № 1 к ПП РФ № 127)")
    crit_rows = [
        [
            ev.code,
            ev.name,
            f"{ev.value} {ev.unit}",
            ev.category_label,
        ]
        for ev in cat_result.evaluations
    ]
    _add_styled_table(
        doc,
        ["Код", "Показатель критерия значимости", "Расчетное значение", "Итоговая оценка"],
        crit_rows,
    )

    _add_paragraph(
        doc,
        f"\nРуководитель субъекта КИИ: ___________________ / _______________ /   Дата: {date.today().strftime('%d.%m.%Y')} г.",
    )

    data = _doc_to_bytes(doc)
    if out_path:
        Path(out_path).write_bytes(data)
    return data
