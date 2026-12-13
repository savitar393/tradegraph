"""Cost and weight screening for a single FTA import batch. No assertion of origin or entitlement."""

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
        raise ValueError("Incomplete valuation or weight scope")
    query = prepare_local_query(definition.sparql, "SelectQuery")
    row, = facts.query(query, initBindings=bindings)
    if row.unit != TG.percentUnit or row.value.datatype != XSD.decimal:
        raise ValueError("Expected a decimal percentage")
    return Decimal(str(row.value))


def _number(value: Decimal) -> str:
    return format(value.normalize(), "f")


def screen_fta_costs(
    optimizer: MultiFtaOptimizer, *, agreement: str = "atiga", hs_code: str, partner_country: str,
    as_of_date: date, currency: str, fob: Decimal, materials: list[dict], valuation_closed: bool,
    total_weight_kg: Decimal | None = None, weight_closed: bool = False,
) -> dict:
    kb = optimizer.kb
    owl = kb.dataset.graph(kb.owl_projection_ref)
    agr_slug = agreement.strip().lower()
    agr_iri = TG[agr_slug]
    target = hs_code.replace(".", "")
    vnm = sum((item["value"] for item in materials), Decimal(0))
    total_mat_weight = sum(((item.get("weight_kg") or Decimal(0)) for item in materials), Decimal(0))
    result = {
        "kb_version": kb.snapshot.version, "kb_sha256": kb.snapshot.sha256,
        "agreement": agr_slug,
        "hs_code": hs_code, "partner_country": partner_country, "as_of_date": as_of_date.isoformat(),
        "currency": currency, "fob": _number(fob), "vnm": _number(vnm),
        "total_weight_kg": _number(total_weight_kg) if total_weight_kg is not None else None,
        "material_weight_kg": _number(total_mat_weight) if total_weight_kg is not None else None,
        "status": "OUT_OF_COVERAGE", "alternatives": [], "citations": [], "rvc_percent": None,
        "supports_weight_de_minimis": False,
    }
    if (agr_iri, RDF.type, TG.TradeAgreement) not in owl:
        return result
    definition = kb.query_catalog.get("fta-worksheet") or kb.query_catalog["atiga-worksheet"]
    try:
        code = optimizer.resolve_hs_iri(hs_code)
        dispatch = optimizer.resolve_country_iri(partner_country)
    except ValueError:
        return result
    bindings = {
        "code": code, "dispatch": dispatch, "fob": Literal(fob),
        "at": Literal(f"{as_of_date.isoformat()}T00:00:00+07:00", datatype=XSD.dateTime),
    }
    if "agreement" in definition.parameters:
        bindings["agreement"] = agr_iri
    query = prepare_local_query(definition.sparql, "SelectQuery")
    rows = list(owl.query(query, initBindings=bindings))
    if len({row.psr for row in rows}) != 1:
        return result

    sources = set(owl.objects(rows[0].psr, TG.hasSourceClause))
    sources.update(owl.objects(agr_iri, TG.hasSourceClause))
    definitions = kb.dataset.graph(kb.definitions_graph_ref)
    if agr_slug == "atiga" and "atiga-worksheet" in kb.query_catalog:
        sources.update(definitions.objects(URIRef(kb.query_catalog["atiga-worksheet"].iri), TG.hasSourceClause))
    has_weight_band = False
    for row in rows:
        if row.band:
            sources.update(owl.objects(row.band, TG.hasSourceClause))
        wband = getattr(row, "weightBand", None)
        if wband:
            has_weight_band = True
            sources.update(owl.objects(wband, TG.hasSourceClause))
    result["supports_weight_de_minimis"] = has_weight_band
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
    if weight_closed and total_weight_kg is not None and total_weight_kg > 0:
        facts.add((_SHEET, TG.weightScopeClosed, Literal(True)))
        facts.add((_SHEET, TG.totalProductWeight, Literal(total_weight_kg)))

    # Ratios may recur. Compare exact monetary and weight ceilings, never the displayed percentage.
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
                    check.update(
                        minimum=str(row.minimum),
                        limit=str(row.vnmLimit),
                        margin=_number(margin),
                        status="WITHIN_LIMIT" if margin >= 0 else "OVER_LIMIT",
                    )
                elif row.digits and not row.restricted.toPython():
                    width = int(row.digits)
                    failed = [
                        i for i, item in enumerate(materials, 1)
                        if item["hs_code"].replace(".", "")[:width] == target[:width]
                    ]
                    cost = sum((materials[i - 1]["value"] for i in failed), Decimal(0))
                    val_ok: bool | None = None
                    wt_ok: bool | None = None

                    if row.failedLimit is not None:
                        facts.set((_SHEET, TG.failedCtcMaterialValue, Literal(cost)))
                        share = _percent(kb, facts, "atiga-failed-ctc-share")
                        val_margin = Decimal(str(row.failedLimit)) - cost
                        val_ok = val_margin >= 0
                        check.update(
                            maximum=str(row.maximum),
                            limit=str(row.failedLimit),
                            failed_rows=failed,
                            failed_value=_number(cost),
                            share_percent=_number(share),
                            margin=_number(val_margin),
                        )
                    else:
                        check.update(failed_rows=failed, failed_value=_number(cost))

                    wmax = getattr(row, "weightMaximum", None)
                    if wmax is not None:
                        wmax_dec = Decimal(str(wmax))
                        check["weight_maximum"] = _number(wmax_dec)
                        if weight_closed and total_weight_kg is not None and total_weight_kg > 0:
                            failed_wt = sum(((materials[i - 1].get("weight_kg") or Decimal(0)) for i in failed), Decimal(0))
                            wt_limit = total_weight_kg * wmax_dec / Decimal(100)
                            facts.set((_SHEET, TG.failedCtcMaterialWeight, Literal(failed_wt)))
                            wt_share = _percent(kb, facts, "failed-ctc-weight-share")
                            wt_margin = wt_limit - failed_wt
                            wt_ok = wt_margin >= 0
                            check.update(
                                weight_limit=_number(wt_limit),
                                failed_weight=_number(failed_wt),
                                weight_share_percent=_number(wt_share),
                                weight_margin=_number(wt_margin),
                                weight_status="WITHIN_LIMIT" if wt_ok else "OVER_LIMIT",
                            )

                    if not failed:
                        check["status"] = "WITHIN_LIMIT"
                        check["satisfied_basis"] = "direct_ctc"
                    elif val_ok is not None and wt_ok is not None:
                        check["status"] = "WITHIN_LIMIT" if (val_ok or wt_ok) else "OVER_LIMIT"
                        check["satisfied_basis"] = (
                            "both" if (val_ok and wt_ok) else "value" if val_ok else "weight" if wt_ok else None
                        )
                    elif val_ok is not None:
                        check["status"] = "WITHIN_LIMIT" if val_ok else "OVER_LIMIT"
                        check["satisfied_basis"] = "value" if val_ok else None
                    elif wt_ok is not None:
                        check["status"] = "WITHIN_LIMIT" if wt_ok else "OVER_LIMIT"
                        check["satisfied_basis"] = "weight" if wt_ok else None
                    elif wmax is not None:
                        # Chapter is eligible for weight-based De Minimis only (e.g. IJEPA Ch. 50-63), awaiting weight scope.
                        check["status"] = "REVIEW"
                    else:
                        # No De Minimis band covers this chapter and failed materials exist.
                        check["status"] = "OVER_LIMIT"
                else:
                    # WO, processing requirements, and PSR exclusions need independent evidence.
                    continue
            statuses = {check["status"] for check in checks}
            status = "OVER_LIMIT" if "OVER_LIMIT" in statuses else "REVIEW" if "REVIEW" in statuses else "WITHIN_LIMIT"
            result["alternatives"].append({"id": str(alt).split("#")[-1], "status": status, "checks": checks})
    return result


def screen_atiga_costs(
    optimizer: MultiFtaOptimizer, *, hs_code: str, partner_country: str, as_of_date: date,
    currency: str, fob: Decimal, materials: list[dict], valuation_closed: bool,
    agreement: str = "atiga", total_weight_kg: Decimal | None = None, weight_closed: bool = False,
) -> dict:
    return screen_fta_costs(
        optimizer,
        agreement=agreement,
        hs_code=hs_code,
        partner_country=partner_country,
        as_of_date=as_of_date,
        currency=currency,
        fob=fob,
        materials=materials,
        valuation_closed=valuation_closed,
        total_weight_kg=total_weight_kg,
        weight_closed=weight_closed,
    )
