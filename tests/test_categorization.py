"""Автотесты для проверки графовой модели, каскадных отказов, ПП РФ № 127 и генератора отчетов."""

import time
from pathlib import Path

import pytest

from core.criteria_evaluator import evaluate_categorization, evaluate_criterion, load_criteria_rules
from core.graph_model import InfrastructureModel
from core.simulator import simulate_failure
from core.spof_analyzer import analyze_infrastructure_risks
from reports.docx_generator import generate_categorization_act, generate_fstec_236_form

BASE_DIR = Path(__file__).resolve().parent.parent
RULES = load_criteria_rules(BASE_DIR / "data" / "criteria_rules.json")
HOSPITAL_PATH = BASE_DIR / "data" / "hospital_infrastructure.json"
SUBSTATION_PATH = BASE_DIR / "data" / "substation_asutp.json"
PORTAL_PATH = BASE_DIR / "data" / "corporate_portal.json"


def test_redundancy_and_degradation():
    """Падение одного узла в кластере AND не роняет сервис и процесс."""
    model = InfrastructureModel.from_json_file(HOSPITAL_PATH)
    sim = simulate_failure(model, ["srv_mis_1"], RULES)

    assert sim.node_states["cl_mis"] == "DEGRADED"
    assert sim.node_states["svc_mis"] == "DEGRADED"
    assert sim.failed_processes == []

    cat = evaluate_categorization(sim.aggregated_impacts, RULES)
    assert cat.final_category is None


def test_cluster_complete_failure():
    """Падение обоих узлов кластера AND приводит к отказу сервиса и процесса."""
    model = InfrastructureModel.from_json_file(HOSPITAL_PATH)
    sim = simulate_failure(model, ["srv_mis_1", "srv_mis_2"], RULES)

    assert sim.node_states["cl_mis"] == "FAILED"
    assert "proc_treatment" in sim.failed_processes
    assert "proc_booking" in sim.failed_processes
    assert "proc_reanim" not in sim.failed_processes

    cat = evaluate_categorization(sim.aggregated_impacts, RULES)
    # life_health_people = 120 -> II категория; org_income_loss_pct = 13.5 -> II категория
    assert cat.final_category == 2


def test_spof_detection_and_cat1():
    """Коммутатор ядра ЛВС является SPOF, приводящей к I категории значимости."""
    model = InfrastructureModel.from_json_file(HOSPITAL_PATH)
    risk = analyze_infrastructure_risks(model, RULES)

    spof_ids = {r.asset_id for r in risk.spof_assets}
    assert "sw_core" in spof_ids
    assert "plc_oxygen" in spof_ids
    assert "srv_mis_1" not in spof_ids

    sw_report = next(r for r in risk.asset_reports if r.asset_id == "sw_core")
    assert sw_report.resulting_category == 1


def test_non_categorized_object():
    """Административная система без существенного ущерба не получает категорию."""
    model = InfrastructureModel.from_json_file(PORTAL_PATH)
    risk = analyze_infrastructure_risks(model, RULES)
    assert risk.worst_case_all_assets_cat.final_category is None


def test_docx_generation():
    """Генераторы Word создают непустые валидные .docx байтовые потоки."""
    model = InfrastructureModel.from_json_file(HOSPITAL_PATH)
    risk = analyze_infrastructure_risks(model, RULES)

    act_bytes = generate_categorization_act(
        model,
        risk.worst_case_all_assets_sim,
        risk.worst_case_all_assets_cat,
        risk,
    )
    f236_bytes = generate_fstec_236_form(
        model,
        risk.worst_case_all_assets_sim,
        risk.worst_case_all_assets_cat,
    )
    # ZIP/DOCX сигнатура PK
    assert act_bytes.startswith(b"PK") and len(act_bytes) > 5000
    assert f236_bytes.startswith(b"PK") and len(f236_bytes) > 5000


