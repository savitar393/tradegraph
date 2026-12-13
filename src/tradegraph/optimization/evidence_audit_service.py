"""CQ10 Evidence & Document Conflict Audit powered by SHACL, HermiT OWL 2 DL, and KB policy evaluation."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory

from rdflib import RDF, RDFS, URIRef, XSD

from tradegraph.assessment.service import AssessmentService
from tradegraph.cases.repository import CaseRepository
from tradegraph.contracts import AssessmentContext, AssessmentRequest, EvidenceClaim, FactPatch
from tradegraph.kb.loader import ENGINE_PROFILE_ID, TG
from tradegraph.kb.rdf import parse_turtle
from tradegraph.optimization.service import MultiFtaOptimizer, OPT_EX, _dec_literal


@dataclass(frozen=True, slots=True)
class AuditDocumentSpec:
    doc_id: str
    doc_type: str
    verification_status: str = "VERIFIED"
    valid_from: str | None = None
    valid_until: str | None = None
    subject_scope: str = "current_product"
    shipment_scope: str = "current_shipment"
    jurisdiction: str = "jurisdictionIndonesiaCustoms"
    recorded_rvc_percent: Decimal | None = None
    wo_confirmed: bool | None = None
    bom_material_hs: str | None = None
    bom_non_originating: bool | None = None
    issuer_label: str | None = None


@dataclass(frozen=True, slots=True)
class EvidenceAuditSpec:
    hs_code: str
    partner_country: str
    agreement: str = "atiga"
    as_of_date: str = "2025-09-15"
    documents: tuple[AuditDocumentSpec, ...] = ()


def _clean_slug(raw: str, fallback: str) -> str:
    cleaned = "".join(ch if ch.isalnum() else "_" for ch in raw.strip())
    return cleaned or fallback


class EvidenceAuditService:
    """Detect SHACL evidence defects, OWL inconsistencies, and cross-document factual contradictions (CQ10)."""

    def __init__(self, optimizer: MultiFtaOptimizer):
        self._opt = optimizer
        self._owl = optimizer._owl

    def audit(self, spec: EvidenceAuditSpec) -> dict[str, object]:
        hs_iri = self._opt.resolve_hs_iri(spec.hs_code)
        disp_iri = self._opt.resolve_country_iri(spec.partner_country)
        agr_slug = spec.agreement.strip().lower()
        agr_iri = TG[agr_slug]
        if (agr_iri, RDF.type, TG.TradeAgreement) not in self._owl:
            raise ValueError(f"Trade agreement {spec.agreement!r} was not found in the canonical KB.")

        hs_local = str(hs_iri).split("#")[-1]
        disp_local = str(disp_iri).split("#")[-1]
        tx_at = datetime.fromisoformat(f"{spec.as_of_date}T13:00:00+07:00")
        eval_at = datetime.fromisoformat(f"{spec.as_of_date}T14:00:00+07:00")

        with TemporaryDirectory(prefix="tradegraph-audit-") as tmpdir:
            repo = CaseRepository(Path(tmpdir) / "audit.sqlite3")
            context = AssessmentContext(
                self._opt.kb.snapshot.sha256,
                ENGINE_PROFILE_ID,
                jurisdiction_iri=str(TG.jurisdictionIndonesiaCustoms),
                procedure_iri=str(TG.importForUse),
                agreement_iri=str(agr_iri),
                transaction_at=tx_at,
                evaluation_at=eval_at,
                evidence_scope_id="case-documents",
                product_iri=str(OPT_EX.product),
                batch_iri=str(OPT_EX.batch),
            )
            base = repo.create_case("", context)
            rev = f"<http://www.semanticweb.org/tradegraph/case/{base.case_id}/revision/2>"

            prefixes = f"@prefix ex: <{OPT_EX}> .\n@prefix tg: <{TG}> .\n@prefix xsd: <{XSD}> .\n"
            facts = [f"""
ex:product tg:hasTariffClassification tg:{hs_local} ; tg:hasBatch ex:batch .
ex:otherProduct tg:hasTariffClassification tg:{hs_local} .
ex:batch tg:producedAt ex:facility ; tg:producedBy ex:producer .
ex:facility tg:withinLocation tg:{disp_local} .
ex:shipment tg:containsGoods ex:product ; tg:shipmentDispatchCountry tg:{disp_local} ;
    tg:shipmentDestinationCountry tg:indonesia ; tg:cargoCategory tg:regularCargo ;
    tg:routeKind tg:directRoute ; tg:shipmentRouteClosed true .
