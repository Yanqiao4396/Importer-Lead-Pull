"""Business data only: spot names that are probably private individuals so they are never stored."""
from __future__ import annotations

import re

BUSINESS_WORDS = set("""INC LLC CORP CORPORATION CO COMPANY LTD LIMITED GROUP INTERNATIONAL INTL TRADING TRADE
IMPORT IMPORTS EXPORT EXPORTS INDUSTRIES INDUSTRY INDUSTRIAL ENTERPRISES ENTERPRISE MANUFACTURING MFG
FACTORY FURNITURE CABINET CABINETS CABINETRY KITCHEN HOME HOMES DESIGN DESIGNS SUPPLY SUPPLIES
DISTRIBUTION DISTRIBUTORS DISTRIBUTOR WHOLESALE LOGISTICS FREIGHT SHIPPING EXPRESS LINE LINES
CONTAINER TRANSPORT TRANSPORTATION BROKER BROKERAGE CUSTOMS SERVICES SERVICE SOLUTIONS SYSTEMS
TECHNOLOGY TECHNOLOGIES TECH GLOBAL WORLDWIDE AMERICA AMERICAS USA US HOLDINGS PARTNERS ASSOCIATES
STORE STORES MARKET MARKETS PRODUCTS PRODUCT MATERIALS MATERIAL STONE TILE FLOORING BUILDING
CONSTRUCTION DEVELOPMENT GMBH SA SAS SRL SPA BV AG PTE PVT SDN BHD JSC KG NV OY AB PLC LLP LP
CHAIN MANAGEMENT AGENCY WAREHOUSE NO DEPOT CENTER CENTRE CREATIONS KNIT MEAT FARM FARMS""".split())

_INITIAL = re.compile(r"^[A-Z]\.?$")


def probably_person(name: str) -> bool:
    """True when a name looks like 'FIRST LAST' with no business words. Conservative: unsure -> True."""
    s = re.sub(r"[^A-Z0-9&\-' ]+", " ", (name or "").upper()).split()
    if not s:
        return False
    if any(t in BUSINESS_WORDS for t in s) or any(ch.isdigit() for t in s for ch in t) or "&" in s:
        return False
    return 2 <= len(s) <= 4 and all(t.isalpha() or _INITIAL.match(t) or "-" in t or "'" in t for t in s)


def scrub_party(name: str) -> str:
    return "[individual]" if probably_person(name) else name
