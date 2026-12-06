# Warekits importer candidate pipeline

A command-line pipeline that finds US import distributors on ImportInfo, screens and scores them as
Warekits customer candidates, and appends them to the **Candidates** tab of the Warekits Lead List
Google Sheet. Each run also writes a CSV copy and a run log.

Scripts do most of the work. Claude is called in three places: consignee type, classify and exclude,
and website confirmation. The design, every rule, and what was learned on the live sites are in
[`Warekits importer candidate pipeline build spec.md`](Warekits%20importer%20candidate%20pipeline%20build%20spec.md).
Read its "Status" and "What changed from the original plan" sections first.

## Quick start: the offline demo (5 minutes, no keys)

You need Docker Desktop (or Docker Engine with Compose v2) running.

```sh
./scripts/setup.sh                                   # creates config.yaml, .env, folders; builds the image
docker compose run --rm warekits run --offline --dry-run
```

The demo runs all 11 steps on fictional companies in `tests/fixtures/`. It makes no network calls and
needs no keys or Google access. It should end with:

```
Step 9: scored 3: A=0, B=0, C=2, X=1
Step 11: CSV output/offline/candidates_<date>.csv (3 rows); run log output/offline/run_log_<date>.md.
```

Open the CSV and the run log to see what a real run produces. Offline runs keep their own database
(`state/offline.sqlite`) and outputs (`output/offline/`), so they never mix with real data. To run the
demo again from scratch, delete those two.

On Windows, run `scripts/setup.sh` from WSL or Git Bash, or do its steps by hand.

## Setting up live runs

1. **Contact and Sheet ID.** In `config.yaml`, set `http.user_agent_contact` to a URL or email that
   sites can use to reach you (live runs refuse to start without it), and set `sheets.spreadsheet_id`
   to the Warekits Lead List's ID. The ID is kept out of this public repo; ask the project owner.
2. **API keys.** Put them in `.env` (git-ignored; `setup.sh` copies it from `.env.example`):
   ```
   ANTHROPIC_API_KEY=...     # AI steps 5, 7, 8  (platform.claude.com/settings/keys)
   TAVILY_API_KEY=...        # web search for company websites  (app.tavily.com)
   ```
   Leave one empty and the run asks for it at the start. A key typed there is kept in memory for that
   run only. If you press Enter instead, that part is off for the run (see "Without a key" below).
3. **Google Sheets access (sign in once).**
   1. You need an OAuth client of type **Desktop app** for a Google Cloud project that has the
      **Google Sheets API** enabled. Ask the project owner for the team's `oauth-client.json`, or make
      your own: create a project, enable the Sheets API, set up the OAuth consent screen and set its
      publishing status to **In production**. (In "Testing", Google ends the sign-in after 7 days.)
      Then create the Desktop client.
   2. Save the client JSON as `secrets/oauth-client.json`.
   3. Run `docker compose run --rm --service-ports warekits sheets-auth`, open the link it prints, and
      sign in with a Google account that can edit the Warekits Lead List.

   The sign-in is saved to `secrets/google-token.json` and renewed automatically. *Alternative:* a
   service account key saved as `secrets/google-service-account.json`, with the sheet shared to the
   service account's email as Editor. If that file exists, it is used first.
4. **First live run.** Start with steps 1–4, which find, fetch and parse pages and make no AI calls:
   ```sh
   docker compose run --rm warekits run --dry-run --steps 1-4 --limit 5
   ```
   Check `output/preview_<run_id>_steps1-4.csv`, then continue with
   `docker compose run --rm warekits resume <run_id>`. Add `--write` to append to the Sheet.

## Commands

```sh
docker compose run --rm warekits run --dry-run            # everything except the Sheet append
docker compose run --rm warekits run --write              # also append to the Candidates tab
docker compose run --rm warekits run --dry-run --steps 1-4   # stop before the AI steps; resume later
docker compose run --rm warekits resume <run_id> [--write]   # continue a paused or dry run
docker compose run --rm warekits conditions               # print what a run would look for
docker compose run --rm warekits profiles                 # list target profiles
docker compose run --rm warekits runs                     # list runs and their status
docker compose run --rm warekits report <run_id>          # reprint a run's log
docker compose run --rm warekits diagnose-fetch <url> --browser   # check one page: status, encoding, blocks
```

Other `run` options: `--limit N`, `--no-ai`, `--offline`, `--profile NAME`, `--cities a,b`,
`--states a,b`. Add `--offline` to `resume`, `runs` and `report` for offline runs.

Outputs go to `output/`: `candidates_YYYY-MM-DD.csv`, `run_log_YYYY-MM-DD.md`, and
`logs/run_<run_id>.jsonl` (one JSON event per fetch, AI call, score and Sheet call). All run state is in
`state/warekits.sqlite`.

