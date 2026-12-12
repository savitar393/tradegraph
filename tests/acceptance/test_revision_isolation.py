from collections import Counter
from dataclasses import replace
from datetime import datetime

import pytest
from rdflib import Namespace, XSD

from tradegraph.assessment.service import AssessmentService
from tradegraph.cases.facts import revision_ref
from tradegraph.cases.repository import CaseRepository
from tradegraph.contracts import AssessmentContext, AssessmentRequest, EvidenceClaim, FactPatch
from tradegraph.graph.store import project_case_graphs
from tradegraph.kb.loader import TG, compile_kb
from tradegraph.reasoning.client import ReasoningClient
from tradegraph.scenarios.service import ScenarioService


EX = Namespace("urn:coffee:")
PERMIT = "sg-coffee-consignment-permit"
REGISTRATION = "sg-food-import-registration"


@pytest.fixture
def coffee(tmp_path, compiled, classpath):
    repo = CaseRepository(tmp_path / "coffee.sqlite3")
    context = AssessmentContext(
        compiled.snapshot.sha256, compiled.snapshot.engine_profile_id,
        jurisdiction_iri=str(TG.jurisdictionSingapore), procedure_iri=str(TG.commercialExport),
        transaction_at=datetime.fromisoformat("2026-11-15T13:00:00+08:00"),
        product_iri=str(EX.product), batch_iri=str(EX.batch), evidence_scope_id="case-documents",
    )
    facts = f"""
@prefix ex: <{EX}> .
@prefix tg: <{TG}> .
@prefix xsd: <{XSD}> .
ex:shipment tg:containsGoods ex:product ; tg:shipmentDispatchCountry tg:indonesia ;
    tg:shipmentDestinationCountry tg:singapore ; tg:cargoCategory tg:regularCargo .
ex:product tg:hasTariffClassification tg:hs-09012111 ; tg:hasBatch ex:batch .
ex:assignment tg:roleActor ex:importer ; tg:hasActorRole tg:roleImporter .
"""
    claims = []
    for name, kind in (("sfa", "sgProcessedFoodRegistration"), ("ccp", "sgCargoClearancePermit")):
        facts += f"""
ex:{name} a tg:Document ; tg:documentType tg:{kind} ; tg:documentHolder ex:importer ;
    tg:documentSubject ex:product ; tg:documentBatch ex:batch ; tg:documentShipment ex:shipment ;
    tg:documentJurisdiction tg:jurisdictionSingapore ;
    tg:documentValidFrom "2026-01-01T00:00:00Z"^^xsd:dateTime ;
    tg:documentValidUntil "2027-01-01T00:00:00Z"^^xsd:dateTime .
"""
        claims.append(EvidenceClaim(
            str(EX[name + "Claim"]), str(EX.product), str(TG.hasSupportingDocument),
            str(EX[name]), EX[name], verification_status="VERIFIED",
        ))
    base = repo.create_case(facts, context, evidence_claims=tuple(claims))
    revision = revision_ref(base.case_id, base.revision)
    case = repo.revise_case(base.case_id, base.revision, FactPatch("Bind shipment and importer", (
        (revision, TG.revisionShipment, EX.shipment),
        (EX.assignment, TG.assignedInRevision, revision),
    )))
    return AssessmentService(repo, ReasoningClient(compiled, classpath)), case


def assess(service, case):
    report = service.assess(AssessmentRequest(case.context.kb_sha256, case.case_id, case.revision))
    assert report.execution_status == "CONVERGED", report.diagnostics
    assert report.consistency == "CONSISTENT"
    assert report.coverage_status == "PARTIAL"
    assert report.context.assessment_context == case.context
    assert report.case_revision == case.revision
    return report


