"""Verify the extended comparison-only SWRL rules and cleaned BTKI 2022 HS labels."""

from datetime import UTC, datetime
from pathlib import Path
import os
import re
import shutil

import pytest
from rdflib import Namespace, RDF, RDFS, XSD

from tradegraph.cases.repository import CaseRepository
from tradegraph.contracts import AssessmentContext, EvidenceClaim, FactPatch, ReasoningJob
from tradegraph.kb.loader import ENGINE_PROFILE_ID, TG, compile_kb
from tradegraph.kb.rdf import parse_turtle
from tradegraph.reasoning.client import ReasoningClient


ROOT = Path(__file__).resolve().parents[2]
CANONICAL_KB = ROOT / "knowledge" / "tradegraph.ttl"
EX = Namespace("http://www.semanticweb.org/tradegraph/swrl-ext-test#")
PREFIXES = f"""
@prefix ex: <{EX}> .
@prefix tg: <{TG}> .
@prefix xsd: <{XSD}> .
"""


def _resolve_java_classpath(tmp_path_factory) -> str:
    if shutil.which("mvn"):
        return ReasoningClient.build_classpath(
            ROOT / "semantic" / "pom.xml",
            tmp_path_factory.mktemp("swrl-ext-cp") / "classpath.txt",
        )
    classes_dir = ROOT / "semantic" / "target" / "classes"
    tree_file = ROOT / "docs" / "engine-dependency-tree.txt"
    m2 = Path.home() / ".m2" / "repository"
    if not classes_dir.is_dir() or not tree_file.is_file() or not m2.is_dir():
        pytest.skip("Maven or precompiled semantic classes + local .m2 cache are required.")
    entries = [str(classes_dir)]
    for line in tree_file.read_text(encoding="utf-8").splitlines():
        match = re.search(r"([a-zA-Z0-9_.-]+):([a-zA-Z0-9_.-]+):jar:([a-zA-Z0-9_.-]+):(compile|runtime)", line)
        if match:
            group, artifact, version, _ = match.groups()
            jar = m2 / Path(*group.split(".")) / artifact / version / f"{artifact}-{version}.jar"
            if jar.is_file():
                entries.append(str(jar))
    return os.pathsep.join(entries)


@pytest.fixture(scope="module")
def classpath(tmp_path_factory) -> str:
    return _resolve_java_classpath(tmp_path_factory)


@pytest.fixture(scope="module")
def canonical_kb():
    return compile_kb(CANONICAL_KB, ENGINE_PROFILE_ID)


def _reason(tmp_path: Path, kb, classpath: str, facts_ttl: str, tx_at: datetime, *, procedure: str = "importForUse"):
    repo = CaseRepository(tmp_path / "swrl-case.sqlite3")
    context = AssessmentContext(
        kb.snapshot.sha256,
        ENGINE_PROFILE_ID,
        jurisdiction_iri=str(TG.jurisdictionIndonesiaCustoms),
        procedure_iri=str(TG[procedure]),
        agreement_iri=str(TG.rcep) if procedure == "importForUse" else None,
        transaction_at=tx_at,
        evidence_scope_id="case-documents",
        product_iri=str(EX.product),
        batch_iri=str(EX.batch),
    )
    base = repo.create_case("", context)
    triples = tuple(parse_turtle((PREFIXES + facts_ttl).encode("utf-8"), str(EX)))
    revised = repo.revise_case(
        base.case_id,
        base.revision,
        FactPatch("SWRL rule test facts", add_triples=triples),
    )
    client = ReasoningClient(kb, classpath)
    return client.reason(ReasoningJob(kb.snapshot.sha256, revised, ()))


