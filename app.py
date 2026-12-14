"""Веб-приложение Streamlit: Система категоризации объектов КИИ."""

from __future__ import annotations

import json
from pathlib import Path

import pandas as pd
import streamlit as st
from pyvis.network import Network

from core.criteria_evaluator import evaluate_categorization, load_criteria_rules
from core.graph_model import InfrastructureModel
from core.simulator import SimulationResult, TIME_BASED_CRITERIA, simulate_failure
from core.spof_analyzer import analyze_infrastructure_risks
from reports.docx_generator import generate_categorization_act, generate_fstec_236_form

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
RULES_PATH = DATA_DIR / "criteria_rules.json"

PRESETS = {
    "ГБУЗ «Городская клиническая больница № 1» (I кат. + SPOF)": DATA_DIR / "hospital_infrastructure.json",
    "ПАО «Региональные электрические сети» — АСУ ТП подстанции (II/I кат.)": DATA_DIR / "substation_asutp.json",
    "АО «Региональные тепловые сети» — АИС СЭД (Без категории)": DATA_DIR / "corporate_portal.json",
}

LAYER_LABELS = {"asset": "Актив", "service": "Сервис", "process": "Процесс"}
LAYER_LEVELS = {"asset": 0, "service": 1, "process": 2}
STATE_COLORS = {
    "FAILED": "#e74c3c",
    "DEGRADED": "#f39c12",
}
DEFAULT_LAYER_COLORS = {
    "asset": "#3498db",
    "service": "#1abc9c",
    "process": "#9b59b6",
}


def _render_pyvis_graph(model: InfrastructureModel, sim: SimulationResult) -> str:
    """Строит интерактивный HTML-граф зависимостей с многострочными подсказками."""
    net = Network(height="470px", width="100%", directed=True, bgcolor="#ffffff", font_color="#1f2937")
    net.set_options(
        """
        {
          "layout": {
            "hierarchical": {
              "enabled": true,
              "direction": "LR",
              "sortMethod": "directed",
              "levelSeparation": 260,
              "nodeSpacing": 130
            }
          },
          "physics": {"enabled": false},
          "interaction": {
            "hover": true,
            "tooltipDelay": 120
          },
          "edges": {
            "arrows": {"to": {"enabled": true, "scaleFactor": 0.8}},
            "smooth": {"type": "cubicBezier", "roundness": 0.4}
          }
        }
        """
    )

    for node_id, attrs in model.graph.nodes(data=True):
        layer = attrs.get("layer", "asset")
        state = sim.node_states.get(node_id, "OK")
        mode = attrs.get("dependency_mode", "OR")
        threshold = int(attrs.get("failure_threshold", 1))
        in_deg = model.graph.in_degree(node_id)
        name = attrs.get("name", node_id)
        desc = attrs.get("description", "").strip()

        color = STATE_COLORS.get(state, DEFAULT_LAYER_COLORS.get(layer, "#95a5a6"))
        shape = {"asset": "box", "service": "ellipse", "process": "diamond"}.get(layer, "dot")
        if layer == "asset":
            mode_tag = ""
        elif mode == "THRESHOLD":
            mode_tag = f" [порог {threshold}/{max(in_deg, threshold)}]"
        else:
            mode_tag = f" [{mode}]"
        label = f"{name}{mode_tag}"

        # vis-network 9.x рендерит title как текст без HTML-разметки, поэтому используем переносы \n
        lines = [
            f"{name}",
            f"ID: {node_id}",
            f"Слой: {LAYER_LABELS.get(layer, layer)}",
            f"Состояние: {state}",
        ]
        if layer == "asset":
            lines.append(f"Время восст. (RTO): {attrs.get('recovery_hours', 4.0)} ч.")
        else:
            if mode == "AND":
                mode_desc = "AND (резерв: отказ при падении всех)"
            elif mode == "THRESHOLD":
                mode_desc = f"THRESHOLD (отказ при падении >= {threshold} из {in_deg} источников)"
            else:
                mode_desc = "OR (критич.: отказ от любого)"
            lines.append(f"Логика: {mode_desc}")
        if layer == "process" and attrs.get("impacts"):
            imp_str = ", ".join(f"{k}={v}" for k, v in attrs["impacts"].items())
            lines.append(f"Базовый ущерб: {imp_str}")
        if layer == "process" and attrs.get("hourly_impacts"):
            hr_str = ", ".join(f"{k}={v}/ч" for k, v in attrs["hourly_impacts"].items())
            lines.append(f"Почасовой ущерб (× RTO): {hr_str}")
        if desc:
            lines.append(f"Описание: {desc}")

        net.add_node(
            node_id,
            label=label,
            title="\n".join(lines),
            color=color,
            shape=shape,
            level=LAYER_LEVELS.get(layer, 0),
        )

    for u, v in model.graph.edges():
        edge_color = "#e74c3c" if sim.node_states.get(u) == "FAILED" else "#94a3b8"
        net.add_edge(u, v, color=edge_color, width=2 if edge_color == "#e74c3c" else 1)

    html = net.generate_html()
    tooltip_css = """
    <style>
      div.vis-tooltip {
        white-space: pre-wrap !important;
        max-width: 340px !important;
        word-wrap: break-word !important;
        font-family: "Segoe UI", sans-serif !important;
        font-size: 13px !important;
        line-height: 1.45 !important;
        padding: 8px 12px !important;
        background-color: #ffffff !important;
        color: #1f2937 !important;
        border: 1px solid #cbd5e1 !important;
        border-radius: 6px !important;
        box-shadow: 0 4px 12px rgba(0, 0, 0, 0.12) !important;
      }
    </style>
    """
    return html.replace("</head>", f"{tooltip_css}\n</head>")


