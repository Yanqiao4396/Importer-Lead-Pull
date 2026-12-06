"""Step 1: ordered web-search query plan (used only when sources.search_api.use_for_discovery is on). HS 9403 first, then product terms, then lower-priority goods.
Product x city pairs come from seed_cities and are only another way to reach pages (no quotas)."""
from __future__ import annotations

from ..context import RunContext
from ..models import Query


def build_queries(ctx: RunContext) -> list[Query]:
    qp = ctx.cfg.query_plan
    out: list[Query] = []
    rank = 0
    for hs in qp.hs_first:
        rank += 1
        out.append(Query(kind="hs", value=hs, priority_rank=rank))
    for term in qp.product_terms:
        rank += 1
        out.append(Query(kind="product", value=term, priority_rank=rank))
    for term in qp.product_terms:
        for city in qp.seed_cities:
            c, _, st = city.partition(",")
            rank += 1
            out.append(Query(kind="product_city", value=term, seed_city=c.strip(), seed_state=st.strip() or None,
                             priority_rank=rank))
    for term in qp.lower_priority_terms:
        rank += 1
        out.append(Query(kind="lower_priority", value=term, priority_rank=rank))
    return out


def run(ctx: RunContext) -> None:
    qs = build_queries(ctx)
    ctx.store.set_queries(ctx.run_id, [q.model_dump() for q in qs])
    ctx.store.update_stats(ctx.run_id, queries=len(qs))
    ctx.log.event("query_plan", n=len(qs))
    ctx.log.say(f"Step 1: {len(qs)} queries planned.")
