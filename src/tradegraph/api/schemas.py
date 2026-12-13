"""Pydantic v2 request schemas for the TradeGraph HTTP API."""

from __future__ import annotations

from datetime import date
from decimal import Decimal, ROUND_HALF_UP
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from tradegraph.optimization.counterfactual_service import CounterfactualSpec
from tradegraph.optimization.export_service import ExportSpec
from tradegraph.optimization.hs_classifier_service import HsClassifySpec
from tradegraph.optimization.regime_advisor_service import RegimeAdvisorSpec
from tradegraph.optimization.service import MaterialInput, ShipmentSpec
from tradegraph.optimization.temporary_import_service import TemporaryImportSpec


_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class MaterialPayload(BaseModel):
    hs_code: str = Field(..., min_length=4, description="Material HS8/HS6 code (e.g. 7208.54.10)")
    non_originating: bool = True
    origin_country: str | None = Field(default=None, description="ISO-2 or KB slug for regional cumulation (e.g. JP)")
    origin_proof_verified: bool | None = Field(default=None, description="True if partner origin proof is verified")

    def to_domain(self) -> MaterialInput:
        return MaterialInput(
            hs_code=self.hs_code.strip(),
            non_originating=self.non_originating,
            origin_country=self.origin_country.strip() if self.origin_country else None,
            origin_proof_verified=self.origin_proof_verified,
        )


