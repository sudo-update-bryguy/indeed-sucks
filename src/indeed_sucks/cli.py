"""Command-line entry point for `indeed-sucks`."""

from __future__ import annotations

import argparse
import logging
import os
import sys
from collections import Counter
from datetime import date

from indeed_sucks import __version__, db
from indeed_sucks.commute import Commute, LookupFailed, OsmClient, format_minutes
from indeed_sucks.config import (
    DB_PATH,
    SETTINGS_PATH,
    SettingsError,
    load_settings,
    set_drive_override,
    town_key,
)
from indeed_sucks.fetch import FetchError, fetch_jobs
from indeed_sucks.normalize import parse_location
from indeed_sucks.screen import screen_unscreened
from indeed_sucks.verdict import BORDERLINE, DROPPED, KEEP

STATUS_ORDER = [KEEP, BORDERLINE, DROPPED]


def _commute(conn, settings) -> Commute:
    return Commute(
        conn,
        OsmClient(settings.contact_url),
        settings.home,
        settings.drive_time_correction,
        settings.drive_time_overrides,
    )


def cmd_fetch(args: argparse.Namespace) -> int:
    settings = load_settings()
    terms = args.term or settings.search_terms
    if not terms:
        print("No search terms: set search_terms in private/settings.toml or pass --term.")
        return 1
    conn = db.connect(DB_PATH)
    runs_today = db.runs_on(conn, date.today())
    if runs_today >= settings.max_runs_per_day:
        print(
            f"Already fetched {runs_today} time(s) today (max_runs_per_day = "
            f"{settings.max_runs_per_day}). Try again tomorrow."
        )
        return 1
    commute = _commute(conn, settings)  # fails early if contact_url is missing

    planned = len(terms) * len(settings.sites)
    print(f"Searching {', '.join(settings.sites)} for {len(terms)} term(s) ({planned} searches), "
          f"pausing {settings.pause_seconds:g}s between searches. Ctrl+C to stop.", flush=True)  # fmt: skip
    run_id = db.start_run(conn, terms, settings.sites, planned)
    counts: Counter[str] = Counter()

    def save(jobs, completed: int) -> None:
        with conn:  # one transaction per search: all of it is saved, or none
            counts.update(db.add_job(conn, job) for job in jobs)
            db.record_progress(conn, run_id, completed)

    report = fetch_jobs(settings, terms, on_search=save)
    db.finish_run(conn, run_id, counts, report.problems, completed=report.completed, canceled=report.canceled)

    print(
        f"\n{report.completed} of {planned} searches done, {len(report.jobs)} listings: "
        f"{counts['new']} new, {counts['duplicate']} duplicates of other listings, "
        f"{counts['seen']} already seen"
        + (f", {report.too_old} older than {settings.hours_old}h skipped" if report.too_old else "")
    )
    for problem in report.problems:
        print(f"  problem: {problem}")

    if report.canceled:
        if db.run_counts(conn, run_id):
            limit_note = "It still counts toward today's limit, since most searches were done."
        else:
            limit_note = "It doesn't count toward today's limit."
        print(f"\nfetch canceled. Saved the {counts['new']} new job(s) found so far; "
              f"`indeed-sucks screen` will check them. {limit_note}")  # fmt: skip
        conn.close()
        if report.search_running:
            # JobSpy's own worker threads would keep the process alive until the
            # canceled search finished. Everything is saved, so leave now.
            sys.stdout.flush()
            sys.stderr.flush()
            os._exit(130)
        return 130

    print("Checking drive times and pay (map lookups are cached, max 1/second)...")
    try:
        screened = screen_unscreened(conn, settings, commute)
    except KeyboardInterrupt:
        left = len(db.unscreened(conn))
        print(f"\nscreening canceled. The fetch itself finished; {left} job(s) still need "
              "screening: run `indeed-sucks screen`.")  # fmt: skip
        return 130
    print(f"Screened {screened} job(s). Run `indeed-sucks list` to see them.")
    return 0


def cmd_screen(args: argparse.Namespace) -> int:
    settings = load_settings()
    conn = db.connect(DB_PATH)
    if args.again:
        conn.execute(
            "UPDATE jobs SET screened_at = NULL WHERE substr(first_seen, 1, 10) = ?",
            (date.today().isoformat(),),
        )
    screened = screen_unscreened(conn, settings, _commute(conn, settings))
    print(f"Screened {screened} job(s).")
    return 0


