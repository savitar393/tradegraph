"""Cost screening for a single ATIGA import batch. No assertion of origin or entitlement."""

from datetime import date
from decimal import Decimal, localcontext
from itertools import groupby

from rdflib import Graph, Literal, RDF, URIRef, XSD

from tradegraph.contracts import CompiledKB
from tradegraph.kb.loader import TG
from tradegraph.kb.queries import prepare_local_query
from tradegraph.optimization.service import MultiFtaOptimizer


_SHEET = URIRef("urn:worksheet:costs")
_BATCH = URIRef("urn:worksheet:batch")


def _percent(kb: CompiledKB, facts: Graph, name: str) -> Decimal:
    definition = kb.calculation_catalog[name]
    bindings = {"worksheet": _SHEET, "batch": _BATCH}
    guard = prepare_local_query(definition.closure_sparql, "AskQuery")
    if not facts.query(guard, initBindings=bindings).askAnswer:
        raise ValueError("Incomplete valuation scope")
    query = prepare_local_query(definition.sparql, "SelectQuery")
    row, = facts.query(query, initBindings=bindings)
    if row.unit != TG.percentUnit or row.value.datatype != XSD.decimal:
        raise ValueError("Expected a decimal percentage")
    return Decimal(str(row.value))


def _number(value: Decimal) -> str:
    return format(value.normalize(), "f")


def screen_atiga_costs(
    optimizer: MultiFtaOptimizer, *, hs_code: str, partner_country: str, as_of_date: date,
    currency: str, fob: Decimal, materials: list[dict], valuation_closed: bool,
) -> dict:
    kb = optimizer.kb
    owl = kb.dataset.graph(kb.owl_projection_ref)
    target = hs_code.replace(".", "")
    vnm = sum((item["value"] for item in materials), Decimal(0))
    result = {
        "kb_version": kb.snapshot.version, "kb_sha256": kb.snapshot.sha256,
        "hs_code": hs_code, "partner_country": partner_country, "as_of_date": as_of_date.isoformat(),
        "currency": currency, "fob": _number(fob), "vnm": _number(vnm),
        "status": "OUT_OF_COVERAGE", "alternatives": [], "citations": [], "rvc_percent": None,
    }
    definition = kb.query_catalog["atiga-worksheet"]
    try:
        code = optimizer.resolve_hs_iri(hs_code)
        dispatch = optimizer.resolve_country_iri(partner_country)
    except ValueError:
        return result
    bindings = {
        "code": code, "dispatch": dispatch, "fob": Literal(fob),
        "at": Literal(f"{as_of_date.isoformat()}T00:00:00+07:00", datatype=XSD.dateTime),
    }
    query = prepare_local_query(definition.sparql, "SelectQuery")
    rows = list(owl.query(query, initBindings=bindings))
    if len({row.psr for row in rows}) != 1:
        return result

    sources = set(owl.objects(rows[0].psr, TG.hasSourceClause))
    definitions = kb.dataset.graph(kb.definitions_graph_ref)
    sources.update(definitions.objects(URIRef(definition.iri), TG.hasSourceClause))
    for row in rows:
        if row.band:
            sources.update(owl.objects(row.band, TG.hasSourceClause))
    result["citations"] = [c.to_dict() for c in optimizer.resolve_citations(sources)]
    result["rule"] = str(rows[0].rule)
    if not valuation_closed:
        result["status"] = "UNDETERMINED"
        return result

    facts = Graph()
    for predicate, value in (
        (RDF.type, TG.Document), (TG.documentBatch, _BATCH),
        (TG.valuationScopeClosed, Literal(valuation_closed)), (TG.fobValue, Literal(fob)),
        (TG.valuationCurrency, URIRef("urn:currency:" + currency)),
        (TG.nonOriginatingMaterialValue, Literal(vnm)),
    ):
        facts.add((_SHEET, predicate, value))

    # Ratios may recur. Compare exact monetary ceilings, never the displayed percentage.
    with localcontext() as context:
        context.prec = 50
        rvc = _percent(kb, facts, "atiga-rvc-indirect")
        result["rvc_percent"] = _number(rvc)
        result["status"] = "CALCULATED"
        for alt, criteria in groupby(rows, key=lambda row: row.alt):
            checks = []
            for row in criteria:
                kind = str(row.kind).split("#")[-1].removeprefix("criterion")
                check = {"kind": kind, "status": "REVIEW"}
                checks.append(check)
                if row.kind == TG.criterionRVC and row.vnmLimit is not None:
                    margin = Decimal(str(row.vnmLimit)) - vnm
                    check.update(minimum=str(row.minimum), limit=str(row.vnmLimit))
                elif row.digits and row.failedLimit is not None and not row.restricted.toPython():
                    width = int(row.digits)
                    failed = [
                        i for i, item in enumerate(materials, 1)
                        if item["hs_code"].replace(".", "")[:width] == target[:width]
                    ]
                    cost = sum((materials[i-1]["value"] for i in failed), Decimal(0))
                    facts.set((_SHEET, TG.failedCtcMaterialValue, Literal(cost)))
                    share = _percent(kb, facts, "atiga-failed-ctc-share")
                    margin = Decimal(str(row.failedLimit)) - cost
                    check.update(maximum=str(row.maximum), limit=str(row.failedLimit),
                                 failed_rows=failed, failed_value=_number(cost), share_percent=_number(share))
                else:
                    # WO, processing requirements and PSR exclusions need independent evidence.
                    continue
                check.update(margin=_number(margin), status="WITHIN_LIMIT" if margin >= 0 else "OVER_LIMIT")
            statuses = {check["status"] for check in checks}
            status = "OVER_LIMIT" if "OVER_LIMIT" in statuses else "REVIEW" if "REVIEW" in statuses else "WITHIN_LIMIT"
            result["alternatives"].append({"id": str(alt).split("#")[-1], "status": status, "checks": checks})
    return result
