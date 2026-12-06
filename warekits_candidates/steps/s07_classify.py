"""Step 7: goods category, exclusion, closure (AI), after deterministic rules."""
from __future__ import annotations

from ..ai.schemas import ClassifyOut
from ..context import RunContext
from ..models import Candidate


def hs_category(c: Candidate) -> str | None:
    if any(h.startswith("9403") for h in c.top_hs_codes):
        return "furniture_9403"
    return None


def evidence(c: Candidate, website_text: list[dict] | None = None) -> dict:
    ev = {
        "company": c.company, "aka_names": c.aka_names, "address": c.address, "city": c.city, "state": c.state,
        "top_hs_codes": c.top_hs_codes, "commodity_and_cargo_text": c.commodity_texts[:25],
        "products_guess": c.products, "top_suppliers": c.top_suppliers, "top_origins": c.top_origins,
        "consignee_type": c.consignee_type,
        "consignee_evidence": (c.ai_results.get("consignee").raw if c.ai_results.get("consignee") else None),
        "total_records": c.total_shipments, "records_12m": c.shipments_12m, "records_90d": c.shipments_90d,
        "last_shipment": c.last_shipment,
    }
    if website_text:
        ev["website_pages"] = website_text
    return ev


def classify_one(ctx: RunContext, c: Candidate, website_text: list[dict] | None = None) -> None:
    if c.country and c.country not in ("United States", "US", "PR"):
        c.exclusion_reason = "foreign_consignee"
        c.add_note("foreign consignee")
        return
    forced = hs_category(c)
    out, res = ctx.ai.ask("classify", c.candidate_id, c.company, evidence(c, website_text))
    c.ai_results["classify"] = res
    if isinstance(out, ClassifyOut):
        c.goods_category = forced or out.goods_category
        if out.products.strip():
            c.products = out.products.strip().lower()
        if out.exclusion_reason != "none":
            if out.confidence == "low":
                c.add_review(f"possible {out.exclusion_reason.replace('_', ' ')} (low confidence)")
            else:
                c.exclusion_reason = out.exclusion_reason
                c.closed = out.closed
                if out.closed:
                    c.closed_evidence = "; ".join(out.evidence)[:300]
        if out.goods_category == "unknown" and not forced:
            c.add_note("goods data missing")
    else:
        # Fallback: category from HS codes if present, no exclusion, review, capped at C.
        c.goods_category = forced or "unknown"
        if c.goods_category == "unknown":
            c.add_note("goods data missing")
        c.add_review("classification not done by AI" if "off" in res.reason or "no model" in res.reason
                     or "AI off" in res.reason else "classification AI failed")


def run(ctx: RunContext) -> None:
    n = 0
    for c in ctx.candidates({"parsed"}):
        if c.exclusion_reason != "none":
            continue
        classify_one(ctx, c)
        n += 1
        ctx.save(c)
    ctx.log.say(f"Step 7: classified {n}.")
