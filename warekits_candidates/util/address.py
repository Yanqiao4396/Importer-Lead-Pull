"""Split ImportInfo's one-line address ('21136 S WILMINGTON AVE UNIT 120 CARSON CA 90810 US')."""
from __future__ import annotations

import re

from pydantic import BaseModel

US_STATES = set("""AL AK AZ AR CA CO CT DE FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT NE NV NH NJ
NM NY NC ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY DC PR GU VI""".split())

STREET_SUFFIX = set("""ST STREET AVE AVENUE AV RD ROAD BLVD BOULEVARD DR DRIVE LN LANE WAY CT COURT PKWY PARKWAY
HWY HIGHWAY PL PLACE CIR CIRCLE TRL TRAIL PIKE PLZ PLAZA SQ TER TERRACE LOOP EXPY FWY TPKE TURNPIKE ROW
RUN PATH XING CV COVE BND BEND""".split())
UNIT_WORDS = {"UNIT", "STE", "SUITE", "#", "BLDG", "BUILDING", "APT", "FL", "FLOOR", "RM", "ROOM", "DOCK", "DEPT", "SPC", "BAY"}
DIRECTIONS = {"N", "S", "E", "W", "NE", "NW", "SE", "SW"}

_TAIL = re.compile(r"^(?P<head>.*?)\s+(?P<state>[A-Z]{2})\s+(?P<zip>\d{5})(?:-?\d{4})?\s+(?P<country>[A-Z]{2})$")
# US address with no country code at the end: "... BAYSIDE NY 11361".
_TAIL_US_ZIP = re.compile(r"^(?P<head>.*?)\s+(?P<state>[A-Z]{2})\s+(?P<zip>\d{5})(?:-?\d{4})?$")
_UNIT_GLUED = re.compile(r"^(?:SUITE|STE|UNIT|APT|BLDG|RM)#?\d+[A-Z]?$")   # "SUITE302"
_TAIL_NOZIP = re.compile(r"^(?P<head>.*?)\s+(?P<state>[A-Z]{2})\s+(?P<country>[A-Z]{2})$")


class SplitAddress(BaseModel):
    street: str = ""
    city: str = ""
    state: str = ""
    zip: str = ""
    country: str = ""
    uncertain: bool = False
    raw: str = ""


def split_address(raw: str) -> SplitAddress:
    s = re.sub(r"\s+", " ", (raw or "").upper().replace(",", " ")).strip()
    s = s.rstrip(" .;")
    # "... GA 30338 UNITED STATES" / "... USA" / "... U.S.A." -> "... US"
    s = re.sub(r"\s+(?:UNITED STATES(?: OF AMERICA)?|U\.?S\.?A\.?|U\.S\.)$", " US", s)
    out = SplitAddress(raw=raw or "")
    if not s:
        return out
    m = _TAIL.match(s)
    if not m:
        mu = _TAIL_US_ZIP.match(s)
        if mu and mu.group("state") in US_STATES:
            m = mu
    if not m:
        m = _TAIL_NOZIP.match(s)
    if not m:
        # Foreign or unparseable: keep the last token as country if it is two letters.
        toks = s.split()
        if toks and len(toks[-1]) == 2 and toks[-1].isalpha():
            out.country = toks[-1]
        out.street, out.uncertain = s, True
        return out
    out.state = m.group("state")
    out.country = m.groupdict().get("country") or "US"
    out.zip = m.groupdict().get("zip") or ""
    toks = m.group("head").split()
    # The street ends at the last street suffix, unit designator + its number, or a direction after a suffix.
    end = -1
    i = 0
    while i < len(toks):
        t = toks[i].rstrip(".")
        # "MAIN ST ST LOUIS": a suffix right after another suffix starts the city.
        if t in STREET_SUFFIX and i > 0 and end != i - 1:
            end = i
            if i + 1 < len(toks) and toks[i + 1] in DIRECTIONS and i + 2 < len(toks):
                end = i + 1
        elif _UNIT_GLUED.match(t):
            end = i
        elif t in UNIT_WORDS or t.startswith("#"):
            end = i if t.startswith("#") and len(t) > 1 else min(i + 1, len(toks) - 1)
            i = end
        i += 1
    if end == -1 or end >= len(toks) - 1:
        # No clear split point: guess the last token is the city, and flag it.
        if len(toks) >= 2:
            out.street, out.city = " ".join(toks[:-1]), toks[-1]
        else:
            out.street = " ".join(toks)
        out.uncertain = True
    else:
        out.street, out.city = " ".join(toks[: end + 1]), " ".join(toks[end + 1:])
    if out.country == "US" and out.state not in US_STATES:
        out.uncertain = True
    return out
