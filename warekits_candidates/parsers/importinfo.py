"""Parse an ImportInfo company page from its plain text (browser innerText or util.text.html_to_text).

Sections are found by heading text and tables by their header labels, never by position.
Labels were checked on a live company page on 2026-12-05. The Shipper and Consignee blocks
of the Sample Bill of Lading were not present on that page, so their labels are matched loosely.
"""
from __future__ import annotations

import re
from collections import Counter
from datetime import date, datetime

from pydantic import BaseModel, Field

from ..models import (AssociatedCompany, BolRow, Container, NamePermutation, Party, SampleBol)
from ..util.address import split_address
from ..util.countries import ISO2, country_from_text
from ..util.normalize import fmt_hs, norm_name
from ..util.privacy import probably_person, scrub_party

H = {
    "summary": r"^Summary Information$",
    "bymonth": r"^Bills of Lading by Month",
    "register": r"^Register Now",
    "sankey": r"^Sankey Diagram",
    "assoc": r"^Associated Companies$",
    "other": r"^Other Companies Listed Alphabetically$",
    "bols": r"^\d+ Most Recent Bills of Lading$",
    "sample": r"^Sample Bill of Lading$",
    "map": r"^Map of Activity by Port$",
    "usports": r"Top US Ports$",
    "fports": r"Top Foreign Ports$",
    "perm": r"Address and Name Permutations$",
    "phone": r"Phone Numbers$",
    "email": r"Email Addresses$",
    "footer": r"^©",
}

BOL_HEADERS = ["Run Date", "Master BOL", "House BOL", "Voyage #", "Bill Type", "Carrier Code", "IMO #",
               "Vessel Name", "Arrival Date", "US Port", "Foreign Port", "Place of Receipt", "Quantity",
               "Weight", "Type of Service", "Shipper", "Consignee", "Notify Party", "Commodity"]


class ParseError(Exception):
    pass


class ParsedPage(BaseModel):
    company: str = ""
    address_raw: str = ""
    street: str = ""
    city: str = ""
    state: str = ""
    zip: str = ""
    country: str = ""
    address_uncertain: bool = False
    total_records: int | None = None
    consignee_records: int | None = None
    notify_party_records: int | None = None
    first_shipment: str = ""
    most_recent_shipment: str = ""
    records_30d: int | None = None
    records_90d: int | None = None
    records_12m: int | None = None
    associated: list[AssociatedCompany] = Field(default_factory=list)
    bol_rows: list[BolRow] = Field(default_factory=list)
    sample: SampleBol | None = None
    foreign_ports: list[tuple[str, int, str]] = Field(default_factory=list)   # port, records, recent
    us_ports: list[tuple[str, int, str]] = Field(default_factory=list)
    permutations: list[NamePermutation] = Field(default_factory=list)
    contact_fields_present: bool = False
    missing_sections: list[str] = Field(default_factory=list)


# ---------- small helpers ----------

def to_int(s: str) -> int | None:
    d = re.sub(r"[^\d]", "", s or "")
    return int(d) if d else None


_MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], start=1)}


def to_iso_date(s: str) -> str:
    """'Nov 23rd, 2026' / 'November 23rd, 2026' / '2026-11-23' -> '2026-11-23'."""
    s = (s or "").strip()
    if re.match(r"^\d{4}-\d{2}-\d{2}", s):
        return s[:10]
    m = re.match(r"^([A-Za-z]{3})[a-z]*\.?\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+(\d{4})", s)
    if m and m.group(1).lower() in _MONTHS:
        try:
            return date(int(m.group(3)), _MONTHS[m.group(1).lower()], int(m.group(2))).isoformat()
        except ValueError:
            return ""
    return ""


