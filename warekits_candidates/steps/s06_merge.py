"""Step 6: merge spellings of the same company. Join on shared address, shared confirmed website, or a
name listed in the other record's permutations at the same address. Never on name similarity alone."""
from __future__ import annotations

from rapidfuzz import fuzz

from ..context import RunContext
from ..models import Candidate, ContainerEvidence
from ..util.address import split_address
from ..util.normalize import norm_address, norm_domain, norm_name


def _addr_key(c: Candidate) -> str:
    return norm_address(c.address, c.zip)


def _perm_keys(c: Candidate) -> set[tuple[str, str]]:
    out = set()
    for p in c.name_permutations:
        sa = split_address(p.address)
        k = norm_address(sa.street, sa.zip)
        if k:
            out.add((norm_name(p.name), k))
    return out


def should_join(a: Candidate, b: Candidate) -> str | None:
    ka, kb = _addr_key(a), _addr_key(b)
    if ka and ka == kb:
        return "address"
    da, db = norm_domain(a.website), norm_domain(b.website)
    if da and da == db:
        return "website"
    if kb and (norm_name(a.company), kb) in _perm_keys(b) or ka and (norm_name(b.company), ka) in _perm_keys(a):
        return "permutation"
    return None


def _merge_evidence(a: ContainerEvidence, b: ContainerEvidence) -> ContainerEvidence:
    ev = ContainerEvidence(bols=a.bols + b.bols)
    for x in ev.bols:
        if x.size_ft:
            ev.sizes[f"{x.size_ft}ft"] = ev.sizes.get(f"{x.size_ft}ft", 0) + 1
        if x.weight_kg is not None:
            ev.weights_kg.append(x.weight_kg)
        if x.bill_type:
            ev.bill_types[x.bill_type] = ev.bill_types.get(x.bill_type, 0) + 1
        if x.service_type:
            ev.service_types[x.service_type] = ev.service_types.get(x.service_type, 0) + 1
    ev.n_bols = len(ev.bols)
    return ev


def _uniq(xs: list[str], key=lambda s: s) -> list[str]:
    seen, out = set(), []
    for x in xs:
        k = key(x)
        if x and k not in seen:
            seen.add(k)
            out.append(x)
    return out


def merge_into(p: Candidate, s: Candidate) -> None:
    """Fold secondary s into primary p. Counts are summed across distinct profile pages only."""
    new_pages = [u for u in s.profile_urls if u not in p.profile_urls]
    if new_pages:
        p.total_shipments = (p.total_shipments or 0) + (s.total_shipments or 0) \
            if (p.total_shipments is not None or s.total_shipments is not None) else None
        for f in ("shipments_12m", "shipments_90d"):
            a, b = getattr(p, f), getattr(s, f)
            setattr(p, f, None if a is None or b is None else a + b)
    p.profile_urls = _uniq(p.profile_urls + s.profile_urls)
    main = norm_name(p.company)
    p.aka_names = [x for x in _uniq(p.aka_names + [s.company] + s.aka_names, norm_name) if norm_name(x) != main]
    p.last_shipment = max(p.last_shipment or "", s.last_shipment or "")
    p.first_shipment = min(x for x in [p.first_shipment, s.first_shipment] if x) if (p.first_shipment or s.first_shipment) else ""
    p.top_hs_codes = _uniq(p.top_hs_codes + s.top_hs_codes)[:5]
    p.top_suppliers = _uniq(p.top_suppliers + s.top_suppliers, norm_name)[:3]
    p.top_origins = _uniq(p.top_origins + s.top_origins)
    p.bol_rows = p.bol_rows + s.bol_rows
    p.container_evidence = _merge_evidence(p.container_evidence, s.container_evidence)
    p.commodity_texts = (p.commodity_texts + s.commodity_texts)[:25]
    p.name_permutations = p.name_permutations + [x for x in s.name_permutations if x not in p.name_permutations]
    p.contact_fields_present = p.contact_fields_present or s.contact_fields_present
    if not p.website and s.website:
        p.website, p.identity_confirmed, p.identity_source = s.website, s.identity_confirmed, s.identity_source
    if s.exclusion_reason != "none" and p.exclusion_reason == "none":
        p.exclusion_reason, p.closed, p.closed_evidence = s.exclusion_reason, s.closed, s.closed_evidence
    for code in s.note_codes:
        if code.startswith("counts blank"):
            p.add_note(code)
    if s.needs_review:
        for r in s.review_reasons:
            p.add_review(r)
    s.status, s.merged_into = "merged", p.candidate_id


def merge(ctx: RunContext, statuses: set[str]) -> int:
    cs = [c for c in ctx.candidates(statuses)]
    parent = {c.candidate_id: c.candidate_id for c in cs}
    by_id = {c.candidate_id: c for c in cs}

    def find(x: str) -> str:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    joined_pairs = set()
    for i, a in enumerate(cs):
        for b in cs[i + 1:]:
            why = should_join(a, b)
            if why:
                parent[find(a.candidate_id)] = find(b.candidate_id)
                joined_pairs.add(frozenset((a.candidate_id, b.candidate_id)))
                ctx.log.event("merge", a=a.company, b=b.company, key=why)
            else:
                sim = fuzz.token_sort_ratio(norm_name(a.company), norm_name(b.company))
                if sim >= ctx.cfg.scoring.merge_review_similarity:
                    msg = f"Similar names not merged (no shared address or website): '{a.company}' / '{b.company}' ({sim:.0f})"
                    ctx.log.event("merge_review", a=a.company, b=b.company, similarity=sim)
                    if msg not in ctx.review:
                        ctx.review.append(msg)
    groups: dict[str, list[Candidate]] = {}
    for c in cs:
        groups.setdefault(find(c.candidate_id), []).append(c)
    merged = 0
    for members in groups.values():
        if len(members) < 2:
            continue
        members.sort(key=lambda c: c.total_shipments or 0, reverse=True)
        primary = members[0]
        for s in members[1:]:
            merge_into(primary, s)
            merged += 1
            ctx.save(s)
        ctx.save(primary)
    return merged


def run(ctx: RunContext) -> None:
    n = merge(ctx, {"parsed"})
    ctx.store.update_stats(ctx.run_id, merged=n)
    ctx.log.say(f"Step 6: merged {n} record(s) into others.")