def _init_state() -> None:
    if "model_dict" not in st.session_state:
        default_path = next(iter(PRESETS.values()))
        st.session_state.model_dict = InfrastructureModel.from_json_file(default_path).to_dict()
        st.session_state.preset_name = next(iter(PRESETS.keys()))
        st.session_state.failed_assets = []


def _save_model(model: InfrastructureModel) -> None:
    """Сохраняет обновленную модель в session_state и очищает несуществующие failed_assets."""
    existing_assets = {aid for aid, _ in model.get_nodes_by_layer("asset")}
    st.session_state.failed_assets = [
        aid for aid in st.session_state.failed_assets if aid in existing_assets
    ]
    st.session_state.model_dict = model.to_dict()


LEVEL_LABELS = {
    0: "0 — не применимо / нет ущерба",
    1: "1 — локальный / III кат.",
    2: "2 — региональный / II кат.",
    3: "3 — межрегиональный (федеральный) / I кат.",
}


def _render_process_impacts_inputs(
    rules: dict,
    cur_impacts: dict[str, float],
    cur_hourly: dict[str, float],
    key_prefix: str,
) -> tuple[dict[str, float], dict[str, float]]:
    """Отрисовывает поля для всех 13 показателей ПП РФ № 127 и возвращает (impacts, hourly_impacts)."""
    new_impacts: dict[str, float] = {}
    new_hourly: dict[str, float] = {}

    c1, c2, c3 = st.columns(3)
    life_val = c1.number_input(
        "Люди (чел.)",
        min_value=0,
        value=int(cur_impacts.get("life_health_people", 0)),
        key=f"{key_prefix}_life",
    )
    inc_val = c2.number_input(
        "Доход баз. (%)",
        min_value=0.0,
        value=float(cur_impacts.get("org_income_loss_pct", 0.0)),
        step=0.5,
        key=f"{key_prefix}_inc",
    )
    h_inc_val = c3.number_input(
        "Доход (%/час)",
        min_value=0.0,
        value=float(cur_hourly.get("org_income_loss_pct", 0.0)),
        step=0.25,
        key=f"{key_prefix}_hinc",
    )
    track_gov_dt = st.checkbox(
        "Процесс относится к госуслугам (П. 5, длительность простоя = RTO)",
        value=float(cur_impacts.get("gov_service_downtime_hours", 0.0)) > 0,
        key=f"{key_prefix}_gdt",
    )

    if life_val > 0:
        new_impacts["life_health_people"] = float(life_val)
    if inc_val > 0:
        new_impacts["org_income_loss_pct"] = float(inc_val)
    if h_inc_val > 0:
        new_hourly["org_income_loss_pct"] = float(h_inc_val)
    if track_gov_dt:
        new_impacts["gov_service_downtime_hours"] = max(
            1.0, float(cur_impacts.get("gov_service_downtime_hours", 1.0))
        )

    primary_ids = {"life_health_people", "org_income_loss_pct", "gov_service_downtime_hours"}
    with st.expander("Остальные показатели ПП РФ № 127 (все 13 критериев)"):
        for rule in rules.get("criteria", []):
            cid = rule["id"]
            if cid in primary_ids:
                continue
            label = f"{rule['code']}: {rule['name']} ({rule['unit']})"
            cur_val = float(cur_impacts.get(cid, 0.0))

            if cid in TIME_BASED_CRITERIA:
                checked = st.checkbox(
                    f"{rule['code']}: {rule['name']} (простой = RTO)",
                    value=cur_val > 0,
                    key=f"{key_prefix}_{cid}",
                )
                if checked:
                    new_impacts[cid] = max(1.0, cur_val)
            elif rule.get("unit") == "уровень (1-3)":
                lvl = st.selectbox(
                    label,
                    options=[0, 1, 2, 3],
                    index=min(3, max(0, int(cur_val))),
                    format_func=lambda x: LEVEL_LABELS[x],
                    key=f"{key_prefix}_{cid}",
                )
                if lvl > 0:
                    new_impacts[cid] = float(lvl)
            else:
                is_fine_pct = cid == "budget_loss_pct"
                val = st.number_input(
                    label,
                    min_value=0.0,
                    value=cur_val,
                    step=0.001 if is_fine_pct else 1.0,
                    format="%.4f" if is_fine_pct else "%.2f",
                    key=f"{key_prefix}_{cid}",
                )
                if val > 0:
                    new_impacts[cid] = float(val)

    return new_impacts, new_hourly