def test_update_node_and_redundancy_cluster():
    """Редактирование узла и резервирование N+1 снимают SPOF с коммутатора ядра."""
    model = InfrastructureModel.from_json_file(HOSPITAL_PATH)

    # Изначально sw_core является SPOF I категории
    risk_before = analyze_infrastructure_risks(model, RULES)
    assert any(r.asset_id == "sw_core" for r in risk_before.spof_assets)

    # Применяем быстрое резервирование N+1 к sw_core
    backup_id, cluster_id = model.add_redundancy_cluster("sw_core")
    risk_after = analyze_infrastructure_risks(model, RULES)

    assert not any(r.asset_id == "sw_core" for r in risk_after.spof_assets)
    assert not any(r.asset_id == backup_id for r in risk_after.spof_assets)

    # При падении одного sw_core кластер деградирует, процессы не падают
    sim_one = simulate_failure(model, ["sw_core"], RULES)
    assert sim_one.node_states[cluster_id] == "DEGRADED"
    assert sim_one.failed_processes == []

    # Если переключить логику кластера обратно в OR через update_node, отказ снова роняет процессы
    model.update_node(
        node_id=cluster_id,
        name="Кластер (режим OR)",
        layer="service",
        dependency_mode="OR",
    )
    sim_or = simulate_failure(model, ["sw_core"], RULES)
    assert "proc_reanim" in sim_or.failed_processes


def test_pyvis_tooltip_has_no_raw_html_tags():
    """Подсказки в Pyvis не содержат сырых HTML-тегов вроде <b> и <br>."""
    from app import _render_pyvis_graph

    model = InfrastructureModel.from_json_file(HOSPITAL_PATH)
    sim = simulate_failure(model, ["sw_core"], RULES)
    html = _render_pyvis_graph(model, sim)

    assert "div.vis-tooltip" in html
    assert "<b>Коммутатор ядра ЛВС</b>" not in html
    assert "<br>ID: sw_core" not in html


def test_analytical_what_if_recommendations():
    """Рекомендации содержат критерии ПП № 127, эффект what-if и уровень доверия ФСТЭК № 239."""
    model = InfrastructureModel.from_json_file(HOSPITAL_PATH)
    risk = analyze_infrastructure_risks(model, RULES)

    sw_rep = next(r for r in risk.asset_reports if r.asset_id == "sw_core")
    assert "П. 1" in sw_rep.recommendation
    assert "What-if" in sw_rep.recommendation
    assert "УД 4" in sw_rep.recommendation
    assert "ПЛК кислородной станции" in sw_rep.recommendation

    # Если зарезервировать оба критических SPOF (sw_core и plc_oxygen), максимальная категория одиночного сбоя падает до III (из-за fw_edge)
    model.add_redundancy_cluster("sw_core")
    risk_mid = analyze_infrastructure_risks(model, RULES)
    plc_rep = next(r for r in risk_mid.asset_reports if r.asset_id == "plc_oxygen")
    assert plc_rep.what_if_category == 3
    assert "снизит максимальную категорию одиночного сбоя" in plc_rep.recommendation


def test_substation_asutp_preset():
    """Проверка сценария АСУ ТП подстанции: II и III кат. при одиночном сбое и I кат. в худшем сценарии."""
    model = InfrastructureModel.from_json_file(SUBSTATION_PATH)
    risk = analyze_infrastructure_risks(model, RULES)

    # Кластеры SCADA и кольца МЭК 61850 защищены от одиночных отказов
    spof_ids = {r.asset_id for r in risk.spof_assets}
    assert spof_ids == {"gateway_tele", "plc_cooling", "arm_operator"}

    gw_rep = next(r for r in risk.asset_reports if r.asset_id == "gateway_tele")
    arm_rep = next(r for r in risk.asset_reports if r.asset_id == "arm_operator")
    assert gw_rep.resulting_category == 2
    assert arm_rep.resulting_category == 3

    # Суммарный экономический ущерб при полном отказе: 12.5 + 11.0 + 3.0 = 26.5% (> 20% -> I категория)
    assert risk.worst_case_all_assets_cat.final_category == 1
    assert risk.worst_case_all_assets_sim.aggregated_impacts["org_income_loss_pct"] == 26.5


