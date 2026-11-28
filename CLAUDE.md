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
5. **Keep fetching gentle.** Small batches, at most a couple of runs per day, polite
   delays between requests. No proxies, rotating user agents, CAPTCHA solving, or any
   other anti-bot workaround. If a board blocks us, we stop using it.

## Filtering rules

Every filtered job gets a **status** (`keep`, `borderline`, or `dropped`) and a
**plain-English reason** a person can read and check (e.g. "Requires an associate's
degree", "Commission-only outside sales", "62 min drive from Blue Ridge, GA").

### Degree rule (`hard_drop_degree`)

- **Drop** jobs that *require* an associate's degree or higher, or require being
  currently enrolled in a degree program.
- **Do not drop** "degree preferred", "degree or equivalent experience", or similar.
- When the wording is ambiguous, use `borderline`.

### Sales / insurance rule

- **Drop** jobs whose main purpose is selling, including: commission-based or
  commission-only pay, door-to-door, B2B sales, outside sales, account executive,
  BDR/SDR, telesales, and all insurance sales/agent roles.
- **Keep** retail store jobs (associate, supervisor, assistant manager, store manager)
  even when the posting mentions sales goals. Driving store sales is a normal part of
  retail.
- **When unsure, use `borderline`, not `dropped`.**

### Commute rule

- Measure one-way **drive time** (not miles) from `home` in settings.
- Drop jobs over `max_drive_minutes` (55 by default).
- Remote jobs are kept when `include_remote = true`.

## Project layout

- `src/indeed_sucks/`: the package. CLI entry point is `indeed_sucks.cli:main`,
  installed as the `indeed-sucks` command.
- `tests/`: pytest tests. Use made-up data only.
- `config/*.example.toml`: committed templates with no personal data.
- `private/`: Bryan's real `settings.toml`, `facts.toml`, resume, application history
  and tracker database. Read at runtime, never committed.
- `hooks/pre-commit`: blocks commits that include `private/` files.

## Commands

- Install / sync the venv: `uv sync`
- Run the CLI: `uv run indeed-sucks`
- Run tests: `uv run pytest`
- Enable the pre-commit hook in a fresh clone: `git config core.hooksPath hooks`

## Public repo hygiene

The repo is public. Beyond `private/`, don't commit personal details (contact info,
employers, addresses, real screener answers, application history) anywhere: not in
code comments, test data, commit messages, or generated reports.
