from fastapi.testclient import TestClient
import pytest

from tradegraph.api import create_app
from tradegraph.kb.loader import compile_kb
from tradegraph.optimization import MultiFtaOptimizer
from tradegraph.optimization.atiga_worksheet import screen_atiga_costs
from tradegraph.api.schemas import AtigaWorksheetRequest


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


@pytest.fixture(scope="module")
def worksheets(client):
    return {p["id"]: p["payload"] for p in client.get("/api/v1/catalog").json()["worksheet_presets"]}


def test_worksheet_keeps_combined_criteria_and_de_minimis_separate(client, worksheets, compiled):
    payload = worksheets["dishwasher-combined"]
    result = post(client, "roo/worksheet", payload)
    assert result["kb_sha256"] == compiled.snapshot.sha256
    assert result["rvc_percent"] == "35" and result["vnm"] == "6500"
    assert {"atiga-valuation", "atiga-article-29", "atiga-article-33", "staged-psr-atiga-psr22-row-2098"} <= {
        c["clause_id"] for c in result["citations"]
    }
    rvc, heading, combined = result["alternatives"]
    assert rvc["checks"][0]["margin"] == "-500"
    assert heading["checks"][0]["failed_rows"] == [1, 2]
    assert heading["status"] == "OVER_LIMIT"
    assert combined["status"] == "WITHIN_LIMIT"
    checks = {c["kind"]: c for c in combined["checks"]}
    assert checks["RVC"]["margin"] == checks["CTSH"]["margin"] == "0"
    assert checks["CTSH"]["failed_rows"] == [1]
    assert checks["CTSH"]["share_percent"] == "10"
    assert "eligibility" not in result

    # Shift one cent between headings without changing RVC.
    items = [dict(m, value=v) for m, v in zip(payload["materials"], ("1000.01", "5499.99"))]
    changed = post(client, "roo/worksheet", dict(payload, materials=items))
    assert changed["rvc_percent"] == result["rvc_percent"]
    assert changed["alternatives"][-1]["status"] == "OVER_LIMIT"


def test_worksheet_recosting_and_precision(client, worksheets):
    payload = worksheets["pump-over-limit"]
    result = post(client, "roo/worksheet", payload)
    assert [a["checks"][0]["margin"] for a in result["alternatives"]] == ["-200", "-200"]
    first, second = payload["materials"]
    for cost, expected in [("1000.01", "OVER_LIMIT"), ("1000", "WITHIN_LIMIT")]:
        result = post(client, "roo/worksheet", dict(payload, materials=[dict(first, value=cost), second]))
        assert [a["status"] for a in result["alternatives"]] == [expected, expected]
    recurring = post(client, "roo/worksheet", dict(payload, fob="3", materials=[dict(first, value="1")]))
    assert recurring["rvc_percent"].startswith("66.666")
    assert recurring["alternatives"][0]["checks"][0]["margin"] == "0.8"
    battery = post(client, "roo/worksheet", dict(payload, hs_code="85076033", materials=[]))
    assert battery["rvc_percent"] == "100"
    assert [a["checks"][0]["kind"] for a in battery["alternatives"]] == ["RVC"]


def test_worksheet_scope_and_invalid_costs(client, worksheets):
    payload = worksheets["pump-over-limit"]
    for change in ({"partner_country": "CN"}, {"as_of_date": "2027-01-01"}, {"hs_code": "99999999"}):
        result = post(client, "roo/worksheet", {**payload, **change})
        assert result["status"] == "OUT_OF_COVERAGE" and result["alternatives"] == []
    pending = post(client, "roo/worksheet", dict(payload, valuation_closed=False, materials=[]))
    assert pending["status"] == "UNDETERMINED" and pending["rvc_percent"] is None
    assert pending["alternatives"] == []
    for change in ({"fob": "0"}, {"fob": "1"}, {"materials": [{"hs_code": "841370", "value": "-1"}]},
                   {"materials": [{"hs_code": "841370", "value": "10", "currency": "THB"}]}):
        assert client.post("/api/v1/roo/worksheet", json={**payload, **change}).status_code == 422


def test_worksheet_is_pinned_to_psr_snapshot(worksheets, compiled, classpath, tmp_path):
    inputs = AtigaWorksheetRequest(**worksheets["dishwasher-combined"]).model_dump()
    path = tmp_path / "different-psr.ttl"
    path.write_bytes(compiled.source_bytes.replace(b":minimumRvcPercent 35.0 .", b":minimumRvcPercent 36.0 ."))
    changed = compile_kb(path, compiled.snapshot.engine_profile_id)
    for kb, margin in ((compiled, "0"), (changed, "-100"), (compiled, "0")):
        result = screen_atiga_costs(MultiFtaOptimizer(kb, classpath), **inputs)
        assert result["kb_sha256"] == kb.snapshot.sha256
        combined = result["alternatives"][-1]["checks"]
        assert next(test["margin"] for test in combined if test["kind"] == "RVC") == margin