def test_threshold_quorum_mode():
    """Кворумный порог THRESHOLD (2 из 3): 1 сбой -> DEGRADED, 2 сбоя -> FAILED."""
    model = InfrastructureModel.from_json_file(SUBSTATION_PATH)

    # Отказ 1 из 3 серверов SCADA (порог=2): кластер деградирует, процессы не падают
    sim_one = simulate_failure(model, ["scada_1"], RULES)
    assert sim_one.node_states["cl_scada"] == "DEGRADED"
    assert sim_one.failed_processes == []

    # Отказ 2 из 3 серверов SCADA: достигнут порог 2, кластер и зависимые процессы падают
    sim_two = simulate_failure(model, ["scada_1", "scada_2"], RULES)
    assert sim_two.node_states["cl_scada"] == "FAILED"
    assert "proc_power_supply" in sim_two.failed_processes
    assert "proc_dispatch_log" in sim_two.failed_processes


def test_recovery_hours_drives_downtime_and_hourly_damage():
    """Изменение recovery_hours (RTO) динамически меняет простой госуслуг и почасовой ущерб."""
    # 1. Временной критерий gov_service_downtime_hours в больнице
    hosp = InfrastructureModel.from_json_file(HOSPITAL_PATH)
    hosp.graph.nodes["fw_edge"]["recovery_hours"] = 2.0
    sim_fast = simulate_failure(hosp, ["fw_edge"], RULES)
    assert sim_fast.aggregated_impacts["gov_service_downtime_hours"] == 2.0
    assert evaluate_categorization(sim_fast.aggregated_impacts, RULES).final_category == 3  # из-за org_income_loss_pct=1.5

    hosp.graph.nodes["fw_edge"]["recovery_hours"] = 25.0
    sim_slow = simulate_failure(hosp, ["fw_edge"], RULES)
    assert sim_slow.aggregated_impacts["gov_service_downtime_hours"] == 25.0
    assert evaluate_categorization(sim_slow.aggregated_impacts, RULES).final_category == 1

    # 2. Почасовой ущерб org_income_loss_pct (1%/ч) в подстанции
    sub = InfrastructureModel.from_json_file(SUBSTATION_PATH)
    sub.graph.nodes["arm_operator"]["recovery_hours"] = 15.0
    sim_hourly = simulate_failure(sub, ["arm_operator"], RULES)
    assert sim_hourly.aggregated_impacts["org_income_loss_pct"] == 15.0
    assert evaluate_categorization(sim_hourly.aggregated_impacts, RULES).final_category == 2


def test_degraded_branch_does_not_pollute_rto():
    """Одиночный узел в живом кластере (DEGRADED) не завышает RTO упавшего процесса."""
    hosp = InfrastructureModel.from_json_file(HOSPITAL_PATH)
    hosp.graph.nodes["srv_mis_1"]["recovery_hours"] = 100.0
    # srv_mis_1 поглощен кластером cl_mis (DEGRADED), реальная причина падения proc_booking — fw_edge (5 ч.)
    sim = simulate_failure(hosp, ["srv_mis_1", "fw_edge"], RULES)
    assert sim.node_states["cl_mis"] == "DEGRADED"
    assert sim.process_recovery_hours["proc_booking"] == 5.0


