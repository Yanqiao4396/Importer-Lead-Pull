"""Step 4: parse fetched pages into Candidate fields plus BOL evidence."""
from __future__ import annotations

from datetime import date

from ..context import RunContext
from ..models import BolEvidence, Candidate, ContainerEvidence
from ..parsers.importinfo import (ParseError, ParsedPage, derive_akas, derive_hs_codes, derive_origins,
                                  derive_suppliers, fetched_date, guess_products, parse_importinfo_text)
from ..util.countries import ISO2


def container_evidence(p: ParsedPage) -> ContainerEvidence:
    ev = ContainerEvidence()
    for r in p.bol_rows:
        ev.bols.append(BolEvidence(source="row", weight_kg=r.weight_kg, bill_type=r.bill_type,
                                   service_type=r.service_type))
    s = p.sample
    if s:
        n = max(1, len(s.containers))
        sizes = [k.size_ft for k in s.containers] or [None]
        size = max((x for x in sizes if x), default=None)
        per = (s.weight_kg / n) if s.weight_kg else None
        service = next((k.service_type for k in s.containers if k.service_type), "")
        ev.bols.append(BolEvidence(source="sample", size_ft=size, weight_kg=per, n_containers=n,
                                   bill_type=s.bill_type, service_type=service))
    for b in ev.bols:
        if b.size_ft:
            ev.sizes[f"{b.size_ft}ft"] = ev.sizes.get(f"{b.size_ft}ft", 0) + 1
        if b.weight_kg is not None:
            ev.weights_kg.append(b.weight_kg)
        if b.bill_type:
            ev.bill_types[b.bill_type] = ev.bill_types.get(b.bill_type, 0) + 1
        if b.service_type:
            ev.service_types[b.service_type] = ev.service_types.get(b.service_type, 0) + 1
    ev.n_bols = len(ev.bols)
    return ev


def apply_parsed(c: Candidate, p: ParsedPage, hs_digits: int) -> None:
    c.company = p.company
    c.address, c.city, c.state, c.zip = p.street, p.city.title() if p.city else "", p.state, p.zip
    c.country = ISO2.get(p.country, p.country)
    if p.address_uncertain and p.address_raw:
        c.add_note("city split uncertain")
    if not p.address_raw:
        c.add_note("address not shown")
    c.total_shipments = p.total_records
    c.consignee_records, c.notify_party_records = p.consignee_records, p.notify_party_records
    c.first_shipment, c.last_shipment = p.first_shipment, p.most_recent_shipment
    c.records_30d = p.records_30d
    c.shipments_90d, c.shipments_12m = p.records_90d, p.records_12m
    c.bol_rows, c.sample_bol = p.bol_rows, p.sample
    c.associated_companies = p.associated
    c.name_permutations = p.permutations
    c.contact_fields_present = p.contact_fields_present
    c.aka_names = derive_akas(p)
    c.top_hs_codes = derive_hs_codes(p, hs_digits)
    if not c.top_hs_codes:
        c.add_note("HS codes not shown")
    c.top_suppliers = derive_suppliers(p, c.company, c.aka_names)
    fd = fetched_date(c.page_fetched_at)
    c.top_origins = derive_origins(p, fd)
    c.container_evidence = container_evidence(p)
    texts = [r.commodity for r in p.bol_rows]
    if p.sample:
        texts += [p.sample.commodity] + [k.cargo_description for k in p.sample.containers]
    c.commodity_texts = [t for t in texts if t][:25]
    c.products = guess_products(c.commodity_texts)
    _freshness_check(c, fd)


def _freshness_check(c: Candidate, fd: date | None) -> None:
    """Window counts are kept only from a live page with consistent numbers; never estimated."""
    if c.page_freshness != "live":
        c.shipments_12m = c.shipments_90d = None
        c.add_note("counts blank: page not live")
        return
    if c.shipments_12m == 0 and c.last_shipment and fd:
        try:
            if (fd - date.fromisoformat(c.last_shipment)).days <= 365:
                c.shipments_12m = c.shipments_90d = None
                c.add_note("counts blank: inconsistent")
        except ValueError:
            pass


def run(ctx: RunContext) -> None:
    ok = failed = 0
    for c in ctx.candidates({"fetched"}):
        page = ctx.store.get_page(c.trade_profile_url, ttl_days=10_000)
        if page is None:
            c.status, c.status_detail = "parse_failed", "page missing from cache"
            failed += 1
            ctx.save(c)
            continue
        try:
            p = parse_importinfo_text(page.text)
        except ParseError as e:
            c.status, c.status_detail = "parse_failed", str(e)
            failed += 1
            ctx.log.event("parse", url=c.trade_profile_url, ok=False, error=str(e))
            ctx.save(c)
            continue
        apply_parsed(c, p, ctx.cfg.scoring.hs_digits)
        if p.missing_sections:
            c.add_note(f"missing: {', '.join(p.missing_sections)}")
        c.status = "parsed"
        ok += 1
        ctx.log.event("parse", url=c.trade_profile_url, ok=True, bol_rows=len(c.bol_rows),
                      hs=c.top_hs_codes, sample=bool(c.sample_bol))
        ctx.save(c)
    ctx.store.update_stats(ctx.run_id, parsed=ok, parse_failed=failed)
    ctx.log.say(f"Step 4: parsed {ok}, failed {failed}.")
    if failed:
        ctx.review.append(f"{failed} page(s) failed to parse; raw pages are kept in the run database for fixtures.")
