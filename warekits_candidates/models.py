"""Records: the 22-column output row, the internal Candidate, page and BOL records."""
from __future__ import annotations

import uuid
from typing import Any, Literal

from pydantic import BaseModel, Field

SHEET_COLUMNS: list[str] = [
    "collected_date", "company", "aka_names", "address", "city", "state", "website",
    "trade_profile_url", "source", "total_shipments", "shipments_12m", "shipments_90d",
    "last_shipment", "top_hs_codes", "products", "top_origins", "top_suppliers",
    "container_profile", "consignee_type", "screen_score", "priority", "notes",
]
NUMERIC_COLUMNS = {"total_shipments", "shipments_12m", "shipments_90d", "screen_score"}
MULTI_SEP = "; "

GoodsCategory = Literal["furniture_9403", "other_bulky", "general_wholesale", "small_parcel", "unknown"]
ExclusionReason = Literal[
    "none", "third_party_logistics", "freight_forwarder", "customs_broker", "national_retailer",
    "marketplace", "small_parcel_ecommerce", "raw_material_manufacturer", "foreign_consignee",
    "permanently_closed",
]
ConsigneeType = Literal["own", "forwarder", "3PL", "unknown"]

# Status lifecycle. Active: discovered -> fetched -> parsed -> researched -> written.
ACTIVE = {"discovered", "fetched", "parsed", "researched"}
TERMINAL = {"written", "duplicate", "merged", "blocked", "source_blocked", "robots_disallowed",
            "not_company", "fetch_failed", "parse_failed"}


class PageRecord(BaseModel):
    url: str
    status: int | None = None
    headers: dict[str, str] = Field(default_factory=dict)
    text: str = ""
    html: str = ""
    fetched_at: str = ""
    via: Literal["plain_http", "browser", "fixture", "licensed_api"] = "plain_http"
    block_detected: bool = False
    block_reason: str = ""
    not_company: bool = False
    freshness: Literal["live", "stale", "unknown"] = "unknown"
    from_cache: bool = False


class Party(BaseModel):
    name: str = ""
    address: str = ""
    country: str = ""


class Container(BaseModel):
    number: str = ""
    size_ft: int | None = None
    iso_type: str = ""
    length_raw: str = ""
    load_status: str = ""
    service_type: str = ""
    cargo_description: str = ""


class BolRow(BaseModel):
    run_date: str = ""
    master_bol: str = ""
    house_bol: str = ""
    bill_type: str = ""          # master | house | regular | unknown
    carrier: str = ""
    vessel: str = ""
    arrival_date: str = ""
    us_port: str = ""
    foreign_port: str = ""
    origin_country: str = ""
    place_of_receipt: str = ""
    quantity: str = ""
    weight_kg: float | None = None
    service_type: str = ""
    shipper: str = ""
    consignee: str = ""
    notify_party: str = ""
    commodity: str = ""


class SampleBol(BaseModel):
    arrival_date: str = ""
    master_bol: str = ""
    house_bol: str = ""
    bill_type: str = ""
    weight_kg: float | None = None
    volume: str = ""
    transport_mode: str = ""
    foreign_port: str = ""
    origin_country: str = ""
    shipper: Party | None = None
    consignee: Party | None = None
    notify_party: Party | None = None
    commodity: str = ""
    containers: list[Container] = Field(default_factory=list)
    hs_codes: list[str] = Field(default_factory=list)


class AssociatedCompany(BaseModel):
    name: str
    recent_shipment: str = ""
    total_records: int | None = None


class NamePermutation(BaseModel):
    name: str
    address: str = ""


class BolEvidence(BaseModel):
    source: Literal["row", "sample"]
    size_ft: int | None = None
    weight_kg: float | None = None
    n_containers: int = 1
    bill_type: str = ""
    service_type: str = ""


class ContainerEvidence(BaseModel):
    sizes: dict[str, int] = Field(default_factory=dict)
    weights_kg: list[float] = Field(default_factory=list)
    bill_types: dict[str, int] = Field(default_factory=dict)
    service_types: dict[str, int] = Field(default_factory=dict)
    n_bols: int = 0
    bols: list[BolEvidence] = Field(default_factory=list)


class AiResult(BaseModel):
    model: str = ""
    input_hash: str = ""
    raw: Any = None
    valid: bool = False
    fallback: bool = True
    reason: str = ""


