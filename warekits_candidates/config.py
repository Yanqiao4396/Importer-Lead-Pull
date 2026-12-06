"""Load and validate config.yaml. An invalid config stops the run before any network call."""
from __future__ import annotations

from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, field_validator


class _M(BaseModel):
    model_config = ConfigDict(extra="forbid")


class RunCfg(_M):
    output_dir: Path = Path("./output")
    state_db: Path = Path("./state/warekits.sqlite")
    max_candidates_per_run: int = 200
    # Target profile: profiles/<name>.yaml holds the target filters (where, what, who to skip, scoring).
    # `run --profile NAME` picks another one for a single run.
    profile: str | None = None
    profiles_dir: Path = Path("./profiles")


class QueryPlanCfg(_M):
    hs_first: list[str] = Field(default_factory=lambda: [
        "9403.10", "9403.20", "9403.30", "9403.40", "9403.50", "9403.60",
        "9403.70", "9403.82", "9403.83", "9403.89", "9403.91", "9403.99"])
    product_terms: list[str] = Field(default_factory=lambda: [
        "kitchen cabinets", "bathroom vanity", "furniture", "RTA cabinets"])
    lower_priority_terms: list[str] = Field(default_factory=lambda: [
        "flooring", "tile", "bath fixtures", "interior doors"])
    seed_cities: list[str] = Field(default_factory=list)


class SearchApiCfg(_M):
    enabled: bool = False
    provider: Literal["tavily", "anthropic", "brave"] = "tavily"
    use_for_discovery: bool = True       # false: search only finds company websites (step 8)
    model: str = "claude-haiku-5-5"      # anthropic only: model that runs the web_search tool
    max_searches_per_run: int = 150      # tavily and anthropic: cap on searches (credits / spend) per run
    results_per_query: int = 20
    min_delay_seconds: float = 0.0


class SeedFileCfg(_M):
    enabled: bool = False
    path: Path = Path("./seeds/urls.csv")


class FetchSourceCfg(_M):
    enabled: bool = False
    fetch_method: Literal["browser", "plain_http"] = "browser"


class ToggleCfg(_M):
    enabled: bool = False


class ImportinfoIndexCfg(_M):
    """Discovery from ImportInfo's own location pages ("Top Companies in <city>" tables)."""
    enabled: bool = False
    # City pages read first, in this order, e.g. "georgia/atlanta" or "united-states/georgia/atlanta".
    start_cities: list[str] = ["georgia/atlanta"]
    # Also read the cities each start city lists under "Cities near ..." (one hop: the metro area).
    follow_nearby: bool = True
    # State pages, e.g. "georgia": read the state's own table, then its top cities.
    states: list[str] = ["georgia"]
    max_index_pages: int = 40            # location pages per run (they count toward http.max_pages_per_host)
    min_records_90d: int = 1             # skip companies with fewer records in the last 90 days
    # Skip table rows whose name contains one of these words (whole words, any case). These tables are
    # full of forwarders and carriers that steps 5/7 would exclude anyway; skipping them saves fetches
    # and AI calls. Set to [] to keep everyone.
    skip_name_words: list[str] = ["LOGISTICS", "LOGISTIC", "FORWARDING", "FORWARDERS", "FREIGHT", "SHIPPING",
                                  "CARGO", "LINES", "BROKERAGE", "CONSOLIDATION", "CONSOLIDATORS", "CUSTOMS",
                                  "TRANSPORT", "TRANSPORTATION", "EXPEDITORS", "ROBINSON", "DSV", "FLEXPORT",
                                  "NVOCC", "CARTAGE", "AIR & SEA", "SUPPLY CHAIN", "KUEHNE", "NIPPON EXPRESS",
                                  "EMO TRANS", "CARMICHAEL", "UPS"]

    @field_validator("start_cities", "states")
    @classmethod
    def _paths(cls, v: list[str]) -> list[str]:
        out = []
        for x in v:
            x = x.strip().strip("/").lower().replace(" ", "-")
            out.append(x if x.startswith("united-states/") else f"united-states/{x}")
        return out


class SourcesCfg(_M):
    search_api: SearchApiCfg = SearchApiCfg()
    seed_file: SeedFileCfg = SeedFileCfg()
    importinfo: FetchSourceCfg = FetchSourceCfg(enabled=True)
    importinfo_index: ImportinfoIndexCfg = ImportinfoIndexCfg()
    importyeti: FetchSourceCfg = FetchSourceCfg()