@pytest.mark.parametrize(
    "criterion_id,val,expected_cat",
    [
        # П. 1: Ущерб жизни и здоровью (чел.) -> [1;50], (50;500], >500
        ("life_health_people", 0, None),
        ("life_health_people", 1, 3),
        ("life_health_people", 50, 3),
        ("life_health_people", 51, 2),
        ("life_health_people", 500, 2),
        ("life_health_people", 501, 1),
        # П. 4: Абоненты связи (тыс. чел.) -> [50;1000), [1000;5000), >=5000
        ("telecom_subscribers_k", 49.9, None),
        ("telecom_subscribers_k", 50.0, 3),
        ("telecom_subscribers_k", 999.9, 3),
        ("telecom_subscribers_k", 1000.0, 2),
        ("telecom_subscribers_k", 4999.9, 2),
        ("telecom_subscribers_k", 5000.0, 1),
        # П. 5: Недоступность госуслуги (ч.) -> [4;12), [12;24), >=24
        ("gov_service_downtime_hours", 3.9, None),
        ("gov_service_downtime_hours", 4.0, 3),
        ("gov_service_downtime_hours", 11.9, 3),
        ("gov_service_downtime_hours", 12.0, 2),
        ("gov_service_downtime_hours", 23.9, 2),
        ("gov_service_downtime_hours", 24.0, 1),
        # П. 8: Снижение годового дохода (%) -> [1;10], (10;20], >20
        ("org_income_loss_pct", 0.99, None),
        ("org_income_loss_pct", 1.0, 3),
        ("org_income_loss_pct", 10.0, 3),
        ("org_income_loss_pct", 10.01, 2),
        ("org_income_loss_pct", 20.0, 2),
        ("org_income_loss_pct", 20.01, 1),
        # П. 9: Ущерб бюджету (%) -> [0.001;0.05], (0.05;0.1], >0.1
        ("budget_loss_pct", 0.0009, None),
        ("budget_loss_pct", 0.001, 3),
        ("budget_loss_pct", 0.05, 3),
        ("budget_loss_pct", 0.0501, 2),
        ("budget_loss_pct", 0.1, 2),
        ("budget_loss_pct", 0.1001, 1),
        # П. 11: Экология (уровень 1-3)
        ("eco_zone_level", 0, None),
        ("eco_zone_level", 1, 3),
        ("eco_zone_level", 2, 2),
        ("eco_zone_level", 3, 1),
    ],
)
def test_pp127_exact_boundaries(criterion_id, val, expected_cat):
    """Граничная проверка пороговых интервалов ПП РФ № 127 (включительно / строго)."""
    rule = next(r for r in RULES["criteria"] if r["id"] == criterion_id)
    cat, _ = evaluate_criterion(rule, val)
    assert cat == expected_cat


def _build_synthetic_graph(num_groups: int) -> InfrastructureModel:
    """Генерирует синтетический DAG размером 6 * num_groups узлов (активы, AND/THRESHOLD/OR сервисы, процессы)."""
    model = InfrastructureModel(organization="Синтетический стенд", object_name=f"Стенд x{num_groups}")
    for g in range(num_groups):
        a1, a2, a3 = f"a_{g}_1", f"a_{g}_2", f"a_{g}_3"
        s_thr = f"s_thr_{g}"
        s_or = f"s_or_{g}"
        proc = f"p_{g}"
        model.add_node(a1, f"Актив {g}.1", "asset", recovery_hours=4.0)
        model.add_node(a2, f"Актив {g}.2", "asset", recovery_hours=6.0)
        model.add_node(a3, f"Актив {g}.3", "asset", recovery_hours=8.0)
        model.add_node(s_thr, f"Кворум {g}", "service", dependency_mode="THRESHOLD", failure_threshold=2)
        model.add_node(s_or, f"Шлюз {g}", "service", dependency_mode="OR")
        model.add_node(
            proc,
            f"Процесс {g}",
            "process",
            impacts={"org_income_loss_pct": 1.5, "life_health_people": 15},
        )
        model.add_edge(a1, s_thr)
        model.add_edge(a2, s_thr)
        model.add_edge(a3, s_or)
        model.add_edge(s_thr, proc)
        model.add_edge(s_or, proc)
    return model


def test_scalability_benchmark():
    """Нагрузочный тест: расчет графа и полный SPOF-анализ на 30, 150 и 300 узлах."""
    timings = {}
    for num_groups in (5, 25, 50):  # 30, 150, 300 узлов
        model = _build_synthetic_graph(num_groups)
        node_count = model.graph.number_of_nodes()

        t0 = time.perf_counter()
        risk = analyze_infrastructure_risks(model, RULES)
        elapsed = time.perf_counter() - t0

        timings[node_count] = elapsed
        assert len(risk.spof_assets) == num_groups  # каждый a_{g}_3 является SPOF
        assert elapsed < 3.0, f"Слишком долго для {node_count} узлов: {elapsed:.3f}s"

    print(
        "Benchmark timings:",
        ", ".join(f"{n} nodes -> {t*1000:.1f} ms" for n, t in timings.items()),
    )