def _render_graph_editor(model: InfrastructureModel, risk_analysis, rules: dict) -> None:
    """Отображает встроенный редактор узлов, связей и быстрого резервирования прямо под графом."""
    st.subheader("Редактор графа и архитектуры")
    st.caption(
        "Подсказка: отказоустойчивость (логика AND) задается на узле-потребителе (например, кластере сервисов), "
        "который объединяет основной и резервный активы. Одиночный актив можно зарезервировать в один клик ниже."
    )

    all_nodes = {nid: attrs.get("name", nid) for nid, attrs in model.graph.nodes(data=True)}
    assets_list = model.get_nodes_by_layer("asset")
    spof_ids = {r.asset_id for r in risk_analysis.spof_assets}

    col_edit, col_add = st.columns(2)

    # --- Левая колонка: Редактирование / удаление узла + Быстрое резервирование ---
    with col_edit:
        with st.container(border=True):
            st.markdown("#### Редактировать или удалить узел")
            if not all_nodes:
                st.info("В графе пока нет узлов.")
            else:
                edit_nid = st.selectbox(
                    "Выберите узел",
                    options=list(all_nodes.keys()),
                    format_func=lambda x: f"{all_nodes[x]} ({x})",
                    key="edit_node_select",
                )
                attrs = model.graph.nodes[edit_nid]
                cur_layer = attrs.get("layer", "asset")
                cur_mode = attrs.get("dependency_mode", "OR")
                cur_threshold = int(attrs.get("failure_threshold", 1))
                cur_impacts = dict(attrs.get("impacts", {}))
                cur_hourly = dict(attrs.get("hourly_impacts", {}))

                e_name = st.text_input("Название", value=attrs.get("name", edit_nid), key=f"ename_{edit_nid}")
                e_layer = st.selectbox(
                    "Слой",
                    ["asset", "service", "process"],
                    index=["asset", "service", "process"].index(cur_layer),
                    format_func=lambda x: LAYER_LABELS[x],
                    key=f"elayer_{edit_nid}",
                )

                e_threshold = cur_threshold
                if e_layer != "asset":
                    e_mode = st.selectbox(
                        "Логика зависимостей",
                        ["OR", "AND", "THRESHOLD"],
                        index=["OR", "AND", "THRESHOLD"].index(cur_mode),
                        format_func=lambda m: {
                            "OR": "OR — отказ от любого источника",
                            "AND": "AND — кластер (отказ только при падении всех)",
                            "THRESHOLD": "THRESHOLD — кворум k из n источников",
                        }[m],
                        key=f"emode_{edit_nid}",
                    )
                    if e_mode == "THRESHOLD":
                        e_threshold = st.number_input(
                            "Порог отказа k (откажет при падении >= k источников)",
                            min_value=1,
                            value=max(1, cur_threshold),
                            step=1,
                            key=f"ethr_{edit_nid}",
                        )
                else:
                    e_mode = "OR"
                    st.caption("Для активов логика срабатывания не задается (она определяется на зависимых сервисах/кластерах).")

                e_rto = float(attrs.get("recovery_hours", 4.0))
                if e_layer == "asset":
                    e_rto = st.number_input(
                        "Время восстановления RTO (часов)",
                        min_value=0.5,
                        value=e_rto,
                        step=0.5,
                        key=f"erto_{edit_nid}",
                    )

                new_impacts, new_hourly = cur_impacts, cur_hourly
                if e_layer == "process":
                    new_impacts, new_hourly = _render_process_impacts_inputs(
                        rules, cur_impacts, cur_hourly, key_prefix=f"edit_{edit_nid}"
                    )

                e_desc = st.text_input("Описание", value=attrs.get("description", ""), key=f"edesc_{edit_nid}")

                b_save, b_del = st.columns(2)
                if b_save.button("Сохранить изменения", width="stretch", key=f"bsave_{edit_nid}"):
                    try:
                        model.update_node(
                            node_id=edit_nid,
                            name=e_name.strip() or edit_nid,
                            layer=e_layer,
                            dependency_mode=e_mode,
                            failure_threshold=int(e_threshold),
                            recovery_hours=e_rto,
                            description=e_desc.strip(),
                            impacts=new_impacts if e_layer == "process" else {},
                            hourly_impacts=new_hourly if e_layer == "process" else {},
                        )
                        _save_model(model)
                        st.success("Узел обновлен.")
                        st.rerun()
                    except Exception as exc:
                        st.error(str(exc))

                if b_del.button("Удалить узел", width="stretch", key=f"bdel_{edit_nid}"):
                    model.remove_node(edit_nid)
                    _save_model(model)
                    st.success(f"Узел '{edit_nid}' удален.")
                    st.rerun()

        with st.container(border=True):
            st.markdown("#### Быстрое резервирование актива (N+1)")
            if not assets_list:
                st.info("Нет активов для резервирования.")
            else:
                asset_ids = [aid for aid, _ in assets_list]
                r_aid = st.selectbox(
                    "Выберите актив для создания резерва",
                    options=asset_ids,
                    format_func=lambda aid: f"{'[SPOF] ' if aid in spof_ids else ''}{all_nodes[aid]} ({aid})",
                    key="reserve_asset_select",
                )
                if st.button("Создать дубликат + кластер [AND]", width="stretch"):
                    try:
                        b_id, c_id = model.add_redundancy_cluster(r_aid)
                        _save_model(model)
                        st.success(f"Создан резерв '{b_id}' и кластер '{c_id}' (AND). Прямые связи перенесены.")
                        st.rerun()
                    except Exception as exc:
                        st.error(str(exc))

    # --- Правая колонка: Добавить новый узел + Управление связями ---
    with col_add:
        with st.container(border=True):
            st.markdown("#### Добавить новый узел")
            n_layer = st.selectbox(
                "Слой нового узла",
                ["asset", "service", "process"],
                format_func=lambda x: LAYER_LABELS[x],
                key="add_node_layer",
            )
            n_id = st.text_input("Уникальный ID (латиницей)", placeholder="например, sw_core_2", key="add_node_id")
            n_name = st.text_input("Название узла", placeholder="например, Резервный коммутатор ядра", key="add_node_name")

            n_threshold = 1
            if n_layer != "asset":
                n_mode = st.selectbox(
                    "Логика зависимостей",
                    ["OR", "AND", "THRESHOLD"],
                    format_func=lambda m: {
                        "OR": "OR — отказ от любого источника",
                        "AND": "AND — кластер (отказ только при падении всех)",
                        "THRESHOLD": "THRESHOLD — кворум k из n источников",
                    }[m],
                    key="add_node_mode",
                )
                if n_mode == "THRESHOLD":
                    n_threshold = st.number_input(
                        "Порог отказа k (откажет при падении >= k источников)",
                        min_value=1,
                        value=2,
                        step=1,
                        key="add_node_thr",
                    )
            else:
                n_mode = "OR"

            n_rto = 4.0
            if n_layer == "asset":
                n_rto = st.number_input("Время восстановления RTO (часов)", min_value=0.5, value=4.0, step=0.5, key="add_node_rto")

            add_impacts, add_hourly = {}, {}
            if n_layer == "process":
                add_impacts, add_hourly = _render_process_impacts_inputs(
                    rules, {}, {}, key_prefix="add"
                )

            n_desc = st.text_input("Описание", placeholder="Краткое назначение компонента", key="add_node_desc")

            if st.button("Добавить узел в граф", width="stretch"):
                if not n_id.strip() or not n_name.strip():
                    st.error("Укажите ID и название узла.")
                else:
                    try:
                        model.add_node(
                            node_id=n_id.strip(),
                            name=n_name.strip(),
                            layer=n_layer,
                            dependency_mode=n_mode,
                            failure_threshold=int(n_threshold),
                            recovery_hours=n_rto,
                            description=n_desc.strip(),
                            impacts=add_impacts,
                            hourly_impacts=add_hourly,
                        )
                        _save_model(model)
                        st.success(f"Узел '{n_name}' добавлен.")
                        st.rerun()
                    except Exception as exc:
                        st.error(str(exc))

        with st.container(border=True):
            st.markdown("#### Управление связями (`Источник → Потребитель`)")
            if len(all_nodes) >= 2:
                c_s, c_d = st.columns(2)
                src = c_s.selectbox(
                    "Источник (от чего зависит)",
                    list(all_nodes.keys()),
                    format_func=lambda x: all_nodes[x],
                    key="edge_src",
                )
                dst = c_d.selectbox(
                    "Потребитель (что зависит)",
                    list(all_nodes.keys()),
                    format_func=lambda x: all_nodes[x],
                    key="edge_dst",
                )
                if st.button("Добавить связь", width="stretch"):
                    try:
                        model.add_edge(src, dst)
                        _save_model(model)
                        st.success(f"Связь {all_nodes[src]} → {all_nodes[dst]} добавлена.")
                        st.rerun()
                    except Exception as exc:
                        st.error(str(exc))

            edges_list = list(model.graph.edges())
            if edges_list:
                edge_to_del = st.selectbox(
                    "Удалить существующую связь",
                    options=edges_list,
                    format_func=lambda e: f"{all_nodes.get(e[0], e[0])} ({e[0]}) → {all_nodes.get(e[1], e[1])} ({e[1]})",
                    key="edge_del_select",
                )
                if st.button("Удалить выбранную связь", width="stretch"):
                    model.remove_edge(edge_to_del[0], edge_to_del[1])
                    _save_model(model)
                    st.success("Связь удалена.")
                    st.rerun()


