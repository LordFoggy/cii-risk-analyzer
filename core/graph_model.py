"""Графовая модель зависимостей компонентов ИТ-инфраструктуры и процессов КИИ."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import networkx as nx

VALID_LAYERS = ("asset", "service", "process")
VALID_MODES = ("OR", "AND", "THRESHOLD")


@dataclass
class InfrastructureModel:
    """Трехуровневый ориентированный ациклический граф зависимостей КИИ."""

    organization: str = "Организация — субъект КИИ"
    object_name: str = "Объект КИИ"
    object_type: str = "Информационная система (ИС)"
    sphere: str = "Информационные технологии"
    description: str = ""
    graph: nx.DiGraph = field(default_factory=nx.DiGraph)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "InfrastructureModel":
        """Создает модель графа из словаря (загруженного из JSON)."""
        model = cls(
            organization=data.get("organization", "Организация — субъект КИИ"),
            object_name=data.get("object_name", "Объект КИИ"),
            object_type=data.get("object_type", "Информационная система (ИС)"),
            sphere=data.get("sphere", "Не указана"),
            description=data.get("description", ""),
        )
        for node in data.get("nodes", []):
            model.add_node(
                node_id=node["id"],
                name=node.get("name", node["id"]),
                layer=node["layer"],
                dependency_mode=node.get("dependency_mode", "OR"),
                failure_threshold=int(node.get("failure_threshold", 1)),
                recovery_hours=float(node.get("recovery_hours", 4.0)),
                description=node.get("description", ""),
                impacts=dict(node.get("impacts", {})),
                hourly_impacts=dict(node.get("hourly_impacts", {})),
            )
        for edge in data.get("edges", []):
            model.add_edge(edge["source"], edge["target"])
        model.validate()
        return model

    @classmethod
    def from_json_file(cls, path: str | Path) -> "InfrastructureModel":
        """Загружает модель графа из JSON-файла."""
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return cls.from_dict(data)

    def to_dict(self) -> dict[str, Any]:
        """Сериализует модель графа в словарь для сохранения в JSON."""
        nodes = []
        for node_id, attrs in self.graph.nodes(data=True):
            node_data: dict[str, Any] = {
                "id": node_id,
                "name": attrs.get("name", node_id),
                "layer": attrs.get("layer", "asset"),
                "dependency_mode": attrs.get("dependency_mode", "OR"),
                "description": attrs.get("description", ""),
            }
            if attrs.get("dependency_mode") == "THRESHOLD":
                node_data["failure_threshold"] = int(attrs.get("failure_threshold", 1))
            if attrs.get("layer") == "asset":
                node_data["recovery_hours"] = attrs.get("recovery_hours", 4.0)
            if attrs.get("layer") == "process":
                node_data["impacts"] = attrs.get("impacts", {})
                if attrs.get("hourly_impacts"):
                    node_data["hourly_impacts"] = attrs.get("hourly_impacts", {})
            nodes.append(node_data)

        edges = [{"source": u, "target": v} for u, v in self.graph.edges()]
        return {
            "organization": self.organization,
            "object_name": self.object_name,
            "object_type": self.object_type,
            "sphere": self.sphere,
            "description": self.description,
            "nodes": nodes,
            "edges": edges,
        }

    def to_json_file(self, path: str | Path) -> None:
        """Сохраняет модель графа в JSON-файл."""
        with open(path, "w", encoding="utf-8") as f:
            json.dump(self.to_dict(), f, ensure_ascii=False, indent=2)

    def add_node(
        self,
        node_id: str,
        name: str,
        layer: str,
        dependency_mode: str = "OR",
        failure_threshold: int = 1,
        recovery_hours: float = 4.0,
        description: str = "",
        impacts: dict[str, float] | None = None,
        hourly_impacts: dict[str, float] | None = None,
    ) -> None:
        """Добавляет или обновляет вершину графа."""
        if layer not in VALID_LAYERS:
            raise ValueError(f"Недопустимый слой '{layer}'. Ожидалось: {VALID_LAYERS}")
        if dependency_mode not in VALID_MODES:
            raise ValueError(
                f"Недопустимый режим зависимости '{dependency_mode}'. Ожидалось: {VALID_MODES}"
            )
        threshold = max(1, int(failure_threshold))
        self.graph.add_node(
            node_id,
            name=name,
            layer=layer,
            dependency_mode=dependency_mode,
            failure_threshold=threshold,
            recovery_hours=float(recovery_hours),
            description=description,
            impacts=dict(impacts or {}),
            hourly_impacts=dict(hourly_impacts or {}),
        )

    def remove_node(self, node_id: str) -> None:
        """Удаляет вершину и все инцидентные ей связи."""
        if node_id in self.graph:
            self.graph.remove_node(node_id)

    def update_node(
        self,
        node_id: str,
        name: str,
        layer: str,
        dependency_mode: str = "OR",
        failure_threshold: int = 1,
        recovery_hours: float = 4.0,
        description: str = "",
        impacts: dict[str, float] | None = None,
        hourly_impacts: dict[str, float] | None = None,
    ) -> None:
        """Обновляет параметры существующей вершины, сохраняя все её связи."""
        if node_id not in self.graph:
            raise ValueError(f"Узел '{node_id}' не найден в графе")
        if layer not in VALID_LAYERS:
            raise ValueError(f"Недопустимый слой '{layer}'. Ожидалось: {VALID_LAYERS}")
        if dependency_mode not in VALID_MODES:
            raise ValueError(
                f"Недопустимый режим зависимости '{dependency_mode}'. Ожидалось: {VALID_MODES}"
            )
        threshold = max(1, int(failure_threshold))
        self.graph.nodes[node_id].update(
            {
                "name": name,
                "layer": layer,
                "dependency_mode": dependency_mode,
                "failure_threshold": threshold,
                "recovery_hours": float(recovery_hours),
                "description": description,
                "impacts": dict(impacts or {}),
                "hourly_impacts": dict(hourly_impacts or {}),
            }
        )

    def _unique_id(self, base: str) -> str:
        """Подбирает уникальный идентификатор узла на основе базового префикса."""
        if base not in self.graph:
            return base
        idx = 2
        while f"{base}_{idx}" in self.graph:
            idx += 1
        return f"{base}_{idx}"

    def add_redundancy_cluster(self, asset_id: str) -> tuple[str, str]:
        """Создает резервный актив и кластер AND для выбранного узла, перенося его исходящие связи."""
        if asset_id not in self.graph:
            raise ValueError(f"Актив '{asset_id}' не найден в графе")
        attrs = self.graph.nodes[asset_id]
        if attrs.get("layer") != "asset":
            raise ValueError("Резервирование по схеме N+1 применимо только к узлам слоя 'asset'")

        orig_name = attrs.get("name", asset_id)
        recovery_hours = float(attrs.get("recovery_hours", 4.0))
        outgoing_targets = list(self.graph.successors(asset_id))

        backup_id = self._unique_id(f"{asset_id}_backup")
        cluster_id = self._unique_id(f"cl_{asset_id}")

        self.add_node(
            node_id=backup_id,
            name=f"{orig_name} (резерв)",
            layer="asset",
            dependency_mode="OR",
            recovery_hours=recovery_hours,
            description=f"Резервный дублирующий узел для «{orig_name}»",
        )
        self.add_node(
            node_id=cluster_id,
            name=f"Кластер: {orig_name}",
            layer="service",
            dependency_mode="AND",
            description=f"Отказоустойчивый кластер (N+1) для «{orig_name}»",
        )

        for target in outgoing_targets:
            self.remove_edge(asset_id, target)
            self.add_edge(cluster_id, target)

        self.add_edge(asset_id, cluster_id)
        self.add_edge(backup_id, cluster_id)
        self.validate()
        return backup_id, cluster_id

    def add_edge(self, source: str, target: str) -> None:
        """Добавляет направленную зависимость: target зависит от source."""
        if source not in self.graph or target not in self.graph:
            raise ValueError(f"Обе вершины ({source}, {target}) должны существовать в графе")
        if source == target:
            raise ValueError("Петли в графе зависимостей запрещены")
        self.graph.add_edge(source, target)
        if not nx.is_directed_acyclic_graph(self.graph):
            self.graph.remove_edge(source, target)
            raise ValueError(f"Связь {source} -> {target} создает цикл в графе")

    def remove_edge(self, source: str, target: str) -> None:
        """Удаляет связь между вершинами."""
        if self.graph.has_edge(source, target):
            self.graph.remove_edge(source, target)

    def get_nodes_by_layer(self, layer: str) -> list[tuple[str, dict[str, Any]]]:
        """Возвращает список (node_id, attrs) для указанного слоя."""
        return [
            (nid, attrs)
            for nid, attrs in self.graph.nodes(data=True)
            if attrs.get("layer") == layer
        ]

    def get_node_name(self, node_id: str) -> str:
        """Возвращает человекочитаемое название узла."""
        return str(self.graph.nodes[node_id].get("name", node_id))

    def validate(self) -> None:
        """Проверяет ацикличность графа и корректность атрибутов вершин."""
        if not nx.is_directed_acyclic_graph(self.graph):
            raise ValueError("Граф зависимостей содержит цикл (должен быть DAG)")
        for nid, attrs in self.graph.nodes(data=True):
            layer = attrs.get("layer")
            if layer not in VALID_LAYERS:
                raise ValueError(f"Узел '{nid}' имеет некорректный слой: {layer}")
            mode = attrs.get("dependency_mode", "OR")
            if mode not in VALID_MODES:
                raise ValueError(f"Узел '{nid}' имеет некорректный режим зависимости: {mode}")