class HttpCfg(_M):
    user_agent_contact: str = ""
    min_delay_seconds: float = 5
    max_pages_per_host: int = 100
    cache_ttl_days: int = 14
    raw_cache_retention_days: int = 30
    allow_browser: bool = False
    timeout_seconds: float = 45


class AiStepsCfg(_M):
    consignee: bool = True
    classify: bool = True
    website: bool = True


class AiCfg(_M):
    provider: str = "anthropic"
    model: str = ""
    model_by_step: dict[str, str] = Field(default_factory=dict)
    effort: Literal["low", "medium", "high", "xhigh", "max"] = "medium"
    refusal_fallback: bool = True
    steps: AiStepsCfg = AiStepsCfg()
    max_calls_per_run: int = 300

    def model_for(self, step: str) -> str:
        return self.model_by_step.get(step) or self.model


class FclTestCfg(_M):
    """A BOL passes when every criterion that is set passes."""
    bill_types: list[Literal["master", "house", "regular"]] | None = None
    min_weight_kg_per_40ft: float | None = None
    service_types: list[str] | None = None


class GoodsPointsCfg(_M):
    """Points for the goods category the AI classify step assigns (unknown always scores 0)."""
    furniture_9403: int = 25
    other_bulky: int = 15
    general_wholesale: int = 5


class ScoringCfg(_M):
    asia_origins: list[str] = Field(default_factory=lambda: ["China", "Vietnam", "Thailand", "Malaysia"])
    goods_points: GoodsPointsCfg = GoodsPointsCfg()
    priority_a_min: int = 40             # score at or above this is A
    priority_b_min: int = 25             # score at or above this is B; below is C
    min_bols_for_regular: int = 1
    fcl_test: FclTestCfg | None = None
    hs_digits: int = 6
    merge_review_similarity: int = 90

    @field_validator("hs_digits")
    @classmethod
    def _min6(cls, v: int) -> int:
        if v < 6:
            raise ValueError("hs_digits must be 6 or more")
        return v


class SheetsCfg(_M):
    spreadsheet_id: str
    tab: str = "Candidates"
    sheet_id: int | None = None
    max_rows_per_append: int = 250
    max_bytes_per_append: int = 100_000
    credentials_file: Path | None = None
    oauth_client_secrets: Path | None = None
    oauth_token_file: Path | None = None

    @field_validator("tab")
    @classmethod
    def _candidates_only(cls, v: str) -> str:
        if v != "Candidates":
            raise ValueError("the pipeline only ever writes to the Candidates tab")
        return v


class KnownLead(_M):
    names: list[str]
    city: str | None = None
    domain: str | None = None


class DedupeCfg(_M):
    known_leads: list[KnownLead] = Field(default_factory=list)
    domain_denylist: list[str] = Field(default_factory=list)


class Config(_M):
    run: RunCfg = RunCfg()
    query_plan: QueryPlanCfg = QueryPlanCfg()
    sources: SourcesCfg = SourcesCfg()
    http: HttpCfg = HttpCfg()
    ai: AiCfg = AiCfg()
    scoring: ScoringCfg = ScoringCfg()
    sheets: SheetsCfg
    dedupe: DedupeCfg = DedupeCfg()

    # Filled by load_config: which profile is active and which settings it (or a run flag) changed.
    _profile: "ActiveProfile | None" = PrivateAttr(default=None)
    _overridden: dict[str, str] = PrivateAttr(default_factory=dict)

    @property
    def active_profile(self) -> "ActiveProfile | None":
        return self._profile

    def set_by(self, dotted: str) -> str:
        """'profile', 'flag' or '' for the setting at this dotted path (or any setting under it)."""
        hits = [src for k, src in self._overridden.items() if k == dotted or k.startswith(dotted + ".")]
        return "flag" if "flag" in hits else hits[0] if hits else ""


class ActiveProfile(BaseModel):
    name: str
    description: str = ""
    file: Path


class ConfigError(Exception):
    pass


# What a profile may set. Everything else (Sheet, HTTP, AI, keys, dedupe) stays in config.yaml only.
PROFILE_KEYS = {
    "query_plan": True,
    "sources": {"importinfo_index": True, "search_api": {"use_for_discovery": True}},
    "scoring": True,
    "run": {"max_candidates_per_run": True},
}


