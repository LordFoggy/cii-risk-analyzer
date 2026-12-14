"""Модуль оценки показателей критериев значимости по Постановлению Правительства РФ № 127."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

CATEGORY_LABELS = {
    1: "I категория значимости",
    2: "II категория значимости",
    3: "III категория значимости",
    None: "Категория значимости не присваивается",
}


@dataclass
class CriterionEvaluation:
    """Результат оценки одного показателя критерия значимости."""

    criterion_id: str
    code: str
    group: str
    name: str
    unit: str
    value: float
    category: int | None
    category_label: str
    threshold_info: str


@dataclass
class CategorizationResult:
    """Итоговый результат категорирования объекта КИИ по всем показателям."""

    final_category: int | None
    final_category_label: str
    evaluations: list[CriterionEvaluation]
    determining_criteria: list[CriterionEvaluation]


def load_criteria_rules(path: str | Path) -> dict[str, Any]:
    """Загружает перечень показателей и пороговых значений ПП РФ № 127."""
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def _matches_interval(value: float, bound: dict[str, Any] | None) -> bool:
    """Проверяет попадание значения в интервал с учетом строгости границ."""
    if not bound:
        return False
    min_val = bound.get("min")
    max_val = bound.get("max")
    inc_min = bound.get("inclusive_min", True)
    inc_max = bound.get("inclusive_max", True)

    if min_val is not None:
        if inc_min and value < min_val:
            return False
        if not inc_min and value <= min_val:
            return False

    if max_val is not None:
        if inc_max and value > max_val:
            return False
        if not inc_max and value >= max_val:
            return False

    return True


def _format_interval(bound: dict[str, Any] | None, unit: str) -> str:
    """Форматирует пороговый интервал для отображения в таблице и отчете."""
    if not bound:
        return "—"
    min_val = bound.get("min")
    max_val = bound.get("max")
    inc_min = bound.get("inclusive_min", True)
    inc_max = bound.get("inclusive_max", True)

    if min_val is not None and max_val is None:
        op = "≥" if inc_min else ">"
        return f"{op} {min_val} {unit}"
    if min_val is not None and max_val is not None:
        if min_val == max_val and inc_min and inc_max:
            return f"= {min_val} {unit}"
        left = "[" if inc_min else "("
        right = "]" if inc_max else ")"
        return f"{left}{min_val}; {max_val}{right} {unit}"
    return "—"


def evaluate_criterion(rule: dict[str, Any], value: float) -> tuple[int | None, str]:
    """Определяет категорию (1, 2, 3 или None) для одного показателя."""
    if value <= 0:
        return None, "Ущерб отсутствует (ниже порога III категории)"

    for cat_num, key in ((1, "cat1"), (2, "cat2"), (3, "cat3")):
        bound = rule.get(key)
        if _matches_interval(value, bound):
            return cat_num, f"Порог {cat_num}-й кат.: {_format_interval(bound, rule['unit'])}"

    return None, f"Ниже порога III категории (< {rule.get('cat3', {}).get('min')} {rule['unit']})"


def evaluate_categorization(
    aggregated_impacts: dict[str, float],
    rules: dict[str, Any],
) -> CategorizationResult:
    """Применяет правило наихудшего сценария (максимальной значимости) по ПП РФ № 127."""
    evaluations: list[CriterionEvaluation] = []
    triggered_categories: list[int] = []

    for rule in rules.get("criteria", []):
        cid = rule["id"]
        val = float(aggregated_impacts.get(cid, 0.0))
        cat, info = evaluate_criterion(rule, val)
        if cat is not None:
            triggered_categories.append(cat)

        evaluations.append(
            CriterionEvaluation(
                criterion_id=cid,
                code=rule["code"],
                group=rule["group"],
                name=rule["name"],
                unit=rule["unit"],
                value=round(val, 4),
                category=cat,
                category_label=CATEGORY_LABELS[cat],
                threshold_info=info,
            )
        )

    # В ПП РФ № 127 категория 1 — наивысшая (число 1 < 2 < 3)
    final_category = min(triggered_categories) if triggered_categories else None
    determining = [
        ev for ev in evaluations if final_category is not None and ev.category == final_category
    ]

    return CategorizationResult(
        final_category=final_category,
        final_category_label=CATEGORY_LABELS[final_category],
        evaluations=evaluations,
        determining_criteria=determining,
    )