## Target profiles: what a run looks for

The target filters live in `profiles/<name>.yaml`, one file per target. Each file sets which cities and
states to read, which names to skip, the minimum recent activity, the HS codes and product terms, and the
scoring points and A/B thresholds. `run.profile` in `config.yaml` names the default (`atlanta`).

```sh
docker compose run --rm warekits conditions --profile georgia-suburbs
docker compose run --rm warekits run --dry-run --steps 1-4 --profile georgia-suburbs
docker compose run --rm warekits run --dry-run --steps 1-4 --cities "georgia/dalton,georgia/calhoun"
```

- To change a target, edit its file. To add one, copy a file and rename it. No rebuild is needed:
  `profiles/` is mounted into the container.
- `--cities` and `--states` replace the profile's start cities or states for one run only.
- A profile can set `query_plan`, `sources.importinfo_index`, `sources.search_api.use_for_discovery`,
  `scoring` and `run.max_candidates_per_run`. Anything it leaves out comes from `config.yaml`. Sheet,
  HTTP, AI and dedupe settings can only be set in `config.yaml`; a profile that tries is refused.
- Every run prints its profile and conditions before it asks for any key, so you can stop a wrong run
  with Ctrl+C. Values the profile set are marked `[profile]`; values from `--cities`/`--states` are
  marked `[flag]`. The same block goes into the run log. `resume` keeps the profile the run started with.

| Profile | Target |
| --- | --- |
| `atlanta` | Atlanta, then its nearby cities, then Georgia's top cities |
| `georgia-suburbs` | Norcross, Duluth, Lawrenceville, Marietta and Dalton first (mid-size importers), then the rest of Georgia |
| `national-furniture` | Nationwide through web search, HS 9403 first; uses Tavily credits |

## Where candidates come from

Step 2 reads ImportInfo's own city pages (`sources.importinfo_index` in the profile): first the start
cities, then the cities ImportInfo lists near them, then each state's top cities. Each page lists that
place's top ~20 US companies. Names that are plainly forwarders or carriers ("LOGISTICS", "FREIGHT",
"SHIPPING", ...) are skipped before fetching, and the run log lists them. This uses no search credits.
The full per-city lists sit under `/search`, which ImportInfo's robots.txt disallows, so they are never
read.

When a profile sets `sources.search_api.use_for_discovery: true`, step 2 also finds companies nationwide
through web search. Either way, web search is still used in step 8 to find each company's website.

## Costs and limits

- **Free:** the Sheets API, ImportInfo pages, Playwright, and Docker Desktop for small businesses.
- **Tavily:** each search is a "basic" search costing 1 credit; the free plan has 1,000 credits a month.
  A run uses up to two searches per company in step 8 (plus one per query if web-search discovery is on).
  `sources.search_api.max_searches_per_run` stops searching at that many. When Tavily reports the
  credit limit, search is turned off for the rest of the run and the run log says so.
- **Anthropic API:** pay-as-you-go, billed separately from a claude.ai subscription. Up to three calls per
  company, capped by `ai.max_calls_per_run` (300). Answers are cached, so re-running the same company
  costs nothing.

**Without a key:**
- No Anthropic key: the AI steps use their cautious fallbacks, so every row is capped at C.
- No Tavily key: no website is confirmed, so A and B rows are capped at C. Discovery still works from
  ImportInfo's city pages.

## Settings you will likely change

| Setting | What it does |
| --- | --- |
| `run.profile` | The default target profile (see above). |
| `sources.importinfo.fetch_method` | `browser` (Playwright, default) or `plain_http`. Both give the parser the same text. |
| `ai.provider` / `ai.model` / `ai.model_by_step` | Plug AI in or out (`anthropic` or `none`); default model `claude-opus-5-5`. |
| `ai.steps` | Turn each AI step (consignee, classify, website) on or off. |
| `ai.refusal_fallback` | If the model declines a request, the API retries it on another model. On by default. |
| `sources.search_api.provider` | `tavily` (default), `anthropic` (Claude web search) or `brave`. |
| `sources.search_api.max_searches_per_run` | Most searches (Tavily credits) one run may use. |
| `scoring.goods_points`, `scoring.priority_a_min`, `scoring.priority_b_min` | Goods points per category and the A/B thresholds. Usually set in the profile. |
| `scoring.fcl_test` | The full-load test. Until set, every container profile is `unknown` and scores 0. |
| `dedupe.known_leads` | Add a city or domain to each known lead so it is matched exactly. |

## For developers

### Project layout