def test_canonical_kb_registers_all_15_swrl_rules_and_clean_hs_labels(canonical_kb):
    expected_rules = {
        "atiga-pump-rvc-threshold-met",
        "atiga-pump-rvc-threshold-not-met",
        "generic-psr-rvc-threshold-met",
        "generic-psr-rvc-threshold-not-met",
        "rcep-dv20-threshold-met",
        "rcep-dv20-threshold-not-met",
        "ska-validity-active-on-transaction",
        "ska-validity-expired-on-transaction",
        "temporary-reexport-within-deadline",
        "temporary-reexport-overdue",
        "generic-de-minimis-within-cap",
        "generic-de-minimis-exceeds-cap",
        "export-duty-lowest-tier-match",
        "export-duty-bounded-tier-match",
        "export-duty-highest-tier-match",
    }
    assert expected_rules <= set(canonical_kb.rule_atom_counts)
    assert len(canonical_kb.rule_atom_counts) == 15

    owl = canonical_kb.dataset.graph(canonical_kb.owl_projection_ref)
    for hs_iri, expected_substr, forbidden_substr in (
        (TG["hs-30041015"], "penisilin G benzatin", "pcnisilin"),
        (TG["hs-72081000"], "tidak dikerjakan lebih lanjut selain dicanai panas, dengan pola relief", "dikcrjakan"),
        (TG["hs-84151020"], "Dengan kapasitas pendinginan", "Dcngan"),
        (TG["hs-85011041"], "Dari jenis yang digunakan untuk barang dari pos 84.15, 84.18, 84.50, 85.09 atau 85.16", "Darijenis"),
        (TG["hs-85076090"], "Lain-lain", "Lain-lnin"),
    ):
        label = str(owl.value(hs_iri, RDFS.label) or "")
        assert expected_substr in label
        assert forbidden_substr not in label
    assert "Lain-lain" not in str(owl.value(TG["hs-72081000"], RDFS.label) or "")


def test_swrl_ska_validity_active_and_expired(tmp_path, canonical_kb, classpath):
    facts = """
ex:product tg:hasTariffClassification tg:hs-84137011 ; tg:hasBatch ex:batch .
ex:skaActive a tg:Document ; tg:documentType tg:rcepFormRcep ;
    tg:documentValidFrom "2026-01-01T00:00:00Z"^^xsd:dateTime ;
    tg:documentValidUntil "2027-01-01T00:00:00Z"^^xsd:dateTime .
ex:skaExpired a tg:Document ; tg:documentType tg:ijepaFormJiepa ;
    tg:documentValidFrom "2024-01-01T00:00:00Z"^^xsd:dateTime ;
    tg:documentValidUntil "2025-12-31T23:59:59Z"^^xsd:dateTime .
"""
    res = _reason(tmp_path, canonical_kb, classpath, facts, datetime(2026, 8, 15, 6, 0, 0, tzinfo=UTC))
    assert res.execution_status == "CONVERGED", res.diagnostics
    derived = {(triple[0], triple[1]): sup.kind for triple, sup in zip(res.inferred_facts, res.supports)}
    assert derived.get((EX.skaActive, TG.originProofValidOnContext)) == "RULE_DERIVED"
    assert (EX.skaActive, TG.originProofExpiredOnContext) not in derived
    assert derived.get((EX.skaExpired, TG.originProofExpiredOnContext)) == "RULE_DERIVED"
    assert (EX.skaExpired, TG.originProofValidOnContext) not in derived


def test_swrl_temporary_reexport_deadline_timely_and_overdue(tmp_path, canonical_kb, classpath):
    facts = """
ex:product tg:hasTariffClassification tg:hs-84137011 ; tg:hasBatch ex:batch .
ex:shipment a tg:Shipment ; tg:containsGoods ex:product ;
    tg:reexportRealizationDeadline "2026-11-14T17:00:00Z"^^xsd:dateTime .
ex:exitTimely a tg:Document ; tg:documentType tg:temporaryReexportRealization ;
    tg:documentShipment ex:shipment ;
    tg:reexportRealizedAt "2026-11-01T03:00:00Z"^^xsd:dateTime .
ex:exitLate a tg:Document ; tg:documentType tg:temporaryReexportRealization ;
    tg:documentShipment ex:shipment ;
    tg:reexportRealizedAt "2026-11-20T03:00:00Z"^^xsd:dateTime .
"""
    res = _reason(
        tmp_path, canonical_kb, classpath, facts,
        datetime(2026, 9, 15, 6, 0, 0, tzinfo=UTC),
        procedure="reExportTemporaryImport",
    )
    assert res.execution_status == "CONVERGED", res.diagnostics
    derived = {triple: sup.kind for triple, sup in zip(res.inferred_facts, res.supports)}
    assert derived.get((EX.exitTimely, TG.reexportRealizationWithinDeadline, EX.shipment)) == "RULE_DERIVED"
    assert (EX.exitTimely, TG.reexportRealizationOverdue, EX.shipment) not in derived
    assert derived.get((EX.exitLate, TG.reexportRealizationOverdue, EX.shipment)) == "RULE_DERIVED"
    assert (EX.exitLate, TG.reexportRealizationWithinDeadline, EX.shipment) not in derived


