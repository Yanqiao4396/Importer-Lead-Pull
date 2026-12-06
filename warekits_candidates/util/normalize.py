"""Normalization helpers for names, addresses, domains, profile URLs and HS codes."""
from __future__ import annotations

import re
from urllib.parse import urlsplit, urlunsplit

import tldextract

LEGAL_SUFFIXES = {"INC", "LLC", "CORP", "CO", "LTD", "CORPORATION", "COMPANY", "INCORPORATED",
                  "LIMITED", "LLP", "LP", "PLLC"}

ADDRESS_ABBREV = {
    "STREET": "ST", "AVENUE": "AVE", "AV": "AVE", "ROAD": "RD", "BOULEVARD": "BLVD", "DRIVE": "DR",
    "LANE": "LN", "COURT": "CT", "PLACE": "PL", "PARKWAY": "PKWY", "HIGHWAY": "HWY",
    "CIRCLE": "CIR", "TRAIL": "TRL", "SUITE": "STE", "BUILDING": "BLDG", "FLOOR": "FL",
    "NORTH": "N", "SOUTH": "S", "EAST": "E", "WEST": "W", "NORTHEAST": "NE", "NORTHWEST": "NW",
    "SOUTHEAST": "SE", "SOUTHWEST": "SW", "TERRACE": "TER", "SQUARE": "SQ", "EXPRESSWAY": "EXPY",
    "FREEWAY": "FWY", "CENTER": "CTR", "INDUSTRIAL": "IND",
}

# Offline suffix list: never fetch the public suffix list at run time.
_tld = tldextract.TLDExtract(suffix_list_urls=())


def norm_name(name: str) -> str:
    s = (name or "").upper().replace(".", "")
    s = re.sub(r"[^A-Z0-9]+", " ", s).split()
    if s and s[0] == "THE":
        s = s[1:]
    while s and s[-1] in LEGAL_SUFFIXES:
        s = s[:-1]
    return " ".join(s)


def norm_street(street: str) -> str:
    s = re.sub(r"[^A-Z0-9# ]+", " ", (street or "").upper().replace(".", ""))
    s = s.replace("#", " STE ")
    return " ".join(ADDRESS_ABBREV.get(t, t) for t in s.split())


def norm_address(street: str, zip_code: str) -> str:
    """Join key: normalized street + 5-digit ZIP. Empty if either part is missing."""
    st = norm_street(street)
    z = re.sub(r"\D", "", zip_code or "")[:5]
    if not st or len(z) != 5:
        return ""
    return f"{st}|{z}"


def norm_domain(url_or_domain: str) -> str:
    v = (url_or_domain or "").strip().lower()
    if not v:
        return ""
    if "://" not in v:
        v = "http://" + v
    ext = _tld(v)
    if not ext.domain or not ext.suffix:
        return ""
    return f"{ext.domain}.{ext.suffix}"


def norm_profile_url(url: str) -> str:
    if not url:
        return ""
    p = urlsplit(url.strip())
    host = (p.netloc or "").lower()
    path = p.path.rstrip("/")
    return urlunsplit(("https", host, path, "", ""))


def fmt_hs(code: str, digits: int = 6) -> str | None:
    """'940161' -> '9401.61'. Fewer than 6 digits -> None (never stored)."""
    d = re.sub(r"\D", "", str(code or ""))
    if len(d) < 6:
        return None
    d = d[:max(6, digits)]
    return f"{d[:4]}.{d[4:]}"