```
warekits_candidates/
  cli.py, runner.py      # commands; runs the steps in order, pauses, resumes
  config.py              # config.yaml + target profile + run flags -> validated Config
  conditions.py          # the conditions block printed at run start
  context.py             # RunContext passed to every step (config, store, clients)
  steps/s01..s11_*.py    # one module per step; each reads and writes the run database
  parsers/               # ImportInfo company page (from text) and location pages (from HTML)
  fetching.py            # politeness, robots.txt, cache, block detection, httpx + Playwright
  search.py              # Tavily / Anthropic web search / Brave
  ai/                    # provider wrapper, output schemas, prompts
  sheets/client.py       # Google Sheets client and the fake sheet used offline
  store.py               # SQLite run database
  util/                  # addresses, countries, name/domain/HS normalising, privacy, text
profiles/                # target profiles
tests/fixtures/          # fictional demo data for --offline
```

The design doc has the data flow table and the rules for each step.

### Running without Docker

Python 3.11 or newer:

```sh
python3 -m venv .venv && source .venv/bin/activate
pip install -e .
python -m playwright install chromium     # only for fetch_method: browser
warekits run --offline --dry-run
```

`warekits` reads `config.yaml` from the current folder, and `.env` is not loaded automatically outside
Docker Compose: export the keys in your shell, or let the run ask for them. On Linux, Playwright may also
need `python -m playwright install-deps chromium`.

### Making changes

- **After changing Python code,** rebuild the image: `docker compose build`. Profiles, `config.yaml`
  and fixtures are mounted, so they need no rebuild.
- **Check a change** with the offline demo, which runs every step. For a new parser rule, save a page
  (`diagnose-fetch <url>` saves the raw bytes) and run it through the parser. Never commit a real
  company's page: keep fixtures fictional, as the shipped ones are.
- **Add an offline fixture:** a company page goes in `tests/fixtures/pages/<url-path>.txt` (plain text,
  tab-separated table cells) or `.html`; location pages must be `.html`. Recorded AI replies go in
  `tests/fixtures/ai/<consignee|classify|website>/<company-name-slug>.json`.
- **Add an AI provider:** write a class with `complete(model, system, user, schema) -> (json_text,
  served_model)` in `ai/client.py`, register it in `PROVIDERS`, and set `ai.provider` to its name.
- **Add a target filter:** add the field to the config model in `config.py`, use it in the step, show
  it in `conditions.py`, and allow it in `PROFILE_KEYS` if profiles may set it.

### Rules every change must keep

These come from the design doc and are not negotiable:

- Write only to the **Candidates** tab, and only by appending. The Sheets client refuses any other range.
- Fetch politely: honest User-Agent, robots.txt obeyed, one request at a time per host, cached pages.
  A block stops that source for the run. No proxies, CAPTCHA solving, stealth browsers or borrowed
  cookies, and never try to recover masked phone or email values.
- Business data only: a consignee who looks like a private individual is never stored in records or
  outputs.
- Keys never go in code, config, logs or the run database.
- Activity points come only from counts on the company's own live ImportInfo page; nothing is estimated.
- An AI failure never raises a priority.

### Never commit

`.env`, `config.yaml`, `secrets/`, `state/`, `output/` and `seeds/` hold keys, personal settings, Google
tokens and company data. They are in `.gitignore`; keep them out of any repo you share.

## Troubleshooting

| Problem | Fix |
| --- | --- |
| `config.yaml` is a folder, or "Is a directory" | You ran `docker compose` before `config.yaml` existed, and Docker created a folder in its place. Delete the folder and run `./scripts/setup.sh`. |
| Files in `state/` or `output/` are owned by root (Linux) | The container runs as root. Run `sudo chown -R "$USER" state output secrets`. |
| "http.user_agent_contact is empty" | Set it in `config.yaml`. |
| "No discovery source enabled" | The profile has `importinfo_index` off and no search key was given. Use a Georgia profile or add `TAVILY_API_KEY`. |
| Google sign-in stops working after a week | The OAuth consent screen is in "Testing". Set it to "In production", then run `sheets-auth` again. |
| `sheets-auth` link doesn't open, or port 8765 is busy | Use `--service-ports` exactly as shown, and free port 8765. |
| Every page is "not a company page" or fails to parse | Run `diagnose-fetch <url> --browser` and compare. A block page is a refusal, not a parser bug. |
| A second run finds "0 kept" | Those companies are already in the Sheet or in an earlier unwritten run. That is the dedupe working. |

## Not built yet

- `sources.importyeti` (needs a licensed feed). It is off; turning it on only adds a note to the run log.
- The automated test suite. The offline demo is the current smoke test; the design doc lists the planned
  tests.
