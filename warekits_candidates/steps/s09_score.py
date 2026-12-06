"""Step 9: deterministic score (goods up to scoring.goods_points, activity 20, pattern 15), priority, caps, notes.
Pure functions, no network. Overrides (X, then the C cap) apply after the number."""
from __future__ import annotations

from ..config import FclTestCfg, ScoringCfg
from ..context import RunContext
from ..models import BolEvidence, Candidate, ContainerEvidence

PRIORITY_ORDER = {"A": 0, "B": 1, "C": 2, "X": 3}


def goods_points(c: Candidate, sc: ScoringCfg | None = None) -> int:
    gp = (sc or ScoringCfg()).goods_points
    return gp.model_dump().get(c.goods_category, 0)


def activity_points(s90: int | None, s12: int | None) -> int:
    # Only real counts from the company's own live ImportInfo page.
    # Never derived from last_shipment or total_shipments.
    best = 0
    if s90 is not None:
        if s90 >= 10: best = max(best, 20)
        elif s90 >= 3: best = max(best, 15)
        elif s90 >= 1: best = max(best, 8)
    if s12 is not None:
        if s12 >= 40: best = max(best, 20)
        elif s12 >= 12: best = max(best, 15)
        elif s12 >= 4: best = max(best, 8)
        elif s12 >= 1: best = max(best, 4)
    return best


def passes_fcl(b: BolEvidence, t: FclTestCfg | None) -> bool:
    if t is None:
        return False
    if t.bill_types is not None and b.bill_type not in t.bill_types:
        return False
    if t.service_types is not None and b.service_type not in t.service_types:
        return False
    if t.min_weight_kg_per_40ft is not None:
        if b.weight_kg is None or not b.size_ft:
            return False
        need = t.min_weight_kg_per_40ft * (0.5 if b.size_ft < 40 else 1.0)   # a 20ft box counts at half
        if b.weight_kg < need:
            return False
    return True


def _evidence_str(sized: list[BolEvidence]) -> str:
    if not sized:
        return "no container size shown"
    sizes = sorted({f"{b.size_ft}ft" for b in sized})
    bills = sorted({b.bill_type for b in sized if b.bill_type})
    ws = [b.weight_kg for b in sized if b.weight_kg]
    w = f", ~{round(sum(ws) / len(ws) / 1000)}t" if ws else ""
    n = f"{len(sized)} BOL" + ("s" if len(sized) != 1 else "")
    return f"{n}: {'/'.join(sizes)} {'/'.join(bills)}{w}".replace("  ", " ")


def container_label(ev: ContainerEvidence, sc: ScoringCfg) -> tuple[str, str]:
    """Returns (label, evidence string). Rules are checked in order; the first that applies wins."""
    sized = [b for b in ev.bols if b.size_ft]
    evs = _evidence_str(sized)
    t = sc.fcl_test
    if t is None:                                               # rule 1
        return "unknown", f"{evs}; fcl_test not set"
    if not sized:                                               # rule 2
        return "unknown", evs
    passing = [b for b in sized if passes_fcl(b, t)]
    big = [b for b in passing if (b.size_ft or 0) >= 40]
    if len(big) >= sc.min_bols_for_regular and len(passing) > len(sized) / 2:      # rule 3
        return "mostly 40ft FCL", evs
    house_fail = [b for b in sized if b.bill_type == "house" and not passes_fcl(b, t)]
    if passing and house_fail:                                  # rule 4
        return "mixed FCL/LCL", evs
    if not passing and len(house_fail) > len(sized) / 2:        # rule 5
        return "mostly LCL", evs
    return "unknown", evs                                       # rule 6


def pattern_points(label: str, origins: list[str], asia: set[str]) -> int:
    asian = bool(origins) and origins[0] in asia
    if label == "mostly 40ft FCL" and asian:
        return 15
    if label == "mixed FCL/LCL":
        return 8
    return 0


def score(c: Candidate, sc: ScoringCfg) -> tuple[int, str, dict[str, int], list[str], str]:
    label, evs = container_label(c.container_evidence, sc)
    parts = dict(goods=goods_points(c, sc),
                 activity=activity_points(c.shipments_90d, c.shipments_12m),
                 pattern=pattern_points(label, c.top_origins, set(sc.asia_origins)))
    total = sum(parts.values())
    prio = "A" if total >= sc.priority_a_min else "B" if total >= sc.priority_b_min else "C"
    caps: list[str] = []
    if c.exclusion_reason != "none" or c.closed:
        prio = "X"
        caps.append("excluded")
    elif prio in ("A", "B"):
        # Record every cap that applies, so the notes explain all of them.
        if not c.identity_confirmed:
            caps.append("identity_unconfirmed")
        if c.needs_review:
            caps.append("needs_review")
        if caps:
            prio = "C"
    return total, prio, parts, caps, f"{label} ({evs})"


CAP_TEXT = {"identity_unconfirmed": "identity unconfirmed", "needs_review": "needs review"}


def build_notes(c: Candidate, total: int, caps: list[str]) -> str:
    bits: list[str] = []
    if c.exclusion_reason != "none":
        bits.append(f"excluded: {c.exclusion_reason.replace('_', ' ')}")
    real_caps = [CAP_TEXT[x] for x in caps if x in CAP_TEXT]
    if real_caps:
        bits.append(f"scores {total}, capped C: {' and '.join(real_caps)}")
    bits.extend(c.note_codes)
    if c.goods_category == "unknown" and "goods data missing" not in c.note_codes:
        bits.append("goods data missing")
    if c.needs_review and c.review_reasons:
        bits.append("review: " + ", ".join(c.review_reasons))
    words = "; ".join(bits).split()
    return " ".join(words[:20])


def sort_key(c: Candidate):
    return (PRIORITY_ORDER.get(c.priority, 9), -(c.screen_score or 0), c.company.upper())


def run(ctx: RunContext) -> None:
    sc = ctx.cfg.scoring
    counts: dict[str, int] = {}
    for c in ctx.candidates({"parsed", "researched"}):
        total, prio, parts, caps, profile = score(c, sc)
        c.screen_score, c.priority, c.score_parts, c.caps_applied = total, prio, parts, caps
        c.container_profile = profile
        c.notes = build_notes(c, total, caps)
        c.status = "researched"
        counts[prio] = counts.get(prio, 0) + 1
        ctx.log.event("score", company=c.company, total=total, priority=prio, parts=parts, caps=caps)
        ctx.save(c)
    ctx.store.update_stats(ctx.run_id, priorities=counts)
    ctx.log.say(f"Step 9: scored {sum(counts.values())}: " +
                ", ".join(f"{k}={counts.get(k, 0)}" for k in "ABCX"))