ex:otherShipment tg:containsGoods ex:otherProduct ; tg:shipmentDispatchCountry tg:{disp_local} ;
    tg:shipmentDestinationCountry tg:indonesia ; tg:cargoCategory tg:regularCargo ;
    tg:routeKind tg:directRoute ; tg:shipmentRouteClosed true .
{rev} tg:revisionShipment ex:shipment .
ex:importerAssignment tg:roleActor ex:importer ; tg:hasActorRole tg:roleImporter ; tg:assignedInRevision {rev} .
"""]

            claims: list[EvidenceClaim] = []
            claim_to_doc: dict[str, dict[str, object]] = {}
            doc_records: list[dict[str, object]] = []
            bom_entries: list[str] = []
            bom_material_idx = 0

            rvc_by_batch: list[tuple[str, Decimal]] = []
            wo_by_batch: list[tuple[str, bool]] = []
            bom_flags_by_hs: dict[str, list[tuple[str, bool]]] = defaultdict(list)
            seen_doc_ids: dict[str, int] = defaultdict(int)

            for idx, doc in enumerate(spec.documents, 1):
                safe_id = _clean_slug(doc.doc_id, f"doc{idx}")
                seen_doc_ids[safe_id] += 1
                doc_node = f"auditDoc_{safe_id}" if seen_doc_ids[safe_id] == 1 else f"auditDoc_{safe_id}_{seen_doc_ids[safe_id]}"
                claim_node = f"auditClaim_{idx}_{safe_id}"

                doc_type = doc.doc_type.strip()
                if (TG[doc_type], RDF.type, TG.DocumentType) not in self._owl:
                    raise ValueError(f"DocumentType {doc_type!r} was not found in the canonical KB.")

                subj_ref = "ex:product" if doc.subject_scope == "current_product" else "ex:otherProduct"
                ship_ref = "ex:shipment" if doc.shipment_scope == "current_shipment" else "ex:otherShipment"
                jur_ref = f"tg:{doc.jurisdiction.strip()}" if doc.jurisdiction.strip() else "tg:jurisdictionIndonesiaCustoms"

                vf = f"{doc.valid_from.strip()}T00:00:00Z" if doc.valid_from else f"{min(2024, int(spec.as_of_date[:4]) - 1)}-01-01T00:00:00Z"
                vu = f"{doc.valid_until.strip()}T23:59:59Z" if doc.valid_until else f"{max(2028, int(spec.as_of_date[:4]) + 2)}-12-31T23:59:59Z"

                extra_parts: list[str] = []
                if doc.recorded_rvc_percent is not None:
                    extra_parts.append(f"; tg:recordedRvcPercent {_dec_literal(doc.recorded_rvc_percent)}")
                    if doc.subject_scope == "current_product" and doc.shipment_scope == "current_shipment":
                        rvc_by_batch.append((doc.doc_id, doc.recorded_rvc_percent))
                if doc.wo_confirmed is not None:
                    extra_parts.append(f"; tg:whollyObtainedConfirmed {'true' if doc.wo_confirmed else 'false'}")
                    if doc.subject_scope == "current_product" and doc.shipment_scope == "current_shipment":
                        wo_by_batch.append((doc.doc_id, doc.wo_confirmed))
                if doc.bom_material_hs:
                    bom_material_idx += 1
                    mat_cls = self._opt._material_classification_turtle(bom_material_idx, doc.bom_material_hs)
                    flag = True if doc.bom_non_originating is None else doc.bom_non_originating
                    facts.append(f"""
ex:batch tg:usesMaterial ex:material{bom_material_idx} .
{mat_cls}
ex:entry{bom_material_idx} tg:entryMaterial ex:material{bom_material_idx} ; tg:nonOriginatingInput {'true' if flag else 'false'} .
""")
                    bom_entries.append(f"ex:entry{bom_material_idx}")
                    extra_parts.append("; tg:documentComponentList ex:bom")
                    norm_hs = doc.bom_material_hs.replace(".", "")
                    if doc.subject_scope == "current_product" and doc.shipment_scope == "current_shipment":
                        bom_flags_by_hs[norm_hs].append((doc.doc_id, flag))
                if doc_type in {
                    "atigaFormD", "atigaElectronicFormD", "atigaOriginDeclaration",
                    "rcepFormRcep", "rcepOriginDeclaration", "acftaFormE",
                    "ijepaFormJiepa", "ikcepaFormKicepa", "iacepaFormIacepa",
                }:
                    extra_parts.append(f"; tg:documentIssuingCountry tg:{disp_local} ; tg:submittedForPreference true")

                facts.append(f"""
ex:{doc_node} a tg:Document ; tg:documentType tg:{doc_type} ;
    tg:documentSubject {subj_ref} ; tg:documentJurisdiction {jur_ref} ;
    tg:documentShipment {ship_ref} ; tg:documentBatch ex:batch ;
    tg:documentValidFrom "{vf}"^^xsd:dateTime ;
    tg:documentValidUntil "{vu}"^^xsd:dateTime {" ".join(extra_parts)} .