def test_worksheet_handoff_to_roo_preserves_precision_and_six_digit_materials(client, worksheets):
    # Dishwasher combined path (RVC35 + CTSH with 10% De Minimis) hands off to RoO with both KB and HS6 materials.
    payload = worksheets["dishwasher-combined"]
    sheet = post(client, "roo/worksheet", payload)
    combined = sheet["alternatives"][-1]
    ctsh = next(c for c in combined["checks"] if c["kind"] == "CTSH")
    roo = post(client, "roo/diagnose", {
        "direction": "import",
        "hs_code": sheet["hs_code"],
        "partner_country": sheet["partner_country"],
        "as_of_date": sheet["as_of_date"],
        "rvc_percent": sheet["rvc_percent"],
        "de_minimis_fob": [sheet["fob"], ctsh["failed_value"]],
        "materials": [
            {"hs_code": "8422.11.00", "non_originating": True},
            {"hs_code": "8422.90", "non_originating": True},
        ],
        "agreements": ["atiga"],
        "include_explain": True,
    })
    atiga, = roo["schemes"]
    assert atiga["origin_status"] == "SATISFIED"
    assert atiga["eligibility"] == "ELIGIBLE_PENDING_DOCS"
    assert atiga["policy_statuses"]["atiga-psr-rvc"] == "SATISFIED"
    assert atiga["policy_statuses"]["atiga-psr-de-minimis"] == "SATISFIED"
    assert atiga["policy_statuses"]["atiga-psr-overall"] == "SATISFIED"

    # A 1-cent over-limit RVC (39.9999%) must never round up to 40.00% in RoO reasoning.
    pump = worksheets["pump-over-limit"]
    first, second = pump["materials"]
    near_miss = post(client, "roo/worksheet", dict(pump, materials=[dict(first, value="1000.01"), second]))
    assert near_miss["rvc_percent"] == "39.9999"
    assert [a["status"] for a in near_miss["alternatives"]] == ["OVER_LIMIT", "OVER_LIMIT"]
    roo_fail = post(client, "roo/diagnose", {
        "direction": "import",
        "hs_code": near_miss["hs_code"],
        "partner_country": near_miss["partner_country"],
        "as_of_date": near_miss["as_of_date"],
        "rvc_percent": near_miss["rvc_percent"],
        "de_minimis_fob": [near_miss["fob"], near_miss["alternatives"][-1]["checks"][0]["failed_value"]],
        "materials": [{"hs_code": m["hs_code"], "non_originating": True} for m in pump["materials"]],
        "agreements": ["atiga"],
        "include_explain": False,
    })
    atiga_fail, = roo_fail["schemes"]
    assert atiga_fail["origin_status"] == "NOT_SATISFIED"
    assert atiga_fail["eligibility"] == "INELIGIBLE"