def weight_kg(s: str) -> float | None:
    """'12,000 K' / '16,000 KG' / '6462 LB' -> kg."""
    m = re.match(r"^\s*([\d,\.]+)\s*([A-Za-z]*)", s or "")
    if not m:
        return None
    try:
        v = float(m.group(1).replace(",", ""))
    except ValueError:
        return None
    unit = m.group(2).upper()
    if unit.startswith("L"):
        v *= 0.453592
    elif unit.startswith("T") and unit != "T":
        v *= 1000
    return round(v, 1)


def bill_type(s: str) -> str:
    u = (s or "").lower()
    for k in ("master", "house", "regular"):
        if k in u:
            return k
    return "unknown" if u else ""


def size_from_container(length_raw: str, iso_type: str) -> int | None:
    m = re.search(r"(\d+)\s*ft", length_raw or "", re.I)
    if m:
        v = int(m.group(1))
        return 45 if v >= 45 else 40 if v >= 40 else 20 if v >= 20 else v
    c = (iso_type or "").strip()[:1].upper()
    return {"2": 20, "4": 40, "L": 45}.get(c)


def _cells(line: str) -> list[str]:
    return [c.strip() for c in line.split("\t")]


# ---------- section and table finding ----------

class _Doc:
    def __init__(self, text: str) -> None:
        self.lines = [l.rstrip(" \r") for l in (text or "").splitlines()]
        self.lines = [l.strip(" ") if "\t" not in l else l for l in self.lines if l.strip()]
        self.heads: list[tuple[int, str]] = []
        for i, l in enumerate(self.lines):
            if "\t" in l:
                continue
            for k, rx in H.items():
                if re.search(rx, l.strip()):
                    self.heads.append((i, k))
                    break

    def index(self, key: str) -> int | None:
        for i, k in self.heads:
            if k == key:
                return i
        return None

    def section(self, key: str) -> list[str]:
        i = self.index(key)
        if i is None:
            return []
        nxt = [j for j, _ in self.heads if j > i]
        return self.lines[i + 1: (nxt[0] if nxt else len(self.lines))]


def parse_table(lines: list[str], headers: list[str]) -> list[dict[str, str]]:
    """Rows of a table whose header row is tab-joined on one line or one label per line."""
    want = [h.lower() for h in headers]
    start = None
    for j, l in enumerate(lines):
        cells = [c.lower() for c in _cells(l) if c]
        if cells[: len(want)] == want:
            start = j + 1
            break
        if l.strip().lower() == want[0] and [x.strip().lower() for x in lines[j: j + len(want)]] == want:
            start = j + len(want)
            break
    if start is None:
        return []
    rows: list[dict[str, str]] = []
    for l in lines[start:]:
        if "\t" not in l:
            break
        cells = l.split("\t")
        if len(cells) > len(headers) and cells[-1].strip() == "":
            cells = cells[: len(headers)]
        cells = [c.strip() for c in cells] + [""] * (len(headers) - len(cells))
        rows.append(dict(zip(headers, cells[: len(headers)])))
    return rows


def parse_kv(lines: list[str]) -> dict[str, str]:
    """'Label\\tValue' lines; a label with an empty value takes the next plain line as its value."""
    out: dict[str, str] = {}
    j = 0
    while j < len(lines):
        l = lines[j]
        if "\t" in l:
            parts = _cells(l)
            label, value = parts[0], " ".join(p for p in parts[1:] if p)
            if not value and j + 1 < len(lines) and "\t" not in lines[j + 1]:
                value = lines[j + 1].strip()
                j += 1
            out.setdefault(label, value)
        j += 1
    return out


# ---------- the page ----------