class ShipmentRequestBase(BaseModel):
    hs_code: str = Field(..., min_length=4, description="Target product HS8 code (e.g. 7209.26.10)")
    dispatch_country: str = Field(..., min_length=2, description="Exporting country ISO-2 or KB slug (e.g. TH, CN, JP)")
    destination_country: str = Field(default="ID", description="Destination country (currently ID / indonesia)")
    as_of_date: str = Field(default="2025-09-15", description="Assessment date YYYY-MM-DD")
    incoterm: Literal["CIF", "CFR", "FOB"] = Field(default="CIF", description="Valuation Incoterms basis (CIF, CFR/CNF, or FOB)")
    invoice_value: Decimal | None = Field(default=None, ge=0, description="Goods value in chosen Incoterm")
    freight_value: Decimal | None = Field(default=None, ge=0, description="International freight cost (used when deriving CIF from FOB)")
    insurance_value: Decimal | None = Field(default=None, ge=0, description="Insurance cost (optional; 0.5% PMK 144/2022 default when enabled)")
    use_default_customs_insurance: bool = Field(default=False, description="Apply Indonesian Customs default 0.5% insurance (PMK 144/2022)")
    cif_value: Decimal | None = Field(default=None, ge=0, description="Customs CIF value")
    currency: str = Field(default="USD", min_length=3, max_length=6)
    has_api: bool = Field(default=True, description="True if importer holds API-P or API-U (PPh 22 = 2.5% vs 7.5%)")
    api_type: str | None = Field(default=None, description="Optional importer API kind: API-P or API-U")
    materials: list[MaterialPayload] = Field(default_factory=list)
    rvc_percent: Decimal | None = Field(default=None, ge=0, le=100)
    wo_confirmed: bool | None = None
    process_kind: str | None = None
    process_satisfied: bool | None = None
    de_minimis_fob: tuple[Decimal, Decimal] | None = Field(
        default=None, description="[fob_value, failed_ctc_material_value]",
    )
    de_minimis_weight: tuple[Decimal, Decimal] | None = Field(
        default=None, description="[total_product_weight, failed_ctc_material_weight]",
    )
    performed_operations: list[str] | None = None
    dv20_percent: Decimal | None = Field(default=None, ge=0, le=100)
    highest_contributor_country: str | None = None
    provided_origin_docs: list[str] = Field(default_factory=list)
    provided_lartas_docs: list[str] = Field(default_factory=list)
    include_plan: bool = False
    include_explain: bool = False

    @field_validator("as_of_date")
    @classmethod
    def _validate_date(cls, value: str) -> str:
        text = value.strip()
        if not _ISO_DATE_RE.match(text):
            raise ValueError("as_of_date must use YYYY-MM-DD format.")
        return text

    @model_validator(mode="after")
    def _derive_cif_from_incoterm(self) -> ShipmentRequestBase:
        if self.cif_value is None and self.invoice_value is not None:
            inv = self.invoice_value
            if self.incoterm == "CIF":
                self.cif_value = inv.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            elif self.incoterm == "CFR":
                ins = (
                    self.insurance_value
                    if self.insurance_value is not None
                    else (
                        (inv * Decimal("0.005")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                        if self.use_default_customs_insurance else Decimal("0.00")
                    )
                )
                self.cif_value = (inv + ins).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            elif self.incoterm == "FOB":
                fr = self.freight_value or Decimal("0.00")
                base = inv + fr
                ins = (
                    self.insurance_value
                    if self.insurance_value is not None
                    else (
                        (base * Decimal("0.005")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                        if self.use_default_customs_insurance else Decimal("0.00")
                    )
                )
                self.cif_value = (base + ins).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        return self

    def valuation_summary(self) -> dict[str, object]:
        inv = self.invoice_value if self.invoice_value is not None else self.cif_value
        fr = self.freight_value if self.incoterm == "FOB" else None
        ins = self.insurance_value
        if ins is None and self.incoterm in ("FOB", "CFR") and inv is not None and self.use_default_customs_insurance:
            base = inv + (fr or Decimal("0.00"))
            ins = (base * Decimal("0.005")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        return {
            "incoterm": self.incoterm,
            "currency": self.currency.strip().upper(),
            "invoice_value": f"{inv:.2f}" if inv is not None else None,
            "freight_value": f"{fr:.2f}" if fr is not None else None,
            "insurance_value": f"{ins:.2f}" if ins is not None else None,
            "used_default_customs_insurance": bool(
                self.use_default_customs_insurance and self.insurance_value is None and self.incoterm in ("FOB", "CFR")
            ),
            "derived_cif_value": f"{self.cif_value:.2f}" if self.cif_value is not None else None,
        }

    def to_shipment_spec(self) -> ShipmentSpec:
        return ShipmentSpec(
            hs_code=self.hs_code.strip(),
            dispatch_country=self.dispatch_country.strip(),
            destination_country=self.destination_country.strip(),
            as_of_date=self.as_of_date,
            cif_value=self.cif_value,
            currency=self.currency.strip().upper(),
            has_api=self.has_api,
            api_type=self.api_type.strip() if self.api_type else None,
            materials=tuple(m.to_domain() for m in self.materials),
            rvc_percent=self.rvc_percent,
            wo_confirmed=self.wo_confirmed,
            process_kind=self.process_kind.strip() if self.process_kind else None,
            process_satisfied=self.process_satisfied,
            de_minimis_fob=self.de_minimis_fob,
            de_minimis_weight=self.de_minimis_weight,
            performed_operations=tuple(self.performed_operations) if self.performed_operations is not None else None,
            dv20_percent=self.dv20_percent,
            highest_contributor_country=(
                self.highest_contributor_country.strip() if self.highest_contributor_country else None
            ),
            provided_origin_docs=tuple(d.strip() for d in self.provided_origin_docs if d.strip()),
            provided_lartas_docs=tuple(d.strip() for d in self.provided_lartas_docs if d.strip()),
            include_plan=self.include_plan,
            include_explain=self.include_explain,
        )


class OptimizeRequest(ShipmentRequestBase):
    agreements: list[str] | None = Field(default=None, description="Optional agreement filter (e.g. ['atiga', 'rcep'])")


class AssessRequest(ShipmentRequestBase):
    pass


class ExportRequest(BaseModel):
    hs_code: str = Field(..., min_length=4, description="Outbound product HS8 code (e.g. 8001.10.00, 8507.60.33)")
    origin_country: str = Field(default="ID", description="Exporting country (currently ID / indonesia)")
    destination_country: str = Field(..., min_length=2, description="Destination country ISO-2 or slug (e.g. JP, KR, SG, CN, AU)")
    as_of_date: str = Field(default="2025-09-15", description="Export date YYYY-MM-DD")
    incoterm: Literal["FOB", "CFR", "CIF"] = Field(default="FOB", description="Export invoice Incoterms basis (FOB, CFR/CNF, or CIF)")
    invoice_value: Decimal | None = Field(default=None, ge=0, description="Export invoice value in chosen Incoterm")
    freight_value: Decimal | None = Field(default=None, ge=0, description="Freight deducted when deriving FOB from CFR/CIF")
    insurance_value: Decimal | None = Field(default=None, ge=0, description="Insurance deducted when deriving FOB from CIF")
    fob_value: Decimal | None = Field(default=None, ge=0)
    currency: str = Field(default="USD", min_length=3, max_length=6)
    quantity_mt: Decimal | None = Field(default=None, ge=0, description="Export volume in metric tons (MT) for Bea Keluar calculation")
    reference_price_usd: Decimal | None = Field(default=None, ge=0, description="Kemendag Harga Referensi (HR) in USD/MT for tiered Bea Keluar (CPO, palm oil, cocoa)")
    export_price_usd_per_mt: Decimal | None = Field(default=None, ge=0, description="DJBC Harga Ekspor (HPE) in USD/MT for ad-valorem Bea Keluar")
    materials: list[MaterialPayload] = Field(default_factory=list)
    rvc_percent: Decimal | None = Field(default=None, ge=0, le=100)
    wo_confirmed: bool | None = None
    process_kind: str | None = None
    process_satisfied: bool | None = None
    de_minimis_fob: tuple[Decimal, Decimal] | None = None
    de_minimis_weight: tuple[Decimal, Decimal] | None = None
    performed_operations: list[str] | None = None
    transshipment_hub: str | None = Field(default=None, description="Optional intermediate hub country ISO-2 or slug (e.g. SG)")
    requires_back_to_back: bool = Field(default=False, description="True if splitting/re-exporting under Back-to-Back CO / Movement Certificate")
    third_party_invoice_country: str | None = Field(default=None, description="Optional country issuing Third-Party / Non-Party Invoice")
    provided_export_docs: list[str] = Field(default_factory=list, description="Export docs already held (pebDeclaration, eksportirTerdaftar, persetujuanEkspor, laporanSurveyorEkspor)")
    provided_origin_docs: list[str] = Field(default_factory=list, description="Outbound COO / e-SKA Preferensial forms already prepared by Indonesian exporter")
    include_explain: bool = False

    @field_validator("as_of_date")
    @classmethod
    def _validate_date(cls, value: str) -> str:
        text = value.strip()
        if not _ISO_DATE_RE.match(text):
            raise ValueError("as_of_date must use YYYY-MM-DD format.")
        return text

    @model_validator(mode="after")
    def _derive_fob_from_incoterm(self) -> ExportRequest:
        if self.fob_value is None and self.invoice_value is not None:
            inv = self.invoice_value
            if self.incoterm == "FOB":
                self.fob_value = inv.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            elif self.incoterm == "CFR":
                fr = self.freight_value or Decimal("0.00")
                self.fob_value = max(Decimal("0.00"), (inv - fr).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))
            elif self.incoterm == "CIF":
                fr = self.freight_value or Decimal("0.00")
                ins = self.insurance_value or Decimal("0.00")
                self.fob_value = max(Decimal("0.00"), (inv - fr - ins).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))
        return self

    def valuation_summary(self) -> dict[str, object]:
        inv = self.invoice_value if self.invoice_value is not None else self.fob_value
        fr = self.freight_value if self.incoterm in ("CFR", "CIF") else None
        ins = self.insurance_value if self.incoterm == "CIF" else None
        return {
            "incoterm": self.incoterm,
            "currency": self.currency.strip().upper(),
            "invoice_value": f"{inv:.2f}" if inv is not None else None,
            "freight_value": f"{fr:.2f}" if fr is not None else None,
            "insurance_value": f"{ins:.2f}" if ins is not None else None,
            "derived_fob_value": f"{self.fob_value:.2f}" if self.fob_value is not None else None,
        }

    def to_export_spec(self) -> ExportSpec:
        return ExportSpec(
            hs_code=self.hs_code.strip(),
            origin_country=self.origin_country.strip(),
            destination_country=self.destination_country.strip(),
            as_of_date=self.as_of_date,
            fob_value=self.fob_value,
            currency=self.currency.strip().upper(),
            quantity_mt=self.quantity_mt,
            reference_price_usd=self.reference_price_usd,
            export_price_usd_per_mt=self.export_price_usd_per_mt,
            materials=tuple(m.to_domain() for m in self.materials),
            rvc_percent=self.rvc_percent,
            wo_confirmed=self.wo_confirmed,
            process_kind=self.process_kind.strip() if self.process_kind else None,
            process_satisfied=self.process_satisfied,
            de_minimis_fob=self.de_minimis_fob,
            de_minimis_weight=self.de_minimis_weight,
            performed_operations=tuple(self.performed_operations) if self.performed_operations is not None else None,
            transshipment_hub=self.transshipment_hub.strip() if self.transshipment_hub else None,
            requires_back_to_back=self.requires_back_to_back,
            third_party_invoice_country=(
                self.third_party_invoice_country.strip() if self.third_party_invoice_country else None
            ),
            provided_export_docs=tuple(d.strip() for d in self.provided_export_docs if d.strip()),
            provided_origin_docs=tuple(d.strip() for d in self.provided_origin_docs if d.strip()),
            include_explain=self.include_explain,
        )


class BatchScreenRequest(BaseModel):
    mode: Literal["import", "export"] = Field(..., description="Screening direction: import (PIB) or export (PEB + Bea Keluar)")
    screening_depth: Literal["full", "fast_lartas"] = Field(
        default="fast_lartas",
        description="For import mode: 'fast_lartas' screens Lartas + MFN/FTA schedule taxes instantly; 'full' invokes OWL/HermiT RoO reasoning per row.",
    )
    include_explain: bool = Field(default=True, description="Include deduplicated primary legal citations in summary/Excel report")
    items: list[dict[str, object]] = Field(..., min_length=1, max_length=250, description="Shipment rows to screen")


class ImpactAnalyzeRequest(BaseModel):
    mode: Literal["import", "export"] = Field(..., description="Portfolio direction: import (PIB) or export (PEB + Bea Keluar)")
    baseline_date: str = Field(..., description="Baseline comparison date YYYY-MM-DD")
    target_date: str = Field(..., description="Target comparison date YYYY-MM-DD (must be > baseline_date)")
    screening_depth: Literal["fast_lartas", "full"] = Field(
        default="fast_lartas",
        description="For import mode: 'fast_lartas' compares Lartas + tariff/PMK revocations instantly; 'full' runs OWL/HermiT per row.",
    )
    include_explain: bool = Field(default=True, description="Include deduplicated primary legal citations")
    items: list[dict[str, object]] = Field(..., min_length=1, max_length=250, description="Portfolio shipment rows")

    @field_validator("baseline_date", "target_date")
    @classmethod
    def _validate_iso_date(cls, value: str) -> str:
        text = value.strip()
        if not _ISO_DATE_RE.match(text):
            raise ValueError("Dates must use YYYY-MM-DD format.")
        return text


class PersistCaseRequest(BaseModel):
    mode: Literal["import", "export"] = Field(..., description="Compliance case direction: import (PIB) or export (PEB)")
    reason: str | None = Field(default=None, description="Optional audit note recorded with the persisted snapshot")
    shipment: dict[str, object] = Field(..., description="Import OptimizeRequest or ExportRequest payload")


class MonitorScanRequest(BaseModel):
    targets: list[str] | None = Field(
        default=None,
        max_length=5,
        description="Bounded watchlist target IDs (max 5 per HTTP request, e.g. ['bea-keluar', 'lartas-ekspor'])",
    )
    portals: list[Literal["kemenkeu", "kemendag"]] | None = Field(
        default=None,
        description="Optional portal filter when targets is omitted",
    )
    custom_query: str | None = Field(default=None, min_length=2, max_length=120, description="Optional ad-hoc JDIH search query")
    custom_portal: Literal["kemenkeu", "kemendag"] = Field(default="kemenkeu")
    tahun: int | None = Field(default=None, ge=2000, le=2100)
    limit_per_target: int = Field(default=2, ge=1, le=5, description="Strict per-target scrape cap (1..5)")
    delay_seconds: float = Field(default=0.3, ge=0.0, le=5.0)
    as_of_date: str | None = Field(default=None, description="Reference date YYYY-MM-DD (defaults to today)")
    regulations: list[dict[str, object]] | None = Field(
        default=None,
        max_length=50,
        description="Optional offline replay regulation records; bypasses live JDIH network calls when provided",
    )
    generate_staging: bool = Field(default=True, description="Generate net-new delta OWL 2 DL staging Turtle and manifest patch preview")
    validate_merge: bool = Field(default=False, description="Validate trial merge against SHACL/KB compiler in memory")
    run_owl_validator: bool = Field(default=False, description="Also run Java OWLAPI/HermiT validator when validate_merge=True")

    @field_validator("as_of_date")
    @classmethod
    def _validate_optional_date(cls, value: str | None) -> str | None:
        if value is None or not value.strip():
            return None
        text = value.strip()
        if not _ISO_DATE_RE.match(text):
            raise ValueError("as_of_date must use YYYY-MM-DD format.")
        return text


class RegisterRequest(BaseModel):
    name: str = Field(..., min_length=2, max_length=120)
    email: str = Field(..., min_length=5, max_length=160)
    company: str = Field(default="", max_length=160)
    password: str = Field(..., min_length=6, max_length=128)


class LoginRequest(BaseModel):
    email: str = Field(..., min_length=5, max_length=160)
    password: str = Field(..., min_length=1, max_length=128)


class DemoLoginRequest(BaseModel):
    role: Literal["user", "admin"] = Field(default="user")


class RoleUpdateRequest(BaseModel):
    role: Literal["user", "admin"] = Field(...)


class UserRecordCreateRequest(BaseModel):
    task_mode: str = Field(..., min_length=2, max_length=40)
    title: str = Field(..., min_length=1, max_length=180)
    hs_code: str = Field(default="", max_length=24)
    partner_country: str = Field(default="", max_length=16)
    direction: str = Field(default="", max_length=24)
    summary: str = Field(default="", max_length=360)
    verdict_tone: Literal["ok", "warn", "prohibited", "info"] = Field(default="info")
    verdict_label: str = Field(default="", max_length=90)
    payload: dict[str, object] = Field(default_factory=dict)
    result: dict[str, object] = Field(default_factory=dict)
    saved: bool = Field(default=False)
    note: str = Field(default="", max_length=400)


class UserRecordUpdateRequest(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=180)
    saved: bool | None = Field(default=None)
    note: str | None = Field(default=None, max_length=400)


class DocumentPrepareRequest(BaseModel):
    mode: Literal["import", "export"] = Field(..., description="Recommendation direction: import (PIB) or export (PEB)")
    recommendation: dict[str, object] = Field(..., description="Output payload from /api/v1/optimize or /api/v1/export/evaluate")
    extra_inputs: dict[str, str] = Field(
        default_factory=dict,
        description="Optional prefill values from the caller form (e.g. rvc_percent, dv20_percent, customs_value, company_npwp)",
    )


class DocumentGenerateRequest(BaseModel):
    template_code: str = Field(..., min_length=2, max_length=120, description="KB DocumentDraftTemplate code (e.g. rcep-form-rcep)")
    fields: dict[str, str] = Field(default_factory=dict, description="User-filled and prefilled field key -> value map")
    format: Literal["docx", "html"] = Field(default="docx", description="Generated draft output format")
    custom_title: str | None = Field(default=None, max_length=240)
    requirement_reason: str | None = Field(default=None, max_length=600)


class DocumentBundleItem(BaseModel):
    template_code: str = Field(..., min_length=2, max_length=120)
    fields: dict[str, str] = Field(default_factory=dict)
    custom_title: str | None = Field(default=None, max_length=240)
    requirement_reason: str | None = Field(default=None, max_length=600)


class DocumentBundleRequest(BaseModel):
    items: list[DocumentBundleItem] = Field(..., min_length=1, max_length=20)
    hs_code: str = Field(default="shipment", max_length=40)


class TemporaryImportRequest(BaseModel):
    hs_code: str = Field(default="8413.70.11", min_length=4, description="Target product HS8 code (verified KB scope: 8413.70.11)")
    dispatch_country: str = Field(default="TH", min_length=2)
    destination_country: str = Field(default="ID", min_length=2)
    as_of_date: str = Field(default="2025-09-15")
    procedure: Literal["temporaryImport", "reExportTemporaryImport"] = Field(default="temporaryImport")
    intended_use: Literal["exhibitionUse", "conferenceUse", "commercialResaleUse"] = Field(default="exhibitionUse")
    proposed_use: Literal["exhibitionUse", "conferenceUse", "commercialResaleUse"] | None = Field(default=None)
    requested_settlement: Literal["reexportSettlement", "domesticSettlement"] = Field(default="reexportSettlement")
    settlement_ground: Literal["ordinaryCommercialTransfer", "governmentProject"] = Field(default="ordinaryCommercialTransfer")
    identifiable_for_reexport: bool = Field(default=True)
    consumed_in_use: bool = Field(default=False)
    essential_change_in_use: bool = Field(default=False)
    permit_end_date: str = Field(default="2025-10-15")
    permit_extended: bool = Field(default=False)
    exhibition_count: int = Field(default=1, ge=1, le=10)
    provided_docs: list[str] = Field(default_factory=list)
    change_approval_date: str | None = Field(default=None)
    notice_date: str | None = Field(default=None)
    realization_date: str | None = Field(default=None)
    include_plan: bool = Field(default=True)
    include_explain: bool = Field(default=True)

    @field_validator("as_of_date", "permit_end_date")
    @classmethod
    def _validate_required_iso_date(cls, value: str) -> str:
        text = value.strip()
        if not _ISO_DATE_RE.match(text):
            raise ValueError("Dates must use YYYY-MM-DD format.")
        return text

    @field_validator("change_approval_date", "notice_date", "realization_date")
    @classmethod
    def _validate_opt_iso_date(cls, value: str | None) -> str | None:
        if value is None or not value.strip():
            return None
        text = value.strip()
        if not _ISO_DATE_RE.match(text):
            raise ValueError("Optional dates must use YYYY-MM-DD format.")
        return text

    def to_spec(self) -> TemporaryImportSpec:
        return TemporaryImportSpec(
            hs_code=self.hs_code.strip(),
            dispatch_country=self.dispatch_country.strip(),
            destination_country=self.destination_country.strip(),
            as_of_date=self.as_of_date,
            procedure=self.procedure,
            intended_use=self.intended_use,
            proposed_use=self.proposed_use,
            requested_settlement=self.requested_settlement,
            settlement_ground=self.settlement_ground,
            identifiable_for_reexport=self.identifiable_for_reexport,
            consumed_in_use=self.consumed_in_use,
            essential_change_in_use=self.essential_change_in_use,
            permit_end_date=self.permit_end_date,
            permit_extended=self.permit_extended,
            exhibition_count=self.exhibition_count,
            provided_docs=tuple(d.strip() for d in self.provided_docs if d.strip()),
            change_approval_date=self.change_approval_date,
            notice_date=self.notice_date,
            realization_date=self.realization_date,
            include_plan=self.include_plan,
            include_explain=self.include_explain,
        )


class NonOriginatingCost(BaseModel):
    model_config = ConfigDict(extra="forbid")
    hs_code: str = Field(pattern=r"^(?:[0-9]{6}([0-9]{2})?|[0-9]{4}\.[0-9]{2}(\.[0-9]{2})?)$")
    value: Decimal = Field(gt=0, max_digits=18, decimal_places=2)
    weight_kg: Decimal | None = Field(default=None, gt=0, max_digits=18, decimal_places=3)


class AtigaWorksheetRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    agreement: Literal["atiga", "rcep", "acfta", "ijepa", "ikcepa", "iacepa"] = Field(default="atiga")
    hs_code: str = Field(pattern=r"^(?:[0-9]{8}|[0-9]{4}\.[0-9]{2}\.[0-9]{2})$")
    partner_country: str = Field(pattern="^[A-Z]{2}$")
    as_of_date: date
    currency: str = Field(pattern="^[A-Z]{3}$")
    fob: Decimal = Field(gt=0, max_digits=18, decimal_places=2)
    materials: list[NonOriginatingCost] = Field(max_length=100)
    valuation_closed: bool = Field(default=False, strict=True)
    total_weight_kg: Decimal | None = Field(default=None, gt=0, max_digits=18, decimal_places=3)
    weight_closed: bool = Field(default=False, strict=True)

    @model_validator(mode="after")
    def validate_costs(self):
        if sum(item.value for item in self.materials) > self.fob:
            raise ValueError("Non-originating costs exceed FOB. Check the batch and currency.")
        if self.total_weight_kg is not None:
            mat_wt = sum((item.weight_kg or Decimal(0)) for item in self.materials)
            if mat_wt > self.total_weight_kg:
                raise ValueError("Non-originating material weights exceed total product weight.")
        return self


class EvidenceClaimInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    doc_id: str = Field(..., min_length=1, max_length=64)
    doc_type: str = Field(..., min_length=2, max_length=64)
    verification_status: Literal["VERIFIED", "UNVERIFIED", "SELF_DECLARED"] = Field(default="VERIFIED")
    valid_from: str | None = Field(default=None)
    valid_until: str | None = Field(default=None)
    subject_scope: Literal["current_product", "other_product"] = Field(default="current_product")
    shipment_scope: Literal["current_shipment", "other_shipment"] = Field(default="current_shipment")
    jurisdiction: str = Field(default="jurisdictionIndonesiaCustoms", max_length=80)
    recorded_rvc_percent: Decimal | None = Field(default=None, ge=0, le=100)
    wo_confirmed: bool | None = None
    bom_material_hs: str | None = Field(default=None, max_length=20)
    bom_non_originating: bool | None = None
    issuer_label: str | None = Field(default=None, max_length=120)

    @field_validator("valid_from", "valid_until")
    @classmethod
    def _validate_doc_date(cls, value: str | None) -> str | None:
        if value is None or not value.strip():
            return None
        text = value.strip()
        if not _ISO_DATE_RE.match(text):
            raise ValueError("Document validity dates must use YYYY-MM-DD format.")
        return text


class EvidenceAuditRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    hs_code: str = Field(..., min_length=4)
    partner_country: str = Field(..., min_length=2)
    agreement: Literal["atiga", "rcep", "acfta", "ijepa", "ikcepa", "iacepa"] = Field(default="atiga")
    as_of_date: str = Field(default="2025-09-15")
    documents: list[EvidenceClaimInput] = Field(..., min_length=1, max_length=25)

    @field_validator("as_of_date")
    @classmethod
    def _validate_audit_date(cls, value: str) -> str:
        text = value.strip()
        if not _ISO_DATE_RE.match(text):
            raise ValueError("as_of_date must use YYYY-MM-DD format.")
        return text


class RooDiagnoseRequest(BaseModel):
    direction: Literal["import", "export"] = Field(default="import", description="Trade direction for RoO & BOM assessment")
    hs_code: str = Field(..., min_length=4)
    partner_country: str = Field(..., min_length=2, description="Dispatch country (import) or destination country (export)")
    as_of_date: str = Field(default="2025-09-15")
    materials: list[MaterialPayload] = Field(default_factory=list)
    rvc_percent: Decimal | None = Field(default=None, ge=0, le=100)
    wo_confirmed: bool | None = None
    process_kind: str | None = None
    process_satisfied: bool | None = None
    de_minimis_fob: tuple[Decimal, Decimal] | None = None
    de_minimis_weight: tuple[Decimal, Decimal] | None = None
    performed_operations: list[str] | None = None
    dv20_percent: Decimal | None = Field(default=None, ge=0, le=100)
    highest_contributor_country: str | None = None
    transshipment_hub: str | None = None
    requires_back_to_back: bool = False
    third_party_invoice_country: str | None = None
    agreements: list[str] | None = None
    include_explain: bool = Field(default=True)

    @field_validator("as_of_date")
    @classmethod
    def _validate_roo_date(cls, value: str) -> str:
        text = value.strip()
        if not _ISO_DATE_RE.match(text):
            raise ValueError("as_of_date must use YYYY-MM-DD format.")
        return text


class HsClassifyRequest(BaseModel):
    query_text: str = Field(default="", max_length=200)
    sector: str | None = Field(default=None)
    material_group: str | None = Field(default=None)
    processing_state: str | None = Field(default=None)
    intended_application: str | None = Field(default=None)
    as_of_date: str = Field(default="2025-09-15")
    direction: Literal["import", "export", "both"] = Field(default="both")
    top_k: int = Field(default=8, ge=1, le=15)

    @field_validator("as_of_date")
    @classmethod
    def _validate_hs_date(cls, value: str) -> str:
        text = value.strip()
        if not _ISO_DATE_RE.match(text):
            raise ValueError("as_of_date must use YYYY-MM-DD format.")
        return text

    def to_spec(self) -> HsClassifySpec:
        return HsClassifySpec(
            query_text=self.query_text.strip(),
            sector=self.sector.strip() if self.sector else None,
            material_group=self.material_group.strip() if self.material_group else None,
            processing_state=self.processing_state.strip() if self.processing_state else None,
            intended_application=self.intended_application.strip() if self.intended_application else None,
            as_of_date=self.as_of_date,
            direction=self.direction,
            top_k=self.top_k,
        )


class CounterfactualRequest(BaseModel):
    direction: Literal["import", "export"] = Field(default="import")
    hs_code: str = Field(..., min_length=4)
    partner_country: str = Field(..., min_length=2)
    as_of_date: str = Field(default="2025-09-15")
    cif_or_fob_value: Decimal = Field(default=Decimal("100000"), ge=0)
    currency: str = Field(default="USD", min_length=3, max_length=6)
    has_api: bool = Field(default=True)
    api_type: str | None = Field(default="API-P")
    materials: list[MaterialPayload] = Field(default_factory=list)
    rvc_percent: Decimal | None = Field(default=None, ge=0, le=100)
    wo_confirmed: bool | None = None
    process_kind: str | None = None
    process_satisfied: bool | None = None
    dv20_percent: Decimal | None = Field(default=None, ge=0, le=100)
    highest_contributor_country: str | None = None
    transshipment_hub: str | None = None
    requires_back_to_back: bool = False
    third_party_invoice_country: str | None = None
    max_scenarios: int = Field(default=4, ge=1, le=6)

    @field_validator("as_of_date")
    @classmethod
    def _validate_cf_date(cls, value: str) -> str:
        text = value.strip()
        if not _ISO_DATE_RE.match(text):
            raise ValueError("as_of_date must use YYYY-MM-DD format.")
        return text

    def to_spec(self) -> CounterfactualSpec:
        return CounterfactualSpec(
            direction=self.direction,
            hs_code=self.hs_code.strip(),
            partner_country=self.partner_country.strip(),
            as_of_date=self.as_of_date,
            cif_or_fob_value=self.cif_or_fob_value,
            currency=self.currency.strip().upper(),
            has_api=self.has_api,
            api_type=self.api_type.strip() if self.api_type else None,
            materials=tuple(m.to_domain() for m in self.materials),
            rvc_percent=self.rvc_percent,
            wo_confirmed=self.wo_confirmed,
            process_kind=self.process_kind.strip() if self.process_kind else None,
            process_satisfied=self.process_satisfied,
            dv20_percent=self.dv20_percent,
            highest_contributor_country=(
                self.highest_contributor_country.strip() if self.highest_contributor_country else None
            ),
            transshipment_hub=self.transshipment_hub.strip() if self.transshipment_hub else None,
            requires_back_to_back=self.requires_back_to_back,
            third_party_invoice_country=(
                self.third_party_invoice_country.strip() if self.third_party_invoice_country else None
            ),
            max_scenarios=self.max_scenarios,
        )


class RegimeConfigureRequest(BaseModel):
    hs_code: str = Field(default="7209.26.10", min_length=4)
    as_of_date: str = Field(default="2025-09-15")
    direction: Literal["import", "export"] = Field(default="import")
    trade_purpose: Literal[
        "local_consumption",
        "commercial_trading",
        "manufacturing_local_sale",
        "exhibition_event",
        "temporary_project_testing",
        "manufacturing_for_export",
        "industrial_bonded_zone",
        "outbound_export",
    ] = Field(default="manufacturing_for_export")
    reexport_plan: Literal[
        "NO_REEXPORT",
        "SAME_CONDITION_REEXPORT",
        "PROCESSED_EXPORT",
        "OUTBOUND_EXPORT",
    ] = Field(default="PROCESSED_EXPORT")
    company_license: Literal["API-P", "API-U", "KITE_HOLDER", "KB_OPERATOR", "NONE"] = Field(default="API-P")
    identifiable_for_reexport: bool = Field(default=True)
    consumed_in_use: bool = Field(default=False)
    essential_change_in_use: bool = Field(default=False)
    customs_value_usd: Decimal = Field(default=Decimal("100000"), ge=0)
    has_fta_partner: bool = Field(default=True)

    @field_validator("as_of_date")
    @classmethod
    def _validate_reg_date(cls, value: str) -> str:
        text = value.strip()
        if not _ISO_DATE_RE.match(text):
            raise ValueError("as_of_date must use YYYY-MM-DD format.")
        return text

    def to_spec(self) -> RegimeAdvisorSpec:
        return RegimeAdvisorSpec(
            hs_code=self.hs_code.strip(),
            as_of_date=self.as_of_date,
            direction=self.direction,
            trade_purpose=self.trade_purpose,
            reexport_plan=self.reexport_plan,
            company_license=self.company_license,
            identifiable_for_reexport=self.identifiable_for_reexport,
            consumed_in_use=self.consumed_in_use,
            essential_change_in_use=self.essential_change_in_use,
            customs_value_usd=self.customs_value_usd,
            has_fta_partner=self.has_fta_partner,
        )