def test_multi_fta_worksheet_weight_de_minimis_and_ijepa(client, worksheets, compiled):
    # 1. RCEP textile Chapter 61 (6101.20.00): fails 10% FOB De Minimis (15%), rescued by exact 10% weight De Minimis.
    rcep_payload = worksheets["rcep-textile-weight"]
    rcep_res = post(client, "roo/worksheet", rcep_payload)
    assert rcep_res["agreement"] == "rcep"
    assert rcep_res["kb_sha256"] == compiled.snapshot.sha256
    assert rcep_res["status"] == "CALCULATED"
    assert rcep_res["rvc_percent"] == "55"
    assert "eligibility" not in rcep_res
    cc_alt = rcep_res["alternatives"][0]
    assert cc_alt["status"] == "WITHIN_LIMIT"
    cc_check = cc_alt["checks"][0]
    assert cc_check["kind"] == "CC"
    assert cc_check["share_percent"] == "15"
    assert cc_check["weight_maximum"] == "10"
    assert cc_check["weight_limit"] == "10"
    assert cc_check["weight_share_percent"] == "9.5"
    assert cc_check["weight_margin"] == "0.5"
    assert cc_check["weight_status"] == "WITHIN_LIMIT"
    assert cc_check["satisfied_basis"] == "weight"

    # Exact 10% weight boundary (10 kg) stays WITHIN_LIMIT; crossing by 1 gram (10.001 kg) flips to OVER_LIMIT.
    exact_mats = [dict(rcep_payload["materials"][0], weight_kg="10"), rcep_payload["materials"][1]]
    rcep_exact = post(client, "roo/worksheet", dict(rcep_payload, materials=exact_mats))
    assert rcep_exact["alternatives"][0]["status"] == "WITHIN_LIMIT"
    assert rcep_exact["alternatives"][0]["checks"][0]["weight_margin"] == "0"
    over_mats = [dict(rcep_payload["materials"][0], weight_kg="10.001"), rcep_payload["materials"][1]]
    rcep_over = post(client, "roo/worksheet", dict(rcep_payload, materials=over_mats))
    assert rcep_over["alternatives"][0]["status"] == "OVER_LIMIT"
    assert rcep_over["alternatives"][0]["checks"][0]["weight_status"] == "OVER_LIMIT"
    assert rcep_over["alternatives"][0]["checks"][0]["weight_margin"] == "-0.001"

    # Hand off textile worksheet with weight De Minimis to RoO diagnose -> RCEP origin satisfied via weight tolerance.
    roo_rcep = post(client, "roo/diagnose", {
        "direction": "import",
        "hs_code": rcep_res["hs_code"],
        "partner_country": rcep_res["partner_country"],
        "as_of_date": rcep_res["as_of_date"],
        "rvc_percent": rcep_res["rvc_percent"],
        "de_minimis_fob": [rcep_res["fob"], cc_check["failed_value"]],
        "de_minimis_weight": [rcep_res["total_weight_kg"], cc_check["failed_weight"]],
        "materials": [{"hs_code": m["hs_code"], "non_originating": True} for m in rcep_payload["materials"]],
        "agreements": ["rcep"],
        "include_explain": False,
    })
    rcep_scheme, = roo_rcep["schemes"]
    assert rcep_scheme["origin_status"] == "SATISFIED"
    assert rcep_scheme["eligibility"] == "ELIGIBLE_PENDING_DOCS"

    # 2. IJEPA copper (7405.00.00, JP -> ID): QVC 43.5% within 40% ceiling and CTSH clean.
    ijepa_res = post(client, "roo/worksheet", worksheets["ijepa-copper-qvc"])
    assert ijepa_res["agreement"] == "ijepa"
    assert ijepa_res["status"] == "CALCULATED"
    assert ijepa_res["rvc_percent"] == "43.5"
    assert all(alt["status"] == "WITHIN_LIMIT" for alt in ijepa_res["alternatives"])
    assert "eligibility" not in ijepa_res


def test_evidence_conflict_audit_cq10(client, compiled):
    audit_presets = {
        p["id"]: p["payload"]
        for p in client.get("/api/v1/catalog").json()["evidence_audit_presets"]
    }

    # 1. Conflicting RVC claims between verified worksheets -> CONFLICT_DETECTED.
    conflict = post(client, "evidence/audit", audit_presets["rvc-conflict"])
    assert conflict["kb_sha256"] == compiled.snapshot.sha256
    assert conflict["overall_status"] == "CONFLICT_DETECTED"
    assert conflict["shacl_conforms"] is True
    assert conflict["owl_consistency"] == "CONSISTENT"
    assert any(f["kind"] == "CONFLICTING_RVC_VALUES" for f in conflict["contradictions"])
    assert len(conflict["citations"]) >= 1

    # 2. Expired SKA bound to a different shipment -> EVIDENCE_MISMATCH (SHACL + binding violation).
    mismatch = post(client, "evidence/audit", audit_presets["ska-expired-wrong-shipment"])
    assert mismatch["overall_status"] == "EVIDENCE_MISMATCH"
    assert mismatch["shacl_conforms"] is False
    kinds = {f["kind"] for f in mismatch["mismatches"]}
    assert "SHACL_CONTEXT_OR_PERIOD_MISMATCH" in kinds
    assert "WRONG_SHIPMENT_BINDING" in kinds

    # 3. Unverified SKA claim only -> UNVERIFIED_ONLY (SHACL fails).
    unverified = post(client, "evidence/audit", audit_presets["unverified-ska-claim"])
    assert unverified["overall_status"] == "UNVERIFIED_ONLY"
    assert unverified["shacl_conforms"] is False
    assert any(f["kind"] == "UNVERIFIED_CLAIM" for f in unverified["unverified_claims"])

    # 4. Clean consistent verified documents -> CONSISTENT_ADMITTED.
    clean_payload = dict(
        audit_presets["rvc-conflict"],
        documents=[
            dict(audit_presets["rvc-conflict"]["documents"][0]),
            dict(audit_presets["rvc-conflict"]["documents"][1], recorded_rvc_percent="42.00"),
            dict(audit_presets["rvc-conflict"]["documents"][2]),
        ],
    )
    clean = post(client, "evidence/audit", clean_payload)
    assert clean["overall_status"] == "CONSISTENT_ADMITTED"
    assert clean["shacl_conforms"] is True
    assert clean["owl_consistency"] == "CONSISTENT"
    assert clean["contradictions"] == []
    assert clean["mismatches"] == []
    assert clean["unverified_claims"] == []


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
