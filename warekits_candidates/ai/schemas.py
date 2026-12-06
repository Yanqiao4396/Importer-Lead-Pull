"""AI output schemas, defined once in pydantic. The JSON schema sent to the model is written out by
hand to stay inside what structured outputs accept (no titles, no length limits)."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, model_validator

from ..models import ConsigneeType, ExclusionReason, GoodsCategory

Confidence = Literal["high", "medium", "low"]


class ConsigneeOut(BaseModel):
    consignee_type: ConsigneeType
    confidence: Confidence
    evidence: list[str]
    note: str


class ClassifyOut(BaseModel):
    goods_category: GoodsCategory
    exclusion_reason: ExclusionReason
    closed: bool
    products: str
    confidence: Confidence
    evidence: list[str]
    note: str

    @model_validator(mode="after")
    def _closed_rule(self):
        if self.closed and self.exclusion_reason != "permanently_closed":
            raise ValueError("closed = true requires exclusion_reason = permanently_closed")
        if self.exclusion_reason == "permanently_closed" and not self.closed:
            raise ValueError("exclusion_reason = permanently_closed requires closed = true")
        return self


class WebsiteOut(BaseModel):
    match: Literal["same", "different", "uncertain"]
    domain: str | None
    matched_on: list[Literal["address", "city", "products", "name", "phone"]]
    directory_confirms: bool
    confidence: Confidence
    evidence: list[str]


def _obj(props: dict, required: list[str] | None = None) -> dict:
    return {"type": "object", "properties": props, "required": required or list(props),
            "additionalProperties": False}


_STR = {"type": "string"}
_EVID = {"type": "array", "items": _STR}
_CONF = {"type": "string", "enum": ["high", "medium", "low"]}

JSON_SCHEMAS: dict[str, dict] = {
    "consignee": _obj({
        "consignee_type": {"type": "string", "enum": ["own", "forwarder", "3PL", "unknown"]},
        "confidence": _CONF, "evidence": _EVID, "note": _STR}),
    "classify": _obj({
        "goods_category": {"type": "string", "enum": ["furniture_9403", "other_bulky", "general_wholesale",
                                                      "small_parcel", "unknown"]},
        "exclusion_reason": {"type": "string", "enum": [
            "none", "third_party_logistics", "freight_forwarder", "customs_broker", "national_retailer",
            "marketplace", "small_parcel_ecommerce", "raw_material_manufacturer", "foreign_consignee",
            "permanently_closed"]},
        "closed": {"type": "boolean"}, "products": _STR, "confidence": _CONF, "evidence": _EVID,
        "note": _STR}),
    "website": _obj({
        "match": {"type": "string", "enum": ["same", "different", "uncertain"]},
        "domain": {"anyOf": [_STR, {"type": "null"}]},
        "matched_on": {"type": "array", "items": {"type": "string",
                                                  "enum": ["address", "city", "products", "name", "phone"]}},
        "directory_confirms": {"type": "boolean"}, "confidence": _CONF, "evidence": _EVID}),
}

MODELS: dict[str, type[BaseModel]] = {"consignee": ConsigneeOut, "classify": ClassifyOut, "website": WebsiteOut}