def parse_importinfo_text(text: str) -> ParsedPage:
    doc = _Doc(text)
    p = ParsedPage()
    si = doc.index("summary")
    if si is None:
        raise ParseError("required heading 'Summary Information' not found")

    # Name + address, just above "Summary Information". The page shows the name twice (breadcrumb,
    # then title) and then the address, which the site sometimes cuts off mid-word.
    above = [l.strip() for l in doc.lines[max(0, si - 3): si]]
    addr_like = bool(above) and bool(re.search(r"\b[A-Z]{2}\b\s*$", above[-1])) and bool(re.search(r"\d", above[-1]))
    if len(above) == 3 and above[0] == above[1] and above[2] != above[1]:
        p.company, p.address_raw = above[1], above[2]          # name, name, address
    elif len(above) >= 2 and above[-1] == above[-2]:
        p.company = above[-1]                                  # name, name (no address shown)
    elif addr_like and len(above) >= 2:
        p.company, p.address_raw = above[-2], above[-1]
    elif above:
        p.company = above[-1]
    if not p.company:
        raise ParseError("company name not found above 'Summary Information'")
    sa = split_address(p.address_raw)
    p.street, p.city, p.state, p.zip, p.country = sa.street, sa.city, sa.state, sa.zip, sa.country
    p.address_uncertain = sa.uncertain

    # Summary Information
    kv = parse_kv(doc.section("summary"))
    if "Total Records" not in kv:
        raise ParseError("Summary Information table not found")
    p.total_records = to_int(kv.get("Total Records", ""))
    p.consignee_records = to_int(kv.get("Consignee Records", ""))
    p.notify_party_records = to_int(kv.get("Notify Party Records", ""))
    p.first_shipment = to_iso_date(kv.get("First Shipment on File", ""))
    p.most_recent_shipment = to_iso_date(kv.get("Most Recent Shipment on File", ""))
    p.records_30d = to_int(kv.get("Records in Last 30 Days", "")) if "Records in Last 30 Days" in kv else None
    p.records_90d = to_int(kv.get("Records in Last 90 Days", "")) if "Records in Last 90 Days" in kv else None
    p.records_12m = to_int(kv.get("Records in the Past Year", "")) if "Records in the Past Year" in kv else None

    # Associated Companies (business names only; people are never stored)
    for r in parse_table(doc.section("assoc"), ["Company Name", "Recent Shipment", "Total Records", "Associations"]):
        if r["Company Name"] and not probably_person(r["Company Name"]):
            p.associated.append(AssociatedCompany(name=r["Company Name"], recent_shipment=r["Recent Shipment"],
                                                  total_records=to_int(r["Total Records"])))

    # 25 Most Recent Bills of Lading
    if doc.index("bols") is None:
        p.missing_sections.append("recent BOLs")
    for r in parse_table(doc.section("bols"), BOL_HEADERS):
        if not r["Arrival Date"] and not r["Shipper"]:
            continue
        p.bol_rows.append(BolRow(
            run_date=r["Run Date"], master_bol=r["Master BOL"], house_bol=r["House BOL"],
            bill_type=bill_type(r["Bill Type"]), carrier=r["Carrier Code"], vessel=r["Vessel Name"],
            arrival_date=to_iso_date(r["Arrival Date"]), us_port=r["US Port"], foreign_port=r["Foreign Port"],
            origin_country=country_from_text(r["Foreign Port"]), place_of_receipt=r["Place of Receipt"],
            quantity=r["Quantity"], weight_kg=weight_kg(r["Weight"]), service_type=r["Type of Service"],
            shipper=scrub_party(r["Shipper"]), consignee=scrub_party(r["Consignee"]),
            notify_party=scrub_party(r["Notify Party"]), commodity=r["Commodity"][:300]))

    p.sample = _parse_sample(doc.section("sample"))
    if p.sample is None:
        p.missing_sections.append("sample BOL")

    for key, attr, hdr in (("fports", "foreign_ports", "Port of Lading"), ("usports", "us_ports", "Port of Unlading")):
        for r in parse_table(doc.section(key), [hdr, "Total Records", "Recent Shipment"]):
            getattr(p, attr).append((r[hdr], to_int(r["Total Records"]) or 0, to_iso_date(r["Recent Shipment"])))

    for r in parse_table(doc.section("perm"), ["Company Name", "Address", "Last Record", "Records"]):
        if r["Company Name"]:
            p.permutations.append(NamePermutation(name=r["Company Name"], address=r["Address"]))

    # Phone / email: only whether rows exist. Values are never read.
    for key in ("phone", "email"):
        if any("\t" in l for l in doc.section(key)):
            p.contact_fields_present = True
    return p