def cmd_drive(args: argparse.Namespace) -> int:
    settings = load_settings()
    conn = db.connect(DB_PATH)
    commute = _commute(conn, settings)
    limit, margin = settings.max_drive_minutes, settings.drive_check_margin_minutes
    print(f"One-way drive from {settings.home}. Limit {limit}m; computed times within "
          f"{margin:g}m of it need checking.")  # fmt: skip
    print(f"  {'town':<18} {'used':>6}  {'source':<17} {'computed':>8} {'miles':>6}   verdict")
    for town in args.towns:
        key = town_key(town)
        if key is None:
            print(f"  {town:<18} use 'City, ST'")
            continue
        city, state = parse_location(key)
        try:
            computed, miles, problem = commute.route_to(city, state)
        except LookupFailed as e:
            computed, miles, problem = None, None, f"lookup failed: {e}"
        checked = commute.checked_minutes(city, state)
        used = checked if checked is not None else computed
        if used is None:
            print(f"  {key:<18} {problem}")
            continue
        if checked is not None:
            source = "Google Maps"
            verdict = "over" if used > limit else "within"
        else:
            source = f"OSRM x {settings.drive_time_correction:g}"
            if abs(used - limit) <= margin:
                verdict = "CHECK (borderline)"
            else:
                verdict = "over" if used > limit else "within"
        shown_computed = format_minutes(computed) if computed is not None else "?"
        shown_miles = f"{miles:.1f}" if miles is not None else "?"
        print(f"  {key:<18} {format_minutes(used):>6}  {source:<17} {shown_computed:>8} {shown_miles:>6}   {verdict}")
    return 0


def cmd_drive_set(args: argparse.Namespace) -> int:
    key = set_drive_override(SETTINGS_PATH, args.town, args.minutes)
    print(f"Recorded {key} = {format_minutes(args.minutes)} (checked on Google Maps) in {SETTINGS_PATH}.")
    print("Run `indeed-sucks screen --again` to re-check today's jobs with it.")
    return 0


def cmd_list(args: argparse.Namespace) -> int:
    conn = db.connect(DB_PATH)
    if args.all:
        rows = conn.execute("SELECT * FROM jobs ORDER BY id").fetchall()
        heading = "All jobs"
    else:
        rows = db.jobs_first_seen_on(conn, date.today())
        heading = f"Jobs found today ({date.today().isoformat()})"
    if args.status:
        rows = [r for r in rows if r["status"] == args.status]

    by_status = Counter(r["status"] or "unscreened" for r in rows)
    summary = ", ".join(f"{by_status[s]} {s}" for s in [*STATUS_ORDER, "unscreened"] if by_status[s])
    print(f"{heading}: {len(rows)}" + (f" ({summary})" if summary else ""))

    order = {s: i for i, s in enumerate(STATUS_ORDER)}
    rows.sort(key=lambda r: (order.get(r["status"], 9), r["drive_minutes"] or 0))
    for r in rows:
        status = r["status"] or "unscreened"
        sites = ", ".join(db.sites_for(conn, r["id"]))
        place = ", ".join(p for p in (r["city"], r["state"]) if p) or ("Remote" if r["is_remote"] else "?")
        if r["is_remote"]:
            drive = "remote"
        elif r["drive_minutes"] is not None:
            drive = format_minutes(r["drive_minutes"])
        else:
            drive = "?"
        why = (r["reason"] or "").removeprefix(f"{status}: ")
        print(f"\n[{status.upper()}] {r['title']} | {r['company'] or '?'} | {place}")
        print(f"    drive: {drive:<8} pay: {r['pay_display'] or '-'}")
        print(f"    why:   {why}")
        print(f"    seen:  {sites}; posted {r['posted_date'] or '?'}")
        print(f"    url:   {r['url']}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="indeed-sucks",
        description=(
            "Find job listings, filter out the ones that don't fit, and rank the rest. "
            "It never logs in, applies, or submits anything."
        ),
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="command")

    p_fetch = sub.add_parser("fetch", help="fetch new listings, then screen them")
    p_fetch.add_argument(
        "--term", action="append", metavar="TERM",
        help="search only this term (repeatable); default: search_terms from settings",
    )  # fmt: skip
    p_fetch.set_defaults(func=cmd_fetch)

    p_screen = sub.add_parser("screen", help="screen stored jobs that haven't been screened")
    p_screen.add_argument("--again", action="store_true", help="re-screen today's jobs too")
    p_screen.set_defaults(func=cmd_screen)

    p_drive = sub.add_parser("drive", help="show drive time and miles from home to towns")
    p_drive.add_argument("towns", nargs="+", metavar="'City, ST'")
    p_drive.set_defaults(func=cmd_drive)

    p_drive_set = sub.add_parser(
        "drive-set", help="record a drive time you checked on Google Maps (beats computed times)"
    )
    p_drive_set.add_argument("town", metavar="'City, ST'")
    p_drive_set.add_argument("minutes", type=float)
    p_drive_set.set_defaults(func=cmd_drive_set)

    p_list = sub.add_parser("list", help="show today's jobs with drive time, pay, status and reason")
    p_list.add_argument("--status", choices=STATUS_ORDER)
    p_list.add_argument("--all", action="store_true", help="every stored job, not just today's")
    p_list.set_defaults(func=cmd_list)

    args = parser.parse_args(argv)
    if not args.command:
        parser.print_help()
        return 0
    logging.basicConfig(level=logging.INFO, format="  %(message)s")
    try:
        return args.func(args)
    except (SettingsError, FetchError, ValueError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\ncanceled", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