def _check_allowed(d: dict, allowed: dict | bool, where: str, file: Path) -> None:
    if allowed is True:
        return
    for k, v in d.items():
        if not isinstance(allowed, dict) or k not in allowed:
            raise ConfigError(f"Profile {file}: '{where}{k}' can't be set in a profile. Profiles may set: "
                              "query_plan, sources.importinfo_index, sources.search_api.use_for_discovery, "
                              "scoring, run.max_candidates_per_run.")
        if isinstance(v, dict):
            _check_allowed(v, allowed[k], f"{where}{k}.", file)
        elif allowed[k] is not True:
            raise ConfigError(f"Profile {file}: '{where}{k}' must be a section, not a value.")


def _merge(base: dict, over: dict, src: str, marks: dict[str, str], prefix: str = "") -> dict:
    """Deep-merge `over` into a copy of `base`. Lists and values replace; sections merge."""
    out = dict(base)
    for k, v in over.items():
        path = f"{prefix}{k}"
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v, src, marks, path + ".")
        else:
            out[k] = v
            if isinstance(v, dict):
                _mark_all(v, src, marks, path + ".")
            else:
                marks[path] = src
    return out


def _mark_all(d: dict, src: str, marks: dict[str, str], prefix: str) -> None:
    for k, v in d.items():
        if isinstance(v, dict):
            _mark_all(v, src, marks, f"{prefix}{k}.")
        else:
            marks[f"{prefix}{k}"] = src


def _read_yaml(path: Path) -> dict:
    try:
        raw = yaml.safe_load(path.read_text()) or {}
    except yaml.YAMLError as e:
        raise ConfigError(f"Invalid YAML in {path}:\n{e}") from e
    if not isinstance(raw, dict):
        raise ConfigError(f"{path} must be a YAML mapping (key: value lines).")
    return raw


def list_profiles(cfg: Config) -> list[ActiveProfile]:
    d = cfg.run.profiles_dir
    out = []
    for f in sorted(d.glob("*.yaml")) if d.is_dir() else []:
        try:
            desc = str(_read_yaml(f).get("description", ""))
        except ConfigError:
            desc = "(invalid YAML)"
        out.append(ActiveProfile(name=f.stem, description=desc, file=f))
    return out


def load_config(path: Path, profile: str | None = None, overrides: dict | None = None) -> Config:
    """config.yaml, then the target profile on top (run.profile, or `profile` if given), then run flags."""
    if not path.exists():
        raise ConfigError(f"Config file not found: {path}. Copy config.example.yaml to config.yaml and edit it.")
    raw = _read_yaml(path)
    marks: dict[str, str] = {}
    active: ActiveProfile | None = None
    name = profile or (raw.get("run") or {}).get("profile")
    if name and str(name).lower() != "none":
        pdir = Path((raw.get("run") or {}).get("profiles_dir") or "./profiles")
        pfile = pdir / f"{name}.yaml"
        if not pfile.exists():
            have = ", ".join(f.stem for f in sorted(pdir.glob("*.yaml"))) if pdir.is_dir() else "none"
            raise ConfigError(f"Target profile '{name}' not found: no {pfile}. Profiles available: {have}.")
        prof = _read_yaml(pfile)
        desc = str(prof.pop("description", "") or "")
        _check_allowed(prof, PROFILE_KEYS, "", pfile)
        raw = _merge(raw, prof, "profile", marks)
        active = ActiveProfile(name=str(name), description=desc, file=pfile)
    if overrides:
        raw = _merge(raw, overrides, "flag", marks)
    try:
        cfg = Config.model_validate(raw)
    except Exception as e:  # pydantic.ValidationError
        where = f"{path}" + (f" + {active.file}" if active else "")
        raise ConfigError(f"Invalid config ({where}):\n{e}") from e
    cfg._profile = active
    cfg._overridden = marks
    return cfg


def check_ready_for_network(cfg: Config) -> None:
    """Rules that must hold before any request leaves the machine."""
    if not cfg.http.user_agent_contact.strip():
        raise ConfigError("http.user_agent_contact is empty. Set a URL or email so sites can identify the bot.")
    if cfg.sources.importinfo.enabled and cfg.sources.importinfo.fetch_method == "browser" and not cfg.http.allow_browser:
        raise ConfigError("sources.importinfo.fetch_method is 'browser' but http.allow_browser is false.")
