# indeed-sucks

A free, local tool that finds job listings, throws out the ones that don't fit me, and ranks the rest against my resume. I still apply to every job myself.

## Why this exists

Indeed's home feed kept showing me jobs over an hour away, even with a distance filter set. Most of what it showed me were sales jobs, even though most of my background is retail. I was spending more time scrolling past stuff I'd never apply to than actually applying, and I wanted to stop wading through the clutter.

## The original plan

My first idea was a fully automated bot. It would go through Indeed listings, apply to them, answer the screening questions, and skip any job that required a college degree. I'd just check in on it once in a while.

## Why I changed it

Indeed's terms of service ban bots and automated access, and they say they can disable accounts without notice. An auto-apply bot would have to run logged into my real account, the same one with my active applications and messages from recruiters. Losing that in the middle of a job search isn't worth it.

There was a second problem too. An AI answering screening questions with nobody checking can claim things that aren't true about me, and its answers would sound generic instead of like me. That's not how I want to show up to an employer.

To be honest about it: the fetch step still reads public listing pages, and job boards' terms generally discourage that too. The difference is that it never logs in, so there's no account at stake, and I keep the runs small: a handful of searches, a couple of times a day at most, no tricks to get around blocking.

## What it does now

1. **Fetch** listings from several job boards.
2. **Drive-time filter**: keep jobs within a 55-minute drive of Blue Ridge, GA. Remote jobs are kept.
3. **Screen requirements and categories**: drop jobs that need a degree or are really sales jobs (rules below).
4. **Rank** what's left against my resume.
5. **Draft answers** to application questions using only my own facts file.
6. **I review and submit** every application myself.
7. **Track** what I've applied to so I never apply twice.

Every job that gets filtered is marked **keep**, **borderline**, or **dropped**, with a plain-English reason, so I can see why and catch mistakes.

## What gets filtered out

**Degree requirements.** Jobs that *require* an associate's degree or higher, or require being currently enrolled in a degree program, get dropped. "Degree preferred" doesn't count. Those stay in.

**Sales and insurance.** Jobs whose main purpose is selling get dropped: commission-based or commission-only pay, door-to-door, B2B, outside sales, account executive, BDR/SDR, telesales, and all insurance sales and agent roles. Retail store jobs (associate, supervisor, assistant manager, store manager) are kept even when the posting talks about sales goals, because driving store sales is a normal part of working retail. If the tool isn't sure, the job goes in borderline instead of being dropped.

**Commute.** Jobs more than 55 minutes away by car (drive time, not miles) get dropped. Remote jobs are kept.

## Privacy

My resume, my answers to screening questions, my settings, and my application history all live in a `private/` folder. That folder never gets committed: it's in `.gitignore`, and a pre-commit hook blocks any commit that includes a file from it, even if it gets added by accident. This repo is public, and none of that belongs on the internet.

The `config/` folder has example files with no personal info, so anyone can see what the tool expects.

## Setup

_Coming soon._

## Usage

_Coming soon._

## Built with

- [Python](https://www.python.org/)
- [JobSpy](https://github.com/speedyapply/JobSpy) for fetching listings
- [Ollama](https://ollama.com/) for local AI (free, runs on my own GPU)
- [OpenStreetMap](https://www.openstreetmap.org/) services for addresses and drive times
