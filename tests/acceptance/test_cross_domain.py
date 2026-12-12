from fastapi.testclient import TestClient
import pytest

from tradegraph.api import create_app
from tradegraph.optimization import MultiFtaOptimizer


@pytest.fixture(scope="module")
def client(compiled, classpath, tmp_path_factory):
    app = create_app(
        MultiFtaOptimizer(compiled, classpath),
        case_db_path=tmp_path_factory.mktemp("workbench") / "cases.sqlite3",
        fuseki_url="",
        sync_kb_on_startup=False,
    )
    with TestClient(app) as client:
        yield client


@pytest.fixture(scope="module")
def presets(client, compiled):
    response = client.get("/api/v1/catalog")
    assert response.status_code == 200, response.text
    catalog = response.json()
    assert catalog["kb_sha256"] == compiled.snapshot.sha256
    assert catalog["engine_profile_id"] == compiled.snapshot.engine_profile_id
    return {
        item["id"]: item["payload"]
        for group in ("hs_classifier_presets", "regime_presets", "temporary_import_presets")
        for item in catalog[group]
    }


def post(client, endpoint, payload):
    response = client.post(f"/api/v1/{endpoint}", json=payload)
    assert response.status_code == 200, response.text
    return response.json()


def test_pump_origin_at_threshold_still_requires_proof_for_preference(client, cases):
    case = cases["pump-rvc-boundary"]
    shipment = {
        "hs_code": "8413.70.11", "dispatch_country": "TH", "as_of_date": "2025-09-15",
        "materials": [{"hs_code": "8413.70.11", "non_originating": True}],
        "rvc_percent": case["rvc"],
    }
    pending = post(client, "assess/atiga", shipment)
    assert pending["origin_status"] == "SATISFIED"
    assert pending["origin_evidence_status"] == "UNDETERMINED"
    assert pending["eligibility"] == "ELIGIBLE_PENDING_DOCS"

    result = post(client, "optimize", {
        **shipment, "agreements": ["atiga"], "provided_origin_docs": ["atigaFormD"], "include_explain": True,
    })
    scheme, = result["schemes"]
    assert scheme["agreement"] == "atiga"
    assert scheme["eligibility"] == "ELIGIBLE"
    # The shipment API supplies origin documents, not the importer role evidence in the RDF case.
    for key in ("atiga-rvc", "atiga-ctsh", "atiga-consignment", "atiga-origin-evidence"):
        assert scheme["policy_statuses"][key] == case["expected"][key]
    proof = next(e for e in scheme["explanations"] if e["policy_id"] == "atiga-rvc")
    assert proof["reaches_asserted_facts"]
    assert "psr-row-2042" in {c["clause_id"] for c in proof["source_citations"]}


@pytest.mark.parametrize(("preset", "case_id", "suitability", "overall"), [
    ("temp-exhibition-plan-needed", "exhibition-permit-and-guarantee", "RECOMMENDED", "ACTION_REQUIRED"),
    ("temp-consumable-fail", "exhibition-consumable", "INELIGIBLE", "INELIGIBLE"),
])
def test_exhibition_regime_and_document_assessment(
    client, compiled, presets, cases, preset, case_id, suitability, overall,
):
    shipment = presets[preset]
    common = ("hs_code", "as_of_date", "identifiable_for_reexport", "consumed_in_use", "essential_change_in_use")
    advice = post(client, "regimes/recommend", {
        **presets["regime-pump-exhibition-temp"], **{key: shipment[key] for key in common},
    })
    regime = next(r for r in advice["regimes"] if r["regime_code"] == "temporary-import")
    assert regime["suitability"] == suitability
    assert regime["target_task_mode"] == "temp_import"
    assert "pmk178-article-2" in {c["clause_id"] for c in regime["citations"]}

    result = post(client, "temporary-import/evaluate", shipment)
    assert result["kb_sha256"] == compiled.snapshot.sha256
    assert result["coverage_status"] == "PARTIAL"
    assert result["overall_status"] == overall
    policies = {p["policy_id"]: p for p in result["policies"]}
    case = cases[case_id]
    assert {key: policies[key]["status"] for key in case["expected"]} == case["expected"]
    assert set(case["source_clauses"]) <= {
        c["clause_id"] for key in case["expected"] for c in policies[key]["citations"] if c["source_record_id"]
    }
    if overall == "ACTION_REQUIRED":
        # Planning a draft must not satisfy either outstanding obligation.
        assert policies["temporary-reexport-notice"]["status"] == "UNDETERMINED"
        assert policies["temporary-reexport-realization"]["status"] == "UNDETERMINED"
        assert [step["action_id"] for step in result["plan_steps"]] == [
            "prepare-reexport-notice", "prepare-reexport-checklist",
        ]
        proof = next(e for e in result["explanations"] if e["policy_id"] == "temporary-import-permit")
        assert proof["reaches_asserted_facts"]
        assert "pmk106-permit" in {c["clause_id"] for c in proof["source_citations"]}


def test_outside_review_window_does_not_issue_a_decision_or_plan(client, presets):
    shipment = {**presets["temp-outside-coverage"], "include_plan": True}
    result = post(client, "temporary-import/evaluate", shipment)
    assert result["coverage_status"] == result["overall_status"] == "OUT_OF_COVERAGE"
    assert result["policies"] == result["plan_steps"] == result["explanations"] == []


def test_classified_prohibition_blocks_regimes_temporary_import_and_sourcing(client, presets):
    query = presets["hs-secondhand-prohibited"]
    candidate = post(client, "hs-classifier/classify", query)["candidates"][0]
    assert candidate["hs_code"] == "6309.00.00"
    assert candidate["compliance_preview"]["import_prohibited"] is True
    goods = {"hs_code": candidate["hs_code"], "as_of_date": query["as_of_date"]}
    advice = post(client, "regimes/recommend", {**presets["regime-prohibited-hard-block"], **goods})
    assert advice["recommended_regime"] == "PROHIBITED"
    assert {r["suitability"] for r in advice["regimes"]} == {"INELIGIBLE"}

    assessment = post(client, "temporary-import/evaluate", {
        **goods, "dispatch_country": "TH", "permit_end_date": "2026-07-15", "include_plan": True,
    })
    assert assessment["overall_status"] == "PROHIBITED"
    assert assessment["policies"] == assessment["plan_steps"] == []
    clause = "staged-lartas-id-lartas-larangan-63090000"
    assert clause in {c["clause_id"] for c in advice["lartas_citations"]}
    assert clause in {c["clause_id"] for c in assessment["citations"]}
    sourcing = post(client, "counterfactual/optimize", {
        **goods, "direction": "import", "partner_country": "TH", "rvc_percent": "100.00",
    })
    assert sourcing["blocked"] is True
    assert sourcing["baseline"]["lartas_status"] == "PROHIBITED"
    assert sourcing["counterfactuals"] == []