def _party(kv: dict[str, str]) -> Party | None:
    name = next((v for k, v in kv.items() if k.lower().endswith("name") and v), "")
    if not name:
        return None
    addr = " ".join(v for k, v in kv.items() if k.lower().startswith("address") and v)
    code = split_address(addr).country
    country = ISO2.get(code, "") or country_from_text(addr)
    if probably_person(name):
        return Party(name="[individual]", address="", country=country)
    return Party(name=name, address=addr, country=country)


def _parse_sample(lines: list[str]) -> SampleBol | None:
    if not lines:
        return None
    # Split into sub-blocks at plain lines that are known sub-headings.
    sub_rx = re.compile(r"^(Relevant Dates|Bill of Lading Overview|Shipper|Consignee|Notify Party|"
                        r"#\d+\s*--\s*Container.*|Tariff Information|View Full Manifest)$")
    blocks: dict[str, list[str]] = {}
    cur = "_"
    for l in lines:
        if "\t" not in l and sub_rx.match(l.strip()):
            cur = l.strip()
            blocks.setdefault(cur, [])
            continue
        blocks.setdefault(cur, []).append(l)
    sb = SampleBol()
    ov = parse_kv(blocks.get("Bill of Lading Overview", []))
    dates = parse_kv(blocks.get("Relevant Dates", []))
    sb.arrival_date = to_iso_date(dates.get("Actual Arrival Date", "") or dates.get("Estimated Arrival Date", ""))
    sb.master_bol, sb.house_bol = ov.get("Master BOL #", ""), ov.get("House BOL #", "")
    sb.bill_type = bill_type(ov.get("Bill Type", ""))
    sb.weight_kg = weight_kg(ov.get("Weight in KG", "") or ov.get("Weight", ""))
    sb.volume = ov.get("Volume", "")
    sb.transport_mode = ov.get("Transportation Mode", "")
    sb.foreign_port = ov.get("Foreign Port of Lading", "")
    sb.origin_country = country_from_text(sb.foreign_port)
    sb.commodity = ov.get("Commodity Description", "")[:500]
    sb.shipper = _party(parse_kv(blocks.get("Shipper", [])))
    sb.consignee = _party(parse_kv(blocks.get("Consignee", [])))
    sb.notify_party = _party(parse_kv(blocks.get("Notify Party", [])))
    for name, blines in blocks.items():
        if name.startswith("#"):
            ckv = parse_kv(blines)
            cargo = " ".join(v for k, v in ckv.items() if k.startswith("Cargo Description"))
            sb.containers.append(Container(
                number=ckv.get("Container Number", ""), length_raw=ckv.get("Container Length", ""),
                iso_type=ckv.get("Container Type", ""), load_status=ckv.get("Load Status", ""),
                service_type=ckv.get("Type of Service", ""), cargo_description=cargo[:500],
                size_ft=size_from_container(ckv.get("Container Length", ""), ckv.get("Container Type", ""))))
    for r in parse_table(blocks.get("Tariff Information", []),
                         ["Harmonized Number", "Harmonized Value", "Harmonized Weight"]):
        if r["Harmonized Number"]:
            sb.hs_codes.append(r["Harmonized Number"])
    if not (ov or sb.containers or sb.hs_codes):
        return None
    return sb


# ---------- derived fields ----------

HS_IN_TEXT = re.compile(r"\b(?:HS|HTS|H\.S\.)\s*(?:CODE|NO\.?|#)?\s*[:\-]?\s*(\d{4}\.?\d{2}(?:\.?\d{2,4})?)", re.I)