def test_swrl_de_minimis_within_and_exceeds_band(tmp_path, canonical_kb, classpath):
    facts = """
ex:product tg:hasTariffClassification tg:hs-61012000 ; tg:hasBatch ex:batch .
ex:dmDoc a tg:Document ; tg:documentType tg:deMinimisValueStatement ;
    tg:recordedFailedCtcSharePercent 8.50 .
"""
    res = _reason(tmp_path, canonical_kb, classpath, facts, datetime(2026, 8, 15, 6, 0, 0, tzinfo=UTC))
    assert res.execution_status == "CONVERGED", res.diagnostics
    derived = {triple: sup.kind for triple, sup in zip(res.inferred_facts, res.supports)}
    # 8.50% <= 10.0% (RCEP/ATIGA) -> meetsDeMinimisBand
    assert derived.get((EX.dmDoc, TG.meetsDeMinimisBand, TG["dm-rcep-all-value"])) == "RULE_DERIVED"
    assert derived.get((EX.dmDoc, TG.meetsDeMinimisBand, TG["dm-atiga-all-value"])) == "RULE_DERIVED"
    assert (EX.dmDoc, TG.exceedsDeMinimisBand, TG["dm-rcep-all-value"]) not in derived
    # 8.50% > 7.0% (IJEPA textile weight) -> exceedsDeMinimisBand
    assert derived.get((EX.dmDoc, TG.exceedsDeMinimisBand, TG["dm-ijepa-textile-weight"])) == "RULE_DERIVED"
    assert (EX.dmDoc, TG.meetsDeMinimisBand, TG["dm-ijepa-textile-weight"]) not in derived


@pytest.mark.parametrize(
    ("ref_price", "expected_col", "excluded_cols"),
    [
        ("650.00", "col1", ("col2", "col10", "col17")),
        ("1100.00", "col10", ("col1", "col9", "col11", "col17")),
        ("1500.00", "col17", ("col1", "col16")),
    ],
)
def test_swrl_export_duty_progressive_tier_classification(tmp_path, canonical_kb, classpath, ref_price, expected_col, excluded_cols):
    facts = f"""
ex:product tg:hasTariffClassification tg:hs-15111000 ; tg:hasBatch ex:batch .
ex:shipment a tg:Shipment ; tg:containsGoods ex:product ;
    tg:recordedReferencePriceUsdPerMt {ref_price} .
"""
    res = _reason(
        tmp_path, canonical_kb, classpath, facts,
        datetime(2026, 8, 15, 6, 0, 0, tzinfo=UTC),
        procedure="commercialExport",
    )
    assert res.execution_status == "CONVERGED", res.diagnostics
    matched = {
        triple[2]
        for triple, sup in zip(res.inferred_facts, res.supports)
        if sup.kind == "RULE_DERIVED" and triple[0] == EX.shipment and triple[1] == TG.matchesExportDutyTier
    }
    assert TG[f"bk-id-bea-keluar-amend25-c-15111000-{expected_col}"] in matched
    for col in excluded_cols:
        assert TG[f"bk-id-bea-keluar-amend25-c-15111000-{col}"] not in matched