class Candidate(BaseModel):
    candidate_id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    run_id: str
    status: str = "discovered"
    status_detail: str = ""

    # --- Sheet fields (A-V) ---
    collected_date: str = ""
    company: str = ""
    aka_names: list[str] = Field(default_factory=list)
    address: str = ""
    city: str = ""
    state: str = ""
    zip: str = ""
    country: str = ""
    website: str = ""
    trade_profile_url: str = ""
    source: str = ""
    total_shipments: int | None = None
    shipments_12m: int | None = None
    shipments_90d: int | None = None
    last_shipment: str = ""
    top_hs_codes: list[str] = Field(default_factory=list)
    products: str = ""
    top_origins: list[str] = Field(default_factory=list)
    top_suppliers: list[str] = Field(default_factory=list)
    container_profile: str = "unknown"
    consignee_type: ConsigneeType = "unknown"
    screen_score: int | None = None
    priority: str = ""
    notes: str = ""

    # --- internal evidence ---
    profile_urls: list[str] = Field(default_factory=list)
    discovered_via: str = ""
    page_fetched_at: str = ""
    page_fetch_via: str = ""
    page_freshness: str = "unknown"
    first_shipment: str = ""
    records_30d: int | None = None
    consignee_records: int | None = None
    notify_party_records: int | None = None
    bol_rows: list[BolRow] = Field(default_factory=list)
    sample_bol: SampleBol | None = None
    associated_companies: list[AssociatedCompany] = Field(default_factory=list)
    name_permutations: list[NamePermutation] = Field(default_factory=list)
    contact_fields_present: bool = False
    container_evidence: ContainerEvidence = ContainerEvidence()
    commodity_texts: list[str] = Field(default_factory=list)

    goods_category: GoodsCategory = "unknown"
    exclusion_reason: ExclusionReason = "none"
    closed: bool = False
    closed_evidence: str = ""
    identity_confirmed: bool = False
    identity_source: Literal["website", "directory", "none"] = "none"
    identity_evidence: list[str] = Field(default_factory=list)
    website_text_hash: str = ""
    classified_with_website_hash: str = ""

    score_parts: dict[str, int] = Field(default_factory=dict)
    caps_applied: list[str] = Field(default_factory=list)
    ai_results: dict[str, AiResult] = Field(default_factory=dict)
    needs_review: bool = False
    review_reasons: list[str] = Field(default_factory=list)
    note_codes: list[str] = Field(default_factory=list)
    merged_into: str = ""
    duplicate_key: str = ""

    def add_review(self, reason: str) -> None:
        self.needs_review = True
        if reason not in self.review_reasons:
            self.review_reasons.append(reason)

    def add_note(self, code: str) -> None:
        if code not in self.note_codes:
            self.note_codes.append(code)

    def to_row(self) -> dict[str, Any]:
        """The 22 output values, keyed by column name. Numbers stay numbers; blanks are ''."""
        def num(v: int | None):
            return "" if v is None else v
        return {
            "collected_date": self.collected_date,
            "company": self.company,
            "aka_names": MULTI_SEP.join(self.aka_names),
            "address": self.address,
            "city": self.city,
            "state": self.state,
            "website": self.website,
            "trade_profile_url": self.trade_profile_url,
            "source": self.source,
            "total_shipments": num(self.total_shipments),
            "shipments_12m": num(self.shipments_12m),
            "shipments_90d": num(self.shipments_90d),
            "last_shipment": self.last_shipment,
            "top_hs_codes": MULTI_SEP.join(self.top_hs_codes),
            "products": self.products,
            "top_origins": MULTI_SEP.join(self.top_origins),
            "top_suppliers": MULTI_SEP.join(self.top_suppliers[:3]),
            "container_profile": self.container_profile,
            "consignee_type": self.consignee_type,
            "screen_score": num(self.screen_score),
            "priority": self.priority,
            "notes": self.notes,
        }


class Query(BaseModel):
    kind: Literal["hs", "product", "product_city", "lower_priority"]
    value: str
    seed_city: str | None = None
    seed_state: str | None = None
    priority_rank: int


class DiscoveredUrl(BaseModel):
    url: str
    adapter: str
    query: str = ""
    found_at: str = ""
    title: str = ""
