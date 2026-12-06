"""Step 5: consignee type (own / forwarder / 3PL / unknown). Deterministic shortcuts first, then AI."""
from __future__ import annotations

from ..ai.schemas import ConsigneeOut
from ..context import RunContext
from ..models import Candidate
from ..util.address import split_address
from ..util.normalize import norm_address, norm_name


def company_address_line(c: Candidate) -> str:
    return " ".join(x for x in [c.address, c.city, c.state, c.zip] if x)


def shortcut(c: Candidate) -> str | None:
    own_names = {norm_name(c.company), *(norm_name(a) for a in c.aka_names)}
    sb = c.sample_bol
    if sb and sb.consignee and sb.consignee.name:
        sa = split_address(sb.consignee.address)
        if norm_name(sb.consignee.name) in own_names and norm_address(sa.street, sa.zip) \
                and norm_address(sa.street, sa.zip) == norm_address(c.address, c.zip):
            return "own"
    has_consignee = any(r.consignee for r in c.bol_rows) or bool(sb and sb.consignee and sb.consignee.name)
    if not has_consignee:
        return "unknown"
    return None


def evidence(c: Candidate) -> dict:
    rows = [{"consignee": r.consignee, "notify_party": r.notify_party, "shipper": r.shipper,
             "shipper_country": r.origin_country, "bill_type": r.bill_type}
            for r in c.bol_rows[:10]]
    sb = c.sample_bol
    sample = None
    if sb:
        sample = {
            "consignee": sb.consignee.model_dump() if sb.consignee else None,
            "notify_party": sb.notify_party.model_dump() if sb.notify_party else None,
            "shipper": {"name": sb.shipper.name, "country": sb.shipper.country} if sb.shipper else None,
            "bill_type": sb.bill_type,
        }
    return {"company": c.company, "aka_names": c.aka_names, "company_address": company_address_line(c),
            "bol_rows": rows, "sample_bol": sample,
            "name_address_permutations": [p.model_dump() for p in c.name_permutations[:10]]}


def run(ctx: RunContext) -> None:
    n_ai = n_short = 0
    for c in ctx.candidates({"parsed"}):
        if c.exclusion_reason != "none":
            continue
        s = shortcut(c)
        if s is not None:
            c.consignee_type = s
            n_short += 1
            ctx.save(c)
            continue
        out, res = ctx.ai.ask("consignee", c.candidate_id, c.company, evidence(c))
        c.ai_results["consignee"] = res
        if isinstance(out, ConsigneeOut):
            c.consignee_type = "unknown" if out.confidence == "low" else out.consignee_type
        else:
            c.consignee_type = "unknown"
            if res.reason.startswith("AI error") or res.reason == "AI output invalid twice":
                c.add_review("consignee AI failed")
        n_ai += 1
        ctx.save(c)
    ctx.log.say(f"Step 5: consignee type set for {n_short + n_ai} ({n_short} without AI).")
