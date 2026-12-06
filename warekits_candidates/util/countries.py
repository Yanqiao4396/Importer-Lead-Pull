"""Map port strings like 'Yantian China (Mainland)' or 'ANVERS BELGIUM' to a country name."""
from __future__ import annotations

import re

# alias (uppercase) -> canonical country name. Longest alias wins.
_ALIASES: dict[str, str] = {}
for canon, aliases in {
    "China": ["CHINA", "CHINA (MAINLAND)", "PEOPLES REPUBLIC OF CHINA", "PRC"],
    "Hong Kong": ["HONG KONG"],
    "Taiwan": ["TAIWAN"],
    "Vietnam": ["VIETNAM", "VIET NAM"],
    "Thailand": ["THAILAND"],
    "Malaysia": ["MALAYSIA"],
    "Indonesia": ["INDONESIA"],
    "Philippines": ["PHILIPPINES"],
    "Singapore": ["SINGAPORE"],
    "Cambodia": ["CAMBODIA"],
    "India": ["INDIA"],
    "Bangladesh": ["BANGLADESH"],
    "Pakistan": ["PAKISTAN"],
    "Sri Lanka": ["SRI LANKA"],
    "South Korea": ["KOREA", "SOUTH KOREA", "KOREA, SOUTH", "KOREA SOUTH", "REPUBLIC OF KOREA"],
    "Japan": ["JAPAN"],
    "Turkey": ["TURKEY", "TURKIYE"],
    "Italy": ["ITALY"],
    "Spain": ["SPAIN"],
    "Portugal": ["PORTUGAL"],
    "Germany": ["GERMANY"],
    "France": ["FRANCE"],
    "Belgium": ["BELGIUM"],
    "Netherlands": ["NETHERLANDS"],
    "United Kingdom": ["UNITED KINGDOM", "ENGLAND", "GREAT BRITAIN", "UK"],
    "Poland": ["POLAND"],
    "Greece": ["GREECE"],
    "Canada": ["CANADA"],
    "Mexico": ["MEXICO"],
    "Brazil": ["BRAZIL"],
    "Colombia": ["COLOMBIA"],
    "Chile": ["CHILE"],
    "Peru": ["PERU"],
    "Ecuador": ["ECUADOR"],
    "Costa Rica": ["COSTA RICA"],
    "Panama": ["PANAMA"],
    "Guatemala": ["GUATEMALA"],
    "Honduras": ["HONDURAS"],
    "Dominican Republic": ["DOMINICAN REPUBLIC"],
    "Jamaica": ["JAMAICA"],
    "Egypt": ["EGYPT"],
    "Morocco": ["MOROCCO"],
    "South Africa": ["SOUTH AFRICA"],
    "Israel": ["ISRAEL"],
    "United Arab Emirates": ["UNITED ARAB EMIRATES", "UAE"],
    "Saudi Arabia": ["SAUDI ARABIA"],
    "Australia": ["AUSTRALIA"],
    "New Zealand": ["NEW ZEALAND"],
    "Sweden": ["SWEDEN"],
    "Denmark": ["DENMARK"],
    "Norway": ["NORWAY"],
    "Finland": ["FINLAND"],
    "Ireland": ["IRELAND"],
    "Austria": ["AUSTRIA"],
    "Switzerland": ["SWITZERLAND"],
    "Czech Republic": ["CZECH REPUBLIC", "CZECHIA"],
    "Romania": ["ROMANIA"],
    "Lithuania": ["LITHUANIA"],
    "Ukraine": ["UKRAINE"],
    "Argentina": ["ARGENTINA"],
    "Uruguay": ["URUGUAY"],
    "El Salvador": ["EL SALVADOR"],
    "Nicaragua": ["NICARAGUA"],
    "Myanmar": ["MYANMAR", "BURMA"],
    "Laos": ["LAOS"],
}.items():
    for a in aliases:
        _ALIASES[a] = canon

_SORTED = sorted(_ALIASES, key=len, reverse=True)

# Two-letter codes as seen at the end of ImportInfo addresses.
ISO2 = {"US": "United States", "CN": "China", "HK": "Hong Kong", "TW": "Taiwan", "VN": "Vietnam",
        "TH": "Thailand", "MY": "Malaysia", "ID": "Indonesia", "IN": "India", "KR": "South Korea",
        "JP": "Japan", "CA": "Canada", "MX": "Mexico", "DE": "Germany", "IT": "Italy", "ES": "Spain",
        "TR": "Turkey", "GB": "United Kingdom", "BE": "Belgium", "NL": "Netherlands", "FR": "France",
        "CO": "Colombia", "BR": "Brazil", "PH": "Philippines", "SG": "Singapore", "KH": "Cambodia",
        "BD": "Bangladesh", "PK": "Pakistan", "PL": "Poland", "PT": "Portugal"}

# Slugs that look like company pages on importinfo.com but are country pages.
COUNTRY_SLUGS = {re.sub(r"[^a-z0-9]+", "-", a.lower()).strip("-") for a in _ALIASES} | {
    re.sub(r"[^a-z0-9]+", "-", c.lower()).strip("-") for c in set(_ALIASES.values())}


def country_from_text(s: str) -> str:
    """Find a country name at the end (or anywhere) of a port or address string."""
    u = re.sub(r"\(\d+\)", "", (s or "").upper())        # drop '(42305)' port codes
    u = re.sub(r"\s+", " ", u).strip(" ,.")
    if not u:
        return ""
    for a in _SORTED:
        if u.endswith(" " + a) or u == a:
            return _ALIASES[a]
    for a in _SORTED:
        if len(a) > 3 and re.search(rf"\b{re.escape(a)}\b", u):
            return _ALIASES[a]
    return ""