def main() -> None:
    st.set_page_config(
        page_title="Система категорирования объектов КИИ",
        layout="wide",
    )
    _init_state()
    rules = load_criteria_rules(RULES_PATH)

    st.title("Система категоризации объектов критической информационной инфраструктуры")
    st.caption(
        "Графовая модель зависимостей (Активы → Сервисы → Процессы), пороговое моделирование отказов, "
        "поиск единых точек отказа (SPOF) и расчет по ПП РФ № 127"
    )

    # --- Боковая панель ---
    with st.sidebar:
        st.header("Конфигурация модели")
        selected_preset = st.selectbox("Готовый сценарий инфраструктуры", list(PRESETS.keys()))
        if st.button("Загрузить выбранный сценарий", width="stretch"):
            loaded = InfrastructureModel.from_json_file(PRESETS[selected_preset])
            st.session_state.model_dict = loaded.to_dict()
            st.session_state.preset_name = selected_preset
            st.session_state.failed_assets = []
            st.rerun()

        uploaded = st.file_uploader("Или загрузите свой JSON-файл топологии", type=["json"])
        if uploaded is not None:
            try:
                raw_data = json.load(uploaded)
                validated = InfrastructureModel.from_dict(raw_data)
                st.session_state.model_dict = validated.to_dict()
                st.session_state.failed_assets = []
                st.success("Топология успешно загружена!")
            except Exception as exc:
                st.error(f"Ошибка загрузки JSON: {exc}")

        st.divider()
        model = InfrastructureModel.from_dict(st.session_state.model_dict)
        st.subheader("Сведения об объекте КИИ")
        org_input = st.text_input("Субъект КИИ", value=model.organization)
        obj_input = st.text_input("Наименование объекта КИИ", value=model.object_name)
        type_input = st.text_input("Тип объекта (ИС / АСУ / ИТКС)", value=model.object_type)
        sphere_input = st.text_input("Сфера деятельности", value=model.sphere)

        if (
            org_input != model.organization
            or obj_input != model.object_name
            or type_input != model.object_type
            or sphere_input != model.sphere
        ):
            model.organization = org_input
            model.object_name = obj_input
            model.object_type = type_input
            model.sphere = sphere_input
            st.session_state.model_dict = model.to_dict()

        st.download_button(
            "Экспорт топологии в JSON",
            data=json.dumps(model.to_dict(), ensure_ascii=False, indent=2).encode("utf-8"),
            file_name="cii_topology.json",
            mime="application/json",
            width="stretch",
        )

    # Расчеты для текущего состояния модели (пересчитываются автоматически при любом изменении графа)
    assets = model.get_nodes_by_layer("asset")
    asset_map = {aid: attrs.get("name", aid) for aid, attrs in assets}
    valid_failed = [aid for aid in st.session_state.failed_assets if aid in asset_map]

    risk_analysis = analyze_infrastructure_risks(model, rules)

    # --- Вкладки интерфейса ---
    tab_graph, tab_criteria, tab_spof, tab_reports = st.tabs(
        [
            "Граф, моделирование и редактор",
            "Расчет категории (ПП РФ № 127)",
            "Анализ уязвимостей (SPOF)",
            "Документы ФСТЭК (.docx)",
        ]
    )

    with tab_graph:
        col_ctrl, col_viz = st.columns([1, 2.3])
        with col_ctrl:
            st.subheader("Сценарий инцидента")
            c1, c2 = st.columns(2)
            if c1.button("Отказать все", width="stretch"):
                st.session_state.failed_assets = list(asset_map.keys())
                st.rerun()
            if c2.button("Сбросить", width="stretch"):
                st.session_state.failed_assets = []
                st.rerun()

            selected_failed = st.multiselect(
                "Выберите скомпрометированные / отказавшие активы:",
                options=list(asset_map.keys()),
                default=valid_failed,
                format_func=lambda x: asset_map[x],
            )
            if selected_failed != st.session_state.failed_assets:
                st.session_state.failed_assets = selected_failed
                st.rerun()

            sim = simulate_failure(model, selected_failed, rules)
            cat_res = evaluate_categorization(sim.aggregated_impacts, rules)

            st.divider()
            st.metric("Итоговая категория (текущий сценарий)", cat_res.final_category_label)
            m1, m2, m3, m4 = st.columns(4)
            m1.metric("Сервисов", len(sim.failed_services))
            m2.metric("На резерве", len(sim.degraded_services))
            m3.metric("Процессов", len(sim.failed_processes))
            m4.metric("RTO простоя", f"{sim.max_recovery_hours:.1f} ч.")

            if sim.degraded_services:
                st.warning(
                    "Сервисы в деградации (удержаны резервом AND): "
                    + ", ".join(model.get_node_name(s) for s in sim.degraded_services)
                )
            if sim.failed_processes:
                st.error(
                    "Остановленные процессы: "
                    + ", ".join(model.get_node_name(p) for p in sim.failed_processes)
                )
            if sim.critical_paths:
                with st.expander("Цепочки распространения отказа", expanded=True):
                    for path in sim.critical_paths:
                        st.write(" → ".join(model.get_node_name(n) for n in path))

        with col_viz:
            st.subheader("Интерактивный граф зависимостей")
            st.markdown(
                '<div style="font-size:0.85rem;color:#94a3b8;margin-bottom:6px;">'
                '<span style="display:inline-block;width:10px;height:10px;border-radius:2px;background:#3498db;margin-right:5px;"></span>Актив &nbsp;|&nbsp; '
                '<span style="display:inline-block;width:10px;height:10px;border-radius:50%;background:#1abc9c;margin-right:5px;"></span>Сервис &nbsp;|&nbsp; '
                '<span style="display:inline-block;width:10px;height:10px;transform:rotate(45deg);background:#9b59b6;margin-right:6px;"></span>Процесс &nbsp;|&nbsp; '
                '<span style="display:inline-block;width:10px;height:10px;border-radius:2px;background:#f39c12;margin-right:5px;"></span>Деградация (на резерве) &nbsp;|&nbsp; '
                '<span style="display:inline-block;width:10px;height:10px;border-radius:2px;background:#e74c3c;margin-right:5px;"></span>Отказ'
                '</div>',
                unsafe_allow_html=True,
            )
            html_graph = _render_pyvis_graph(model, sim)
            st.iframe(html_graph, height=490)

        st.divider()
        _render_graph_editor(model, risk_analysis, rules)

    with tab_criteria:
        sim = simulate_failure(model, valid_failed, rules)
        cat_res = evaluate_categorization(sim.aggregated_impacts, rules)

        st.subheader("Сводный результат категорирования")
        c_cur, c_worst = st.columns(2)
        with c_cur:
            st.info(
                f"**По текущему выбранному сценарию:** {cat_res.final_category_label}\n\n"
                f"Отказ активов: {', '.join(model.get_node_name(a) for a in sim.failed_assets) or 'не выбраны'}"
            )
        with c_worst:
            worst_cat = risk_analysis.worst_case_all_assets_cat
            st.warning(
                f"**Абсолютный наихудший сценарий (отказ всех активов):** {worst_cat.final_category_label}\n\n"
                f"Максимальный простой (RTO): {risk_analysis.worst_case_all_assets_sim.max_recovery_hours} ч."
            )

        if cat_res.determining_criteria:
            st.success(
                "**Определяющие показатели:** "
                + "; ".join(f"{c.code} «{c.name}» ({c.value} {c.unit})" for c in cat_res.determining_criteria)
            )

        df_crit = pd.DataFrame(
            [
                {
                    "Код": ev.code,
                    "Группа критериев": ev.group,
                    "Показатель значимости": ev.name,
                    "Значение": ev.value,
                    "Ед. изм.": ev.unit,
                    "Категория": ev.category_label,
                    "Обоснование / Порог": ev.threshold_info,
                }
                for ev in cat_res.evaluations
            ]
        )
        st.dataframe(df_crit, width="stretch", hide_index=True)

    with tab_spof:
        st.subheader("Автоматический поиск единых точек отказа (SPOF)")
        st.write(
            "Алгоритм поочередно моделирует единичный выход из строя каждого ИТ/ОТ-актива "
            "и определяет узлы, отсутствие резервирования на которых приводит к остановке процессов и высокой категории."
        )
        m_spof1, m_spof2 = st.columns(2)
        m_spof1.metric("Выявлено единых точек отказа (SPOF)", len(risk_analysis.spof_assets))
        worst_single_label = (
            risk_analysis.worst_single_asset.resulting_category_label
            if risk_analysis.worst_single_asset
            else "Нет данных"
        )
        m_spof2.metric("Наихудший исход при одиночном сбое", worst_single_label)

        df_spof = pd.DataFrame(
            [
                {
                    "Актив": r.asset_name,
                    "SPOF": "Да" if r.is_spof else "Нет (резерв)",
                    "Остановлено процессов": r.failed_processes_count,
                    "Процессы": ", ".join(r.failed_process_names) or "—",
                    "Категория сбоя": r.resulting_category_label,
                    "Макс. риск после резерва (What-if)": r.what_if_category_label,
                }
                for r in risk_analysis.asset_reports
            ]
        )
        st.dataframe(df_spof, width="stretch", hide_index=True)

        st.subheader("Аналитические рекомендации по результатам моделирования")
        for r in risk_analysis.asset_reports:
            if r.is_spof:
                st.warning(f"**{r.asset_name}** ({r.resulting_category_label}): {r.recommendation}")
            else:
                st.success(f"**{r.asset_name}**: {r.recommendation}")

    with tab_reports:
        st.subheader("Генерация официальных документов ФСТЭК (.docx)")
        st.write(
            "Документы формируются по текущим сведениям об объекте, актуальной топологии графа и сценарию моделирования "
            "(по умолчанию для официального отчета выбирается наихудший сценарий)."
        )
        use_worst = st.checkbox("Использовать наихудший сценарий (отказ всех активов)", value=True)
        if use_worst:
            doc_sim = risk_analysis.worst_case_all_assets_sim
            doc_cat = risk_analysis.worst_case_all_assets_cat
        else:
            doc_sim = simulate_failure(model, valid_failed, rules)
            doc_cat = evaluate_categorization(doc_sim.aggregated_impacts, rules)

        st.info(
            f"**В отчет будет включена итоговая категория:** {doc_cat.final_category_label} | "
            f"**Выявлено SPOF:** {len(risk_analysis.spof_assets)}"
        )

        act_bytes = generate_categorization_act(model, doc_sim, doc_cat, risk_analysis)
        f236_bytes = generate_fstec_236_form(model, doc_sim, doc_cat)

        col_d1, col_d2 = st.columns(2)
        col_d1.download_button(
            "Скачать Акт категорирования объекта КИИ (.docx)",
            data=act_bytes,
            file_name="Акт_категорирования_КИИ.docx",
            mime="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            width="stretch",
        )
        col_d2.download_button(
            "Скачать Сведения по Приказу ФСТЭК № 236 (.docx)",
            data=f236_bytes,
            file_name="Сведения_ФСТЭК_236.docx",
            mime="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            width="stretch",
        )


if __name__ == "__main__":
    main()
