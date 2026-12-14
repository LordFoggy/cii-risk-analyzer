"""Анализатор единых точек отказа (SPOF), what-if моделирования и рекомендаций КИИ."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from core.criteria_evaluator import (
    CATEGORY_LABELS,
    CategorizationResult,
    evaluate_categorization,
)
from core.graph_model import InfrastructureModel
from core.simulator import SimulationResult, simulate_failure

FSTEC_239_TRUST_LEVELS = {
    1: "Приказ ФСТЭК № 239 (п. 29): требуются сертифицированные СЗИ не ниже 4-го уровня доверия (УД 4).",
    2: "Приказ ФСТЭК № 239 (п. 29): требуются сертифицированные СЗИ не ниже 5-го уровня доверия (УД 5).",
    3: "Приказ ФСТЭК № 239 (п. 29): требуются сертифицированные СЗИ не ниже 6-го уровня доверия (УД 6).",
}


@dataclass
class AssetRiskReport:
    """Оценка критичности отдельного актива при его единичном отказе."""

    asset_id: str
    asset_name: str
    is_spof: bool
    failed_processes_count: int
    failed_process_names: list[str]
    resulting_category: int | None
    resulting_category_label: str
    simulation: SimulationResult
    categorization: CategorizationResult
    what_if_category: int | None
    what_if_category_label: str
    recommendation: str


@dataclass
class FullRiskAnalysis:
    """Сводный отчет по всем единичным отказам и абсолютному наихудшему сценарию."""

    worst_case_all_assets_sim: SimulationResult
    worst_case_all_assets_cat: CategorizationResult
    worst_single_asset: AssetRiskReport | None
    asset_reports: list[AssetRiskReport]
    spof_assets: list[AssetRiskReport]


def _category_sort_key(cat: int | None) -> int:
    """Ключ сортировки по значимости: 1 -> 0, 2 -> 1, 3 -> 2, None -> 99."""
    return cat if cat is not None else 99


def _compute_what_if_after_redundancy(
    asset_id: str,
    raw_items: list[tuple[str, dict[str, Any], SimulationResult, CategorizationResult]],
) -> tuple[int | None, list[str]]:
    """Определяет остаточный риск одиночных сбоев после резервирования N+1 для asset_id.

    При резервировании одного актива по схеме AND одиночный сбой этого узла (или его резерва)
    поглощается кластером, а исходы одиночных отказов остальных независимых активов сохраняются.
    """
    remaining_cats: list[int] = []
    remaining_critical_names: list[str] = []
    for other_id, other_attrs, _, other_cat in raw_items:
        if other_id == asset_id or other_cat.final_category is None:
            continue
        remaining_cats.append(other_cat.final_category)
        if other_cat.final_category <= 2:
            remaining_critical_names.append(other_attrs.get("name", other_id))

    worst_after = min(remaining_cats) if remaining_cats else None
    return worst_after, remaining_critical_names


def _build_analytical_recommendation(
    model: InfrastructureModel,
    asset_id: str,
    asset_name: str,
    sim: SimulationResult,
    cat: CategorizationResult,
    worst_before: int | None,
    what_if_cat: int | None,
    remaining_critical: list[str],
) -> str:
    """Формирует аналитическую рекомендацию на основе графа, критериев ПП № 127 и what-if расчета."""
    if not sim.failed_processes:
        if sim.degraded_services:
            degraded_names = ", ".join(model.get_node_name(s) for s in sim.degraded_services[:3])
            return (
                f"Узел защищён резервированием (кластер AND): при его сбое сервисы ({degraded_names}) "
                f"переходят в режим деградации, процессы КИИ продолжают работу."
            )
        return "Одиночный отказ узла не влияет на подключённые технологические процессы."

    # 1. Зависимые узлы, которые реально переходят в отказ при падении данного актива
    direct_vulnerable_targets = [
        model.get_node_name(dst)
        for dst in model.graph.successors(asset_id)
        if sim.node_states.get(dst) == "FAILED"
    ]
    targets_text = (
        f"Уязвимая зависимость без достаточного резерва: {', '.join(direct_vulnerable_targets)}. "
        if direct_vulnerable_targets
        else ""
    )

    # 2. Определяющие критерии ПП РФ № 127
    if cat.determining_criteria:
        crit_text = "; ".join(
            f"{c.code} ({c.value} {c.unit})" for c in cat.determining_criteria[:2]
        )
        reason_text = f"Определяющий критерий: {crit_text}. "
    else:
        reason_text = f"Останавливает процессы ({len(sim.failed_processes)} шт.) ниже порогов III кат. "

    # 3. Эффект от резервирования по what-if моделированию
    if cat.final_category is not None:
        if what_if_cat is None or _category_sort_key(what_if_cat) > _category_sort_key(worst_before):
            effect_text = (
                f"What-if: резервирование N+1 снизит максимальную категорию одиночного сбоя "
                f"по объекту с «{CATEGORY_LABELS[worst_before]}» до «{CATEGORY_LABELS[what_if_cat]}». "
            )
        elif remaining_critical:
            others = ", ".join(remaining_critical[:2])
            effect_text = (
                f"What-if: резервирование N+1 устранит риск отказа «{asset_name}» "
                f"(локальный сбой: {CATEGORY_LABELS[None]}), но в контуре останутся другие SPOF ({others}). "
            )
        else:
            effect_text = "What-if: резервирование N+1 полностью снимает единичный отказ данного узла. "
    else:
        effect_text = "Рекомендуется оценить целесообразность резервирования для непрерывности бизнес-процесса. "

    # 4. Привязка к Приказу ФСТЭК № 239
    fstec_text = FSTEC_239_TRUST_LEVELS.get(cat.final_category, "")

    return f"{targets_text}{reason_text}{effect_text}{fstec_text}".strip()


def analyze_infrastructure_risks(
    model: InfrastructureModel,
    rules: dict[str, Any],
) -> FullRiskAnalysis:
    """Перебирает одиночные отказы активов, выполняет what-if анализ резервирования и формирует рекомендации."""
    assets = model.get_nodes_by_layer("asset")
    all_asset_ids = [aid for aid, _ in assets]

    # 1. Абсолютный наихудший сценарий (одновременный отказ всех активов объекта)
    worst_all_sim = simulate_failure(model, all_asset_ids, rules)
    worst_all_cat = evaluate_categorization(worst_all_sim.aggregated_impacts, rules)

    # 2. Первый проход: симуляция одиночных отказов каждого актива
    raw_items: list[tuple[str, dict[str, Any], SimulationResult, CategorizationResult]] = []
    single_cats: list[int] = []
    for asset_id, attrs in assets:
        sim = simulate_failure(model, [asset_id], rules)
        cat = evaluate_categorization(sim.aggregated_impacts, rules)
        raw_items.append((asset_id, attrs, sim, cat))
        if cat.final_category is not None:
            single_cats.append(cat.final_category)

    worst_before = min(single_cats) if single_cats else None

    # 3. Второй проход: what-if моделирование резервирования и аналитические рекомендации
    reports: list[AssetRiskReport] = []
    for asset_id, attrs, sim, cat in raw_items:
        asset_name = attrs.get("name", asset_id)
        is_spof = len(sim.failed_processes) > 0
        proc_names = [model.get_node_name(pid) for pid in sim.failed_processes]

        if is_spof:
            what_if_cat, remaining_critical = _compute_what_if_after_redundancy(asset_id, raw_items)
        else:
            what_if_cat, remaining_critical = worst_before, []

        rec = _build_analytical_recommendation(
            model=model,
            asset_id=asset_id,
            asset_name=asset_name,
            sim=sim,
            cat=cat,
            worst_before=worst_before,
            what_if_cat=what_if_cat,
            remaining_critical=remaining_critical,
        )

        reports.append(
            AssetRiskReport(
                asset_id=asset_id,
                asset_name=asset_name,
                is_spof=is_spof,
                failed_processes_count=len(sim.failed_processes),
                failed_process_names=proc_names,
                resulting_category=cat.final_category,
                resulting_category_label=cat.final_category_label,
                simulation=sim,
                categorization=cat,
                what_if_category=what_if_cat,
                what_if_category_label=CATEGORY_LABELS[what_if_cat],
                recommendation=rec,
            )
        )

    # Сортируем от наиболее критичных (1-я категория и больше остановленных процессов) к безопасным
    reports.sort(
        key=lambda r: (
            _category_sort_key(r.resulting_category),
            -r.failed_processes_count,
            r.asset_name,
        )
    )
    spof_assets = [r for r in reports if r.is_spof]
    worst_single = reports[0] if reports else None

    return FullRiskAnalysis(
        worst_case_all_assets_sim=worst_all_sim,
        worst_case_all_assets_cat=worst_all_cat,
        worst_single_asset=worst_single,
        asset_reports=reports,
        spof_assets=spof_assets,
    )
