# CLAUDE.md

Rules for every session working on this repo. These are not suggestions.

## What this project is

`indeed-sucks` is a free, local tool that fetches job listings from several job boards,
filters out the ones that don't fit, ranks the rest against Bryan's resume, and drafts
answers to application questions. Bryan reviews everything and submits applications
himself. The repo is public on GitHub as a portfolio project.

Pipeline: fetch → drive-time filter → requirement/category screening → rank against
resume → draft answers from facts file → Bryan reviews and submits → tracker.

## Hard rules

1. **Never automate logging in, clicking apply, or submitting on any job site.** No
   browser automation of job sites, no stored job-site credentials, no session cookies.
   The tool only reads public listings and produces output for Bryan to act on.
2. **Never invent experience, skills, or screener answers.** Use only what is in
   `private/resume*` and `private/facts.toml`. If a fact is missing or blank (`""`), the
   tool must flag the question for Bryan, not guess. The same applies to you while
   writing code, tests, or prompts: don't fill in facts about Bryan.
3. **Everything stays free.** No paid APIs, paid tiers, API keys for paid services, or
   trial accounts. Local AI runs through Ollama (RTX 2060, 6 GB VRAM, so pick models
   that fit). Geocoding and drive times use free OpenStreetMap-based services within
   their usage policies.
4. **`private/` never gets committed.** It is gitignored and the pre-commit hook in
   `hooks/pre-commit` blocks it. Never use `git add -f` on anything in `private/`, never
   copy its contents into committed files, tests, fixtures, or examples, and never
   bypass the hook with `--no-verify`. Test fixtures use made-up data.
5. **Keep fetching gentle.** Small batches, at most a couple of runs per day
   (`max_runs_per_day` is enforced), polite delays between requests. A run counts
   toward the limit if it finished, or if it completed more than half its planned
   searches before being stopped (Ctrl+C or a crash). Jobs are saved after every
   search, so a canceled run keeps what it found. Don't loosen what counts, and don't
   reset run counts unless Bryan asks. No proxies,
   rotating user agents, CAPTCHA solving, headless-browser tricks, or any other
   anti-bot workaround.
   - **Blocks:** a 403 skips that site for the rest of the run. A 429 ("too many
     requests") gets one wait of `backoff_seconds` (60) and one more try, once per site
     per run; a second 429 skips the site. A 403/429 on a LinkedIn job page also skips
     LinkedIn. Never add more retries, shorter waits, or anything that hides who we are.
   - **Sites:** Indeed only.
   - **LinkedIn is off** (supported in code, commented out in settings). It answered
     429 to the first search of a full run on 2026-11-28 (before any job page loaded)
     and again after the back-off. Don't re-enable it or
     work around it; ask Bryan first.
   - **Google is off** (supported in code, commented out in settings). Google Search
     answers scripts with a "turn on JavaScript" page; getting past it would mean a
     real browser engine defeating Google's bot check, which these rules rule out.
   - **Glassdoor and ZipRecruiter are refused** in `fetch.py` because JobSpy fakes a
     browser TLS fingerprint (curl_cffi impersonation) to reach them. Don't re-enable
     them, and don't add other sites or libraries that rely on fingerprint faking.
   - JobSpy's fixed, browser-style User-Agents are left as shipped (Bryan's decision,
     2026-11-28). That's not license to add rotation or spoofing.
   - Map lookups (Nominatim, OSRM) send an honest `indeed-sucks/<version>` User-Agent
     with `contact_url`, at most 1 request/second, and every result is cached.

## Filtering rules

Every filtered job gets a **status** (`keep`, `borderline`, or `dropped`) and a
**plain-English reason** a person can read and check, listing every rule that hit,
e.g. "dropped: drive time 1h12m > 65m; open-ended pay (up to $100,000/yr)".

### Degree rule (`hard_drop_degree`, decided by the AI step)

- **Drop** jobs that *require* an associate's degree or higher ("degree required"), or
  require being currently enrolled in a school program ("degree required: must be
  currently enrolled"), each with the posting's own words as a quote.
- **Do not drop** "degree preferred", "a plus", "degree or equivalent experience",
  "degree or N years of experience": those are `preferred`.
- When the wording is ambiguous, use `borderline`. `hard_drop_degree = false` sends
  required-degree jobs to borderline instead.

### AI screening (`ai.py`, `screen.py`, `evaluate.py`)

Runs after the rule checks, only on jobs they didn't drop, with a local Ollama model
(`ai_model`, now `qwen2.5:7b`: 7.6B, Q4_K_M, fits the 6 GB RTX 2060 at
`ai_context_tokens = 6144`; at 8192 part of it spilled onto the CPU).

- **Inputs:** the posting, Bryan's resume (`private/resume.txt`, extracted locally from
  `private/resume.pdf` by pdftotext), and only the *filled-in* answers from
  `private/facts.toml`. Never anything else about Bryan. The resume never leaves this
  machine and never goes into committed files, tests, fixtures or logs.
