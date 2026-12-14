"""Движок порогового каскадного распространения отказов в графе зависимостей КИИ."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import networkx as nx

from core.graph_model import InfrastructureModel

# Показатели ПП РФ № 127, значение которых измеряется длительностью простоя (в часах)
TIME_BASED_CRITERIA = frozenset({"gov_service_downtime_hours", "gov_interaction_hours"})


@dataclass
class SimulationResult:
    """Результат моделирования инцидента (отказа/компрометации активов)."""

    failed_assets: list[str]
    node_states: dict[str, str]
    failed_services: list[str]
    degraded_services: list[str]
    failed_processes: list[str]
    process_recovery_hours: dict[str, float]
    max_recovery_hours: float
    aggregated_impacts: dict[str, float]
    critical_paths: list[list[str]] = field(default_factory=list)


def _evaluate_dependent_state(
    pred_states: list[str],
    dependency_mode: str,
    failure_threshold: int = 1,
) -> str:
    """Вычисляет состояние зависимого узла по модели OR / AND / THRESHOLD (k-из-n)."""
    if not pred_states:
        return "OK"

    failed_count = sum(1 for st in pred_states if st == "FAILED")
    degraded_count = sum(1 for st in pred_states if st == "DEGRADED")

    if dependency_mode == "AND":
        # Отказоустойчивый кластер/резервирование: отказ только при падении всех узлов
        if failed_count == len(pred_states):
            return "FAILED"
        if failed_count > 0 or degraded_count > 0:
            return "DEGRADED"
        return "OK"

    if dependency_mode == "THRESHOLD":
        # Кворумный порог k-из-n: отказ наступает при падении >= effective_threshold источников
        effective_threshold = min(max(1, int(failure_threshold)), len(pred_states))
        if failed_count >= effective_threshold:
            return "FAILED"
        if failed_count > 0 or degraded_count > 0:
            return "DEGRADED"
        return "OK"

    # Последовательная (критическая) зависимость OR: отказ при падении любого узла
    if failed_count > 0:
        return "FAILED"
    if degraded_count > 0:
        return "DEGRADED"
    return "OK"


def _compute_process_criterion_value(
    node_attrs: dict[str, Any],
    criterion_id: str,
    rto_hours: float,
) -> float:
    """Вычисляет ущерб процесса по критерию с учетом RTO и почасовой ставки."""
    impacts = node_attrs.get("impacts", {})
    hourly_impacts = node_attrs.get("hourly_impacts", {})

    has_static = criterion_id in impacts and float(impacts[criterion_id]) > 0
    has_hourly = criterion_id in hourly_impacts and float(hourly_impacts[criterion_id]) > 0

    if criterion_id in TIME_BASED_CRITERIA:
        if not (has_static or has_hourly):
            return 0.0
        # Длительность недоступности определяется реальным временем восстановления (RTO) отказавших активов
        return rto_hours if rto_hours > 0 else float(impacts.get(criterion_id, 0.0))

    base_val = float(impacts.get(criterion_id, 0.0))
    hourly_rate = float(hourly_impacts.get(criterion_id, 0.0))
    return base_val + hourly_rate * rto_hours


def simulate_failure(
    model: InfrastructureModel,
    failed_asset_ids: list[str] | set[str],
    rules: dict[str, Any],
) -> SimulationResult:
    """Моделирует распространение отказа от выбранных активов до процессов КИИ."""
    graph = model.graph
    failed_set = set(failed_asset_ids)
    node_states: dict[str, str] = {}

    # Обход в топологическом порядке гарантирует расчет всех зависимостей до потребителя
    for node_id in nx.topological_sort(graph):
        attrs = graph.nodes[node_id]
        layer = attrs.get("layer")

        if layer == "asset":
            node_states[node_id] = "FAILED" if node_id in failed_set else "OK"
            continue

        preds = list(graph.predecessors(node_id))
        pred_states = [node_states[p] for p in preds]
        mode = attrs.get("dependency_mode", "OR")
        threshold = int(attrs.get("failure_threshold", 1))
        node_states[node_id] = _evaluate_dependent_state(pred_states, mode, threshold)

    failed_services = [
        nid
        for nid, _ in model.get_nodes_by_layer("service")
        if node_states.get(nid) == "FAILED"
    ]
    degraded_services = [
        nid
        for nid, _ in model.get_nodes_by_layer("service")
        if node_states.get(nid) == "DEGRADED"
    ]
    failed_processes = [
        nid
        for nid, _ in model.get_nodes_by_layer("process")
        if node_states.get(nid) == "FAILED"
    ]

    # Расчет времени восстановления (RTO) и критических путей только по реально отказавшим ветвям
    process_recovery_hours: dict[str, float] = {}
    critical_paths: list[list[str]] = []

    for proc_id in failed_processes:
        ancestors = nx.ancestors(graph, proc_id)
        affecting_failed_assets = [a for a in failed_set if a in ancestors]
        proc_failed_paths: list[list[str]] = []

        for asset_id in affecting_failed_assets:
            for path in nx.all_simple_paths(graph, asset_id, proc_id):
                if all(node_states.get(n) == "FAILED" for n in path):
                    proc_failed_paths.append(path)
                    critical_paths.append(path)

        if proc_failed_paths:
            causal_assets = {path[0] for path in proc_failed_paths}
            process_recovery_hours[proc_id] = max(
                float(graph.nodes[a].get("recovery_hours", 0.0))
                for a in causal_assets
            )
        else:
            process_recovery_hours[proc_id] = 0.0

    max_recovery_hours = max(process_recovery_hours.values(), default=0.0)

    # Агрегация показателей ущерба по правилам sum/max из criteria_rules.json
    aggregated_impacts: dict[str, float] = {}
    for crit in rules.get("criteria", []):
        cid = crit["id"]
        agg_mode = crit.get("agg", "sum")
        values = [
            _compute_process_criterion_value(
                graph.nodes[pid],
                cid,
                process_recovery_hours.get(pid, 0.0),
            )
            for pid in failed_processes
        ]
        if not values:
            aggregated_impacts[cid] = 0.0
        elif agg_mode == "max":
            aggregated_impacts[cid] = max(values)
        else:
            aggregated_impacts[cid] = sum(values)

    return SimulationResult(
        failed_assets=sorted(failed_set),
        node_states=node_states,
        failed_services=failed_services,
        degraded_services=degraded_services,
        failed_processes=failed_processes,
        process_recovery_hours=process_recovery_hours,
        max_recovery_hours=max_recovery_hours,
        aggregated_impacts=aggregated_impacts,
        critical_paths=critical_paths,
    )