def derive_hs_codes(p: ParsedPage, digits: int) -> list[str]:
    """Full codes only: tariff Harmonized Numbers first, then codes quoted in commodity text."""
    c: Counter[str] = Counter()
    if p.sample:
        for h in p.sample.hs_codes:
            f = fmt_hs(h, digits)
            if f:
                c[f] += 2
    texts = [r.commodity for r in p.bol_rows] + ([p.sample.commodity] if p.sample else [])
    texts += [k.cargo_description for k in (p.sample.containers if p.sample else [])]
    for t in texts:
        for m in HS_IN_TEXT.finditer(t or ""):
            f = fmt_hs(m.group(1), digits)
            if f:
                c[f] += 1
    return [h for h, _ in c.most_common(5)]


def derive_suppliers(p: ParsedPage, company: str, akas: list[str]) -> list[str]:
    own = {norm_name(company), *(norm_name(a) for a in akas)}
    c: Counter[str] = Counter()
    display: dict[str, str] = {}
    names = [r.shipper for r in p.bol_rows]
    if p.sample and p.sample.shipper:
        names.append(p.sample.shipper.name)
    for n in names:
        k = norm_name(n)
        if not k or n == "[individual]" or k in own:
            continue
        c[k] += 1
        display.setdefault(k, n)
    return [display[k] for k, _ in c.most_common(3)]


def derive_origins(p: ParsedPage, fetched_on: date | None) -> list[str]:
    """Countries ranked by shipments: recent BOL rows when there are 3+, else Top Foreign Ports
    (ports with a shipment in the last 365 days, weighted by records)."""
    c: Counter[str] = Counter()
    for r in p.bol_rows:
        if r.origin_country:
            c[r.origin_country] += 1
    if p.sample and p.sample.origin_country:
        c[p.sample.origin_country] += 1
    if sum(c.values()) >= 3:
        return [k for k, _ in c.most_common()]
    fp: Counter[str] = Counter()
    for port, n, recent in p.foreign_ports:
        country = country_from_text(port)
        if not country:
            continue
        if fetched_on and recent:
            try:
                if (fetched_on - date.fromisoformat(recent)).days > 365:
                    continue
            except ValueError:
                pass
        fp[country] += n
    if fp:
        return [k for k, _ in fp.most_common()]
    return [k for k, _ in c.most_common()]


def derive_akas(p: ParsedPage) -> list[str]:
    main = norm_name(p.company)
    seen = {main}
    out = []
    for perm in p.permutations:
        k = norm_name(perm.name)
        if k and k not in seen:
            seen.add(k)
            out.append(perm.name)
    return out


_STOP = set("""SAID TO CONTAIN CONTAINS CONTAINER CONTAINERS STC PCS PKG PKGS CTN CTNS CARTON CARTONS PALLET PALLETS
OF THE AND FOR WITH IN ON TO HS CODE NO NET WEIGHT GROSS KG KGS FREIGHT PREPAID COLLECT SHIPPER LOAD COUNT
SLAC PO INVOICE DELIVERY ADDRESS X XX XXX XXXX TOTAL PACKAGES PACKAGE PIECES PIECE SET SETS N M""".split())


def guess_products(texts: list[str]) -> str:
    """Deterministic fallback for the products column: most frequent meaningful word pair."""
    c: Counter[str] = Counter()
    for t in texts:
        words = [w for w in re.findall(r"[A-Z]{3,}", (t or "").upper())
                 if w not in _STOP and not re.fullmatch(r"X+", w)]
        for a, b in zip(words, words[1:]):
            c[f"{a} {b}"] += 1
    if not c:
        return ""
    return c.most_common(1)[0][0].lower()


def fetched_date(fetched_at: str) -> date | None:
    try:
        return datetime.fromisoformat(fetched_at).date()
    except (TypeError, ValueError):
        return None