""")
                claim_iri = str(OPT_EX[claim_node])
                claims.append(EvidenceClaim(
                    claim_iri,
                    str(OPT_EX.product if doc.subject_scope == "current_product" else OPT_EX.otherProduct),
                    str(TG.hasSupportingDocument),
                    str(OPT_EX[doc_node]),
                    OPT_EX[doc_node],
                    verification_status=doc.verification_status.strip().upper(),
                ))
                rec = {
                    "doc_id": doc.doc_id,
                    "doc_type": doc_type,
                    "doc_type_label": str(self._owl.value(TG[doc_type], RDFS.label) or doc_type),
                    "verification_status": doc.verification_status.strip().upper(),
                    "valid_from": doc.valid_from,
                    "valid_until": doc.valid_until,
                    "subject_scope": doc.subject_scope,
                    "shipment_scope": doc.shipment_scope,
                    "issuer_label": doc.issuer_label,
                    "claim_iri": claim_iri,
                    "shacl_status": "PENDING",
                    "audit_status": "VALID_ADMITTED",
                    "issues": [],
                }
                claim_to_doc[claim_iri] = rec
                doc_records.append(rec)

            if bom_entries:
                facts.append(
                    f"ex:bom a tg:ComponentList ; tg:componentListForBatch ex:batch ; "
                    f"tg:componentListClosed true ; tg:componentEntry {', '.join(bom_entries)} ."
                )

            triples = tuple(parse_turtle((prefixes + "\n".join(facts)).encode("utf-8"), str(OPT_EX)))
            revised = repo.revise_case(
                base.case_id,
                base.revision,
                FactPatch("evidence-audit-cq10", add_triples=triples, evidence_claims=tuple(claims), evidence_scope_closed=True),
            )
            service = AssessmentService(repo, self._opt._client)
            report = service.assess(AssessmentRequest(self._opt.kb.snapshot.sha256, revised.case_id, revised.revision))

        contradictions: list[dict[str, object]] = []
        mismatches: list[dict[str, object]] = []
        unverified_claims: list[dict[str, object]] = []

        # 1. Inspect SHACL EvidenceFindings from ValidationService
        if report.validation_report is not None:
            for ef in report.validation_report.evidence_findings:
                rec = claim_to_doc.get(ef.focus_iri or "")
                if rec is None:
                    continue
                rec["shacl_status"] = ef.status
                if ef.status != "SATISFIED":
                    diags = list(ef.diagnostics)
                    rec["issues"].extend(diags)
                    if rec["verification_status"] != "VERIFIED":
                        rec["audit_status"] = "UNVERIFIED_CLAIM"
                        unverified_claims.append({
                            "kind": "UNVERIFIED_CLAIM",
                            "doc_id": rec["doc_id"],
                            "doc_type": rec["doc_type"],
                            "message": (
                                f"Dokumen {rec['doc_id']} ({rec['doc_type_label']}) berstatus {rec['verification_status']} "
                                "dan ditolak oleh SHACL :document-evidence-shape; klaim belum diverifikasi tidak dipromosikan menjadi bukti sah."
                            ),
                            "diagnostics": diags,
                        })
                    else:
                        rec["audit_status"] = "MISMATCH"
                        mismatches.append({
                            "kind": "SHACL_CONTEXT_OR_PERIOD_MISMATCH",
                            "doc_id": rec["doc_id"],
                            "doc_type": rec["doc_type"],
                            "message": (
                                f"Dokumen {rec['doc_id']} ({rec['doc_type_label']}) tidak lolos SHACL :document-evidence-shape "
                                "(subjek barang, yurisdiksi, atau masa berlaku tidak cocok dengan tanggal transaksi)."
                            ),
                            "diagnostics": diags,
                        })

        # 2. Check shipment reference mismatch (valid SHACL shape, wrong shipment binding)
        for rec in doc_records:
            if rec["shipment_scope"] != "current_shipment":
                msg = (
                    f"Dokumen {rec['doc_id']} ({rec['doc_type_label']}) merujuk pada kiriman lain (bukan kiriman yang dinilai), "
                    "sehingga tidak mengikat pada evaluasi kriteria asal/pengiriman."
                )
                rec["issues"].append(msg)
                if rec["audit_status"] == "VALID_ADMITTED":
                    rec["audit_status"] = "MISMATCH"
                mismatches.append({
                    "kind": "WRONG_SHIPMENT_BINDING",
                    "doc_id": rec["doc_id"],
                    "doc_type": rec["doc_type"],
                    "message": msg,
                    "diagnostics": [msg],
                })

        # 3. Check duplicate document IDs and cross-document factual contradictions
        for doc_id, count in seen_doc_ids.items():
            if count > 1:
                contradictions.append({
                    "kind": "DUPLICATE_DOCUMENT_ID",
                    "doc_ids": [doc_id],
                    "message": f"Nomor/ID dokumen '{doc_id}' muncul {count} kali dalam paket bukti yang sama (duplikasi identitas).",
                })

        distinct_rvc = sorted({val for _, val in rvc_by_batch})
        if len(distinct_rvc) > 1:
            ids = [d for d, _ in rvc_by_batch]
            vals = ", ".join(f"{d}: {v}%" for d, v in rvc_by_batch)
            contradictions.append({
                "kind": "CONFLICTING_RVC_VALUES",
                "doc_ids": ids,
                "message": f"Konflik nilai RVC antar dokumen pada batch yang sama ({vals}). Rekonsiliasi lembar biaya sebelum pengajuan SKA.",
            })
            for rec in doc_records:
                if rec["doc_id"] in ids:
                    rec["audit_status"] = "CONTRADICTION"
                    rec["issues"].append(f"Nilai RVC bertentangan antar dokumen ({vals}).")

        distinct_wo = {val for _, val in wo_by_batch}
        if len(distinct_wo) > 1:
            ids = [d for d, _ in wo_by_batch]
            contradictions.append({
                "kind": "CONFLICTING_WO_DECLARATION",
                "doc_ids": ids,
                "message": f"Konflik pernyataan Wholly Obtained (WO true dan false sekaligus) pada batch yang sama ({', '.join(ids)}).",
            })
            for rec in doc_records:
                if rec["doc_id"] in ids:
                    rec["audit_status"] = "CONTRADICTION"

        for mat_hs, entries in bom_flags_by_hs.items():
            flags = {flag for _, flag in entries}
            if len(flags) > 1:
                ids = [d for d, _ in entries]
                contradictions.append({
                    "kind": "CONFLICTING_BOM_ORIGIN_FLAG",
                    "doc_ids": ids,
                    "message": f"Konflik status asal bahan HS {mat_hs}: tercatat non-originating dan originating sekaligus pada dokumen {', '.join(ids)}.",
                })
                for rec in doc_records:
                    if rec["doc_id"] in ids:
                        rec["audit_status"] = "CONTRADICTION"

        # 4. Inspect HermiT OWL consistency & KB policy conflicts
        if report.consistency != "CONSISTENT":
            contradictions.append({
                "kind": "OWL_INCONSISTENCY",
                "doc_ids": [r["doc_id"] for r in doc_records],
                "message": f"Reasoner OWL 2 DL (HermiT) mendeteksi inkonsistensi logis ({report.consistency}) pada gabungan fakta dokumen.",
            })

        policy_statuses = {f.policy_id: f.status for f in report.domain_findings}
        for f in report.domain_findings:
            if f.status == "CONFLICT":
                contradictions.append({
                    "kind": "KB_POLICY_CONFLICT",
                    "doc_ids": [r["doc_id"] for r in doc_records],
                    "message": f"Kebijakan KB '{f.policy_id}' berstatus CONFLICT karena bukti memenuhi dan menggagalkan kriteria secara bersamaan.",
                })

        clause_refs = {clause for f in report.domain_findings for clause in f.source_clauses}
        clause_refs.update({"pmk35-submission", "pmk131-article-5"})
        citations = [c.to_dict() for c in self._opt.resolve_citations(clause_refs)]

        if report.consistency != "CONSISTENT" or contradictions:
            overall_status = "CONFLICT_DETECTED"
        elif mismatches:
            overall_status = "EVIDENCE_MISMATCH"
        elif unverified_claims:
            overall_status = "UNVERIFIED_ONLY"
        elif doc_records:
            overall_status = "CONSISTENT_ADMITTED"
        else:
            overall_status = "NO_EVIDENCE"

        return {
            "kb_version": self._opt.kb.snapshot.version,
            "kb_sha256": self._opt.kb.snapshot.sha256,
            "competency_question": "CQ10",
            "hs_code": str(self._owl.value(hs_iri, TG.codeValue) or spec.hs_code),
            "partner_country": spec.partner_country.upper(),
            "agreement": agr_slug,
            "as_of_date": spec.as_of_date,
            "owl_consistency": report.consistency,
            "shacl_conforms": report.validation_report.conforms if report.validation_report else False,
            "overall_status": overall_status,
            "summary": {
                "total_documents": len(doc_records),
                "admitted_count": sum(1 for r in doc_records if r["audit_status"] == "VALID_ADMITTED"),
                "contradiction_count": len(contradictions),
                "mismatch_count": len(mismatches),
                "unverified_count": len(unverified_claims),
            },
            "contradictions": contradictions,
            "mismatches": mismatches,
            "unverified_claims": unverified_claims,
            "documents": doc_records,
            "policy_statuses": policy_statuses,
            "citations": citations,
        }