- **Output:** JSON via Ollama's `format` (schema in `ai.SCHEMA`), temperature 0:
  degree, enrollment_required, category, hidden_commission, missing_requirements, and
  a word-for-word quote for every field that would trigger a filter.
- **Don't trust it blindly.** Every triggering quote must actually appear in the
  posting (`quote_found`: ignores case, spacing, markdown, curly quotes; allows "...").
  A quote that isn't there, a "required" degree whose own quote says preferred/or
  experience, or an invalid value → `borderline` "AI unsure: <field>". The AI alone
  never drops a job on unverified evidence.
- **Keyword cross-check** (`keyword_precheck`): degree / bachelor's / associate's,
  school enrollment, insurance-agent wording, door-to-door, and performance-based pay
  wording. If a keyword hits but the model says no → `borderline` "AI and keyword
  check disagree: <field>".
- **Rules after screening:**
  - degree required / enrollment required → dropped (see the degree rule).
  - category door_to_door, b2b_outside_sales, insurance → dropped, with the quote.
  - hidden_commission → borderline "possible commission (quote)".
  - sales_primary with fixed pay and no commission → kept (the pay rules already ran).
  - retail_store jobs that mention sales goals or targets → kept.
  - missing_requirements → borderline "requires X (quote)". Only three kinds count:
    a license, a certification, or a stated number of years/months of experience in
    a specific named field or role. General skills never count, even with a number
    on them (computer use, technology/phones, communication, customer service,
    lifting, typing, teamwork), and neither does software without a certification.
    Degrees and enrollment are left to their own fields so they aren't reported
    twice. Anything quoted as preferred / a plus is ignored. The prompt says this and
    the code enforces it (`requirement_counts`). Known weakness: whether the resume
    covers N years in a field is the model's call (borderline, never dropped). The
    `general_computer_experience` fixture is a real false alarm ("6 Months Experience
    using a computer", Lowe's) that must stay unflagged.
- **Caching:** the model's raw answer is stored per job in `ai_screens` under
  `ai.cache_key` (model + `PROMPT_VERSION` + prompt + resume + facts). Nothing is asked
  twice; changing any of those re-asks. Findings are recomputed from the cached answer
  each time, so rule changes never need the model. **Bump `PROMPT_VERSION` whenever
  you change the prompt or schema.** Failures (Ollama down, bad JSON) go borderline
  and are not cached, so the next `screen` retries them.
- **Eval:** `indeed-sucks eval` runs the real model on the made-up postings in
  `tests/fixtures/eval_postings.toml` and scores them. Unit tests check the same
  fixtures with perfect mocked answers. When you change the prompt, run the eval
  before and after. The prompt was tuned on these fixtures, so a perfect score isn't
  proof of real-world accuracy: spot-check real jobs too. Never put example values
  in the prompt that match a fixture (an early "e.g. CompTIA A+" leaked into answers).

### Sales / insurance rule

- **Pay structure is the main gate for sales-type jobs** (see the pay rules below).
  Commission language or open-ended / wide-range pay drops a job. A sales engineer or
  phone-store job with fixed pay and no commission language is allowed.
- **Always dropped, regardless of pay:** door-to-door, B2B / outside / field sales, and
  all insurance roles. Matched on the job *title* (`always_drop_title_keywords`). A
  mention only in the description goes to `borderline`
  (`borderline_description_keywords`). Never match "insurance" in descriptions: nearly
  every posting lists health insurance as a benefit.
- **Keep** retail store jobs (associate, supervisor, assistant manager, store manager)
  even when the posting mentions sales goals. Driving store sales is a normal part of
  retail.
- **When unsure, use `borderline`, not `dropped`.**

### Pay rules (`pay.py`)

Bryan wants fixed, predictable pay: open-ended and wide-range pay is almost always
commission.

1. **Commission language first, for every job.** Any `commission_keywords` entry in the
   title or description drops the job: "commission language", whatever the pay fields
   say. Negations ("no commission", "non-commissioned") and
   `commission_ignore_phrases` ("The Joint Commission") don't count.
   **1099 is not commission:** `contractor_keywords` ("1099") → `borderline`, reason
   "1099 contractor". It's usually an employment-type line like "W-2, 1099, C2C".
   "not 1099" doesn't count.
2. **Single fixed rate** (min == max): hourly or salary → passes.
3. **Narrow hourly range** (max no more than `max_hourly_range_percent`, 30%, above the
   min) → passes. **Wider hourly range** → dropped: "wide hourly range".
4. **Only a minimum or only a maximum** ("From $18/hr", "Up to $100,000/yr", "$18+") →
   dropped: "open-ended pay".
5. **Salary (or any non-hourly) range** → dropped: "pay range".
6. **No pay listed** → passes, tagged `no pay listed` so a later AI step can check the
   description for hidden commission wording.
7. **No description at all** (e.g. a LinkedIn job page that didn't load) → `borderline`:
   none of the text rules could run.

Where pay comes from:

- **Board estimates are not pay.** Glassdoor marks its guesses `estimated`. Indeed
  silently substitutes its own estimate when the employer gave none; `fetch.py` patches
  JobSpy (`label_indeed_estimates`) to label those `estimated` too. Estimated pay is
  treated as "no pay listed". The patch depends on JobSpy internals, which is why
  `python-jobspy` is pinned `<1.6`. Re-check the patch before upgrading.
- **Check the fields against the description.** `parse_description_pay` reads pay
  written in the description. If it agrees with the fields, both are judged and the
  worse result wins. If they disagree → `borderline`. If only the description has pay,
  that's used. Bonuses, shift differentials and sign-on amounts are not pay.

### Commute rule (`commute.py`)

- Measure one-way **drive time** (not miles) from `home` in settings: Nominatim
  geocodes the job's "city, state", and the public OSRM server gives the drive time
  (no traffic, to the town's center).
- The limit is `max_drive_minutes` (65). Which drive time counts, in order:
  1. **Override:** a time Bryan checked on Google Maps, in `[drive_time_overrides]`
     at the end of `private/settings.toml`. Always wins; no map lookup is made.
     Reasons say "(checked)". Overrides are Bryan's own measurements: never add,
     change or estimate one yourself. He records them with
     `indeed-sucks drive-set "Cleveland, TN" 72` (which edits only that table and
     keeps the rest of the file and its comments).
  2. **Computed:** OSRM minutes × `drive_time_correction` (0.896). OSRM's error
     depends on direction (about 0.85 going south toward Atlanta, 0.97 going west to
     Cleveland, TN), so one factor is only a rough fallback. 0.896 is the
     least-squares fit to the overrides as of 2026-11-28 (Canton 58, Dahlonega 62,
     Cleveland 72). Refit it only from overrides Bryan has recorded. The cache
     stores raw OSRM minutes and the factor is applied on read; never bake it into
     cached rows.
- A **computed** time within `drive_check_margin_minutes` (10) of the limit, on
  either side, → `borderline`: "check drive time to <town>". Checked times never go
  borderline for being close.
- Remote jobs skip the check and are kept when `include_remote = true`.
- No usable city + state, town not found, or lookup failed → `borderline`, with a
  reason starting "check location". Network failures are never cached.
- A geocode only counts if the result *is* the town: right state, same name, not a
  county. ("Jasper, GA" once matched Jasper County, 150 miles away.)
- `indeed-sucks drive "Ellijay, GA" ...` prints the time used, whether it's checked
  or computed, the computed time, miles and the verdict.

## Review page, answers and tracker (`review.py`, `answers.py`, `rank.py`, `tracker.py`, `realcases.py`)

- **Never** add anything that logs in to a job site, fills or submits a job site's
  form, or sends answers anywhere. Bryan copies answers and applies by hand.
- **The server stays local:** it binds to 127.0.0.1 only, rejects any Host that isn't
  127.0.0.1/localhost on its port (DNS rebinding), requires the per-run token on every
  `/api/` call, and sends a strict CSP. Job text is untrusted: the page inserts it
  with `textContent` only, never `innerHTML`. Keep all of that when changing it.
- **Fit ranking:** kept jobs only, 1-10 plus one sentence, cached in `ai_fits` under
  `rank.fit_key` (bump `FIT_PROMPT_VERSION` when the prompt changes). Sorted by fit,
  then drive time. Scores from a 7B model are coarse; use Bryan's real cases to judge
  changes, not his job list.
- **Drafting answers:**
  - Fact questions → `private/facts.toml` only, no AI. Blank or unknown facts (age,
    criminal history, evenings) → "ASK BRYAN: ...". Never guess them.
  - Pay questions → the job's fixed rate, else the top of a narrow range, else
    `desired_pay`, else ASK BRYAN. No AI.
  - Story questions (`answers.STORY_TOPICS`, "tell us about a time", "why do you
    want...") → only from the matching section of `private/stories.md`. If it's
    empty: ASK BRYAN, and the model is **not called** (on 2026-11-28 it invented an
    upset-customer story when it had none). Never weaken this.
  - Other written questions → the local model, resume + stories + posting only. It
    must not describe events, feelings or results that aren't in his stories.
    Banned phrases (`banned_phrases`) get one retry, then a warning. Em-dashes are
    replaced. Numbers not found in his files are flagged. 2-5 sentences.
  - Bryan writes his stories himself. Never write, fill in or "improve" his stories,
    facts or saved answers.
- **Answer bank** (`private/answer_bank.json`): answers Bryan edited and saved. A
  similar written question gets his saved answer first, with no AI call.
- **Tracker** (`decisions` table): applied / skip / not_interested. Decided jobs and
  reposts of them (`normalize.same_job`) never show on the review page again.
  `indeed-sucks applied` lists applications with dates.
- **Real cases** (`private/real_cases.json`): Bryan's own labels from "AI got this
  wrong". They hold real postings, so they stay private. `indeed-sucks eval --real` is
  the real accuracy test, separate from the made-up fixtures. Never create, edit or
  relabel real cases yourself.

## Project layout

- `src/indeed_sucks/`: the package. CLI entry point is `indeed_sucks.cli:main`,
  installed as the `indeed-sucks` command.
  - `fetch.py`: JobSpy searches → `normalize.Job`. `normalize.py`: job shape, location
    parsing, duplicate matching (same company + similar title + same city).
  - `db.py`: SQLite at `private/jobs.db`: jobs, which sites each was seen on, map
    caches, fetch runs. Jobs already seen are never processed again.
  - `commute.py`, `pay.py`, `screen.py` (runs every rule, then the AI step),
    `verdict.py` (combines findings into status + reason; the reason lists every rule
    that hit).
  - `ai.py` (Ollama client, prompt, evidence check, keyword cross-check, rules on the
    answer), `resume.py` (local resume text), `evaluate.py` (`indeed-sucks eval`).
  - `review.py` (local server + page), `answers.py` (drafting, answer bank), `rank.py`
    (fit scores), `tracker.py` (applied / skip / not interested), `realcases.py`
    (`eval --real`), `stories.py` (reads `private/stories.md`).
- `tests/fixtures/eval_postings.toml`: made-up postings with known answers.
- `tests/`: pytest tests. Use made-up data only.
- `config/*.example.toml`, `config/stories.example.md`: committed templates with no
  personal data.
- `private/`: Bryan's real `settings.toml`, `facts.toml`, `stories.md`, resume,
  `answer_bank.json`, `real_cases.json` and `jobs.db` (jobs, caches, decisions). Read at runtime, never committed. When you add a setting, add it to
  `config/settings.example.toml` and the `Settings` dataclass in `config.py`.
- `hooks/pre-commit`: blocks commits that include `private/` files.

## Commands

- Install / sync the venv: `uv sync`
- Everyday use: `uv run indeed-sucks daily` = fetch (skipped with a note if
  `max_runs_per_day` is used up) → screen → review. A canceled or failed fetch stops
  it; a failed AI step still opens the page. It calls `cmd_fetch`, `cmd_screen` and
  `cmd_review`, so it can't get around the fetch limit.
- Fetch and screen: `uv run indeed-sucks fetch` (or `--term "help desk"` to search
  one term; repeatable). Counts toward `max_runs_per_day`.
- Show today's jobs: `uv run indeed-sucks list` (`--status dropped`, `--all`)
- Rule checks + AI screening for anything not screened yet: `uv run indeed-sucks screen`
  (`--no-ai` for rules only). `fetch` runs the rule checks only.
- Re-run rule checks on today's jobs (cached AI answers are re-used): `uv run indeed-sucks screen --again`
- Score the model on the fixtures (needs Ollama running): `uv run indeed-sucks eval`;
  on Bryan's labeled real cases: `uv run indeed-sucks eval --real`
- Review page: `uv run indeed-sucks review` (`--no-browser`, `--port`). Applications: `uv run indeed-sucks applied`
- Run tests: `uv run pytest`. Tests never touch the network or Ollama: mock JobSpy,
  the map services and the model (see `tests/conftest.py`, `tests/test_ai.py`).
- Enable the pre-commit hook in a fresh clone: `git config core.hooksPath hooks`

## Public repo hygiene

The repo is public. Beyond `private/`, don't commit personal details (contact info,
employers, addresses, real screener answers, application history) anywhere: not in
code comments, test data, commit messages, or generated reports.
