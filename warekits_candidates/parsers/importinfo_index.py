"""Parse ImportInfo's location pages (state pages like /united-states/georgia and city pages like
/united-states/georgia/atlanta) for discovery.

Each page has a "Top Companies in <place>" table: the place's top US companies (consignees and notify
parties at addresses there), about 20 rows, each linking to the company's own ImportInfo page. The
"Top Foreign Companies Exporting to <place>" table is suppliers abroad, so it is not used. The full
per-city company list lives under /search, which robots.txt disallows, so only these tables are read.
"""
from __future__ import annotations

import html as htmlmod
import re
from urllib.parse import urlsplit

from pydantic import BaseModel

_H2 = re.compile(r"<h2[^>]*>(.*?)</h2>", re.S | re.I)
_ROW = re.compile(r"<tr[^>]*>(.*?)</tr>", re.S | re.I)
_CELL = re.compile(r"<td[^>]*>(.*?)</td>", re.S | re.I)
_HREF = re.compile(r'href="([^"]+)"', re.I)
_TAG = re.compile(r"<[^>]+>")


class IndexCompany(BaseModel):
    url: str
    name: str
    records: int | None = None
    records_90d: int | None = None
    last_shipment: str = ""


class IndexPage(BaseModel):
    place: str = ""                       # "Atlanta, Georgia"
    companies: list[IndexCompany] = []    # from "Top Companies in ..." only
    city_paths: list[str] = []            # other US city pages linked from this page, in page order


def _text(s: str) -> str:
    return re.sub(r"\s+", " ", htmlmod.unescape(_TAG.sub(" ", s))).strip()


def _int(s: str) -> int | None:
    s = _text(s).replace(",", "")
    return int(s) if s.isdigit() else None


def location_path(url: str) -> str:
    """'https://www.importinfo.com/united-states/georgia/atlanta' -> 'united-states/georgia/atlanta'."""
    return "/".join(s for s in urlsplit(url).path.split("/") if s).lower()


def parse_index_page(page_html: str, own_path: str) -> IndexPage:
    out = IndexPage()
    parts = _H2.split(page_html)   # [before, h2 text, section html, h2 text, section html, ...]
    for i in range(1, len(parts) - 1, 2):
        heading, section = _text(parts[i]), parts[i + 1]
        if heading.lower().startswith("top companies in "):
            out.place = heading[len("top companies in "):]
            for row in _ROW.findall(section):
                cells = _CELL.findall(row)
                if not cells:
                    continue
                m = _HREF.search(cells[0])
                if not m:
                    continue
                out.companies.append(IndexCompany(
                    url=m.group(1), name=_text(cells[0]),
                    records=_int(cells[1]) if len(cells) > 1 else None,
                    records_90d=_int(cells[2]) if len(cells) > 2 else None,
                    last_shipment=_text(cells[3]) if len(cells) > 3 else ""))
    # US city pages: /united-states/<state>/<city>. Counties are skipped; they repeat their cities.
    own = own_path.strip("/").lower()
    seen: set[str] = set()
    for href in _HREF.findall(page_html):
        p = location_path(href)
        segs = p.split("/")
        if "importinfo.com" not in href or len(segs) != 3 or segs[0] != "united-states":
            continue
        if segs[2].endswith("-county") or p == own or p in seen:
            continue
        seen.add(p)
        out.city_paths.append(p)
    return out