def test_replay_pinned_revision_after_evidence_change_and_what_if(coffee, cases):
    service, original = coffee
    repo = service.repository
    first = assess(service, original)
    expected = cases["coffee-destination-permit"]["expected"]
    assert {f.policy_id: f.status for f in first.domain_findings} == expected
    permit = next(f for f in first.domain_findings if f.policy_id == PERMIT)
    assert permit.evidence == (str(EX.ccp),)

    head = repo.revise_case(original.case_id, original.revision, FactPatch(
        "Withdraw permit verification, keeping the document on file",
        evidence_claims=tuple(c for c in original.evidence_claims if c.value != EX.ccp),
    ))
    facts = project_case_graphs(head).facts
    head_ref = revision_ref(head.case_id, head.revision)
    assert set(facts.subjects(TG.revisionShipment, EX.shipment)) == {head_ref}
    assert set(facts.objects(EX.assignment, TG.assignedInRevision)) == {head_ref}
    revised = assess(service, head)
    current = {f.policy_id: f for f in revised.domain_findings}
    missing = cases["coffee-destination-missing-ccp"]["expected"]
    assert {k: current[k].status for k in missing} == missing
    assert current[PERMIT].evidence == ()
    assert current[REGISTRATION].responsible_parties == (str(EX.importer),)

    # Branch from the older run, even though the head no longer admits the permit.
    diff = ScenarioService(service).evaluate_scenario(first.run_id, FactPatch(
        "Registration belongs to a different importer",
        remove_triples=((EX.sfa, TG.documentHolder, EX.importer),),
        add_triples=((EX.sfa, TG.documentHolder, EX.otherImporter),),
    ))
    branch = diff.scenario_report
    assert {f.policy_id: f.status for f in branch.domain_findings} == expected | {REGISTRATION: "UNDETERMINED"}
    assert repo.load_case(original.case_id, branch.case_revision).parent_revision == original.revision
    assert repo.load_head(original.case_id) == head
    assert repo.load_case(original.case_id, original.revision) == original

    proof = service.provenance.explain(permit.finding_id)
    assert (proof.run_id, proof.case_revision) == (first.run_id, original.revision)
    assert proof.support_graph.reaches_asserted_facts()
    clauses = cases["coffee-destination-permit"]["source_clauses"]
    assert {str(TG[key]) for key in clauses} <= {ref.clause_iri for ref in proof.source_refs}

    client = ReasoningClient(service.client.kb, service.client.classpath)
    reopened = AssessmentService(CaseRepository(repo.database), client)
    rerun = assess(reopened, original)
    assert rerun.run_id != first.run_id
    assert rerun.context == first.context
    # Finding IDs and raw SHACL serialization are excluded by the contracts.
    assert Counter(rerun.domain_findings) == Counter(first.domain_findings)
    assert Counter(rerun.findings) == Counter(first.findings)
    assert Counter(rerun.validation_report.evidence_findings) == Counter(first.validation_report.evidence_findings)


def test_shorter_review_window_only_affects_revision_pinned_to_changed_kb(coffee, compiled, classpath, tmp_path):
    service, original = coffee
    repo = service.repository
    baseline = assess(service, original)
    # End Singapore coverage before the 13:00 transaction in a temporary snapshot.
    end = b'2026-11-16T00:00:00+08:00'
    assert compiled.source_bytes.count(end) == 1
    path = tmp_path / "short-window.ttl"
    path.write_bytes(compiled.source_bytes.replace(end, b'2026-11-15T12:00:00+08:00'))
    changed = compile_kb(path, compiled.snapshot.engine_profile_id)
    assert changed.snapshot.sha256 != baseline.kb_sha256
    context = replace(original.context, kb_sha256=changed.snapshot.sha256)
    branch = repo.revise_case(
        original.case_id, original.revision, FactPatch("Test shorter review window", context=context), branch=True,
    )
    request = AssessmentRequest(context.kb_sha256, branch.case_id, branch.revision)
    mismatch = service.assess(request)
    assert mismatch.execution_status == "FAILED"
    assert mismatch.coverage_status is None
    assert mismatch.domain_findings == ()

    result = AssessmentService(repo, ReasoningClient(changed, classpath)).assess(request)
    assert result.execution_status == "CONVERGED", result.diagnostics
    assert result.coverage_status == "OUT_OF_COVERAGE"
    assert result.domain_findings == ()
    assert repo.load_head(original.case_id) == original
    assert Counter(assess(service, original).domain_findings) == Counter(baseline.domain_findings)


def test_mismatched_engine_profile_cannot_produce_decisions(coffee):
    service, original = coffee
    context = replace(original.context, engine_profile_id="different-profile")
    branch = service.repository.revise_case(
        original.case_id, original.revision, FactPatch("Change assessment pin", context=context), branch=True,
    )
    result = service.assess(AssessmentRequest(original.context.kb_sha256, branch.case_id, branch.revision))
    assert result.execution_status == "UNSUPPORTED"
    assert result.coverage_status is None
    assert result.findings == result.domain_findings == ()
    assert result.validation_report is None
    assert service.repository.load_head(original.case_id) == original
