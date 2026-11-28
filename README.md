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

That last part cost me three job boards. The library I use, JobSpy, can only reach Glassdoor and ZipRecruiter by making its requests look like they come from a real Chrome or Safari browser, at the network level. That's a way of getting past bot detection, so I left those two out. Google Jobs is out too: Google now shows a "turn on JavaScript" page to anything that isn't a real browser, and getting around that is the same kind of trick.

The two boards I do use, Indeed and LinkedIn, still get JobSpy's standard browser-style User-Agent header. It's one fixed value, not rotated or randomized. The tool waits between every request (10 seconds between LinkedIn job pages, because it complained at 3). If a site says "too many requests", it waits a minute and tries once more. If it says no again, the tool leaves that site alone until the next run.

## What it does now

1. **Fetch** listings from the last 3 days on Indeed and LinkedIn, and merge the ones posted on both.
2. **Drive-time filter**: keep jobs within a 65-minute drive of Blue Ridge, GA. Remote jobs are kept.
3. **Screen pay, requirements and categories**: drop commission and open-ended pay, jobs that need a degree, and the sales jobs I don't want (rules below).
4. **Rank** what's left against my resume.
5. **Draft answers** to application questions using only my own facts file.
6. **I review and submit** every application myself.
7. **Track** what I've applied to so I never apply twice.

Every job that gets filtered is marked **keep**, **borderline**, or **dropped**, with a plain-English reason, so I can see why and catch mistakes.

## What gets filtered out

**Degree requirements.** Jobs that *require* an associate's degree or higher, or require being currently enrolled in a degree program, get dropped. "Degree preferred" doesn't count. Those stay in.

**Pay.** I want fixed, predictable pay. In my experience, when a posting is vague or gives a huge range, it's almost always commission. So:

- If the posting mentions commission anywhere (commission, OTE, "uncapped", "unlimited earning potential", "earn up to", base plus commission), it's dropped, no matter what the pay says. "$18/hr plus uncapped commission" is out. The keyword list is in my settings so I can add to it.
- 1099 (contractor) jobs go to borderline instead. That usually shows up as an employment-type line like "W-2, 1099, C2C", which isn't commission, but I want to look at those myself.
- A single rate passes: "$18/hr" or "$52,000/yr".
- A narrow hourly range passes, as long as the top is no more than 30% above the bottom. "$16 - $18/hr" passes and "$18 - $40/hr" doesn't.
- Open-ended pay is dropped: "From $18/hr", "$18+", "Up to $100,000/yr".
- Salary ranges are dropped: "$44,000 - $58,000".
- No pay listed passes, but it gets tagged so a later step can double-check the description for hidden commission wording.

Pay the job board made up doesn't count. Glassdoor and Indeed both show their own estimates when the employer didn't list pay. The tool treats those as "no pay listed" and checks the pay fields against whatever the description actually says.

**Sales and insurance.** Pay is the main filter for sales-type jobs now. A sales engineer or phone-store job with fixed pay and no commission talk is fine. Door-to-door, B2B and outside sales, and anything in insurance are always dropped, whatever they pay. Retail store jobs (associate, supervisor, assistant manager, store manager) are kept even when the posting talks about sales goals, because driving store sales is a normal part of working retail. If the tool isn't sure, the job goes in borderline instead of being dropped.

**Commute.** Jobs more than 65 minutes away by car (drive time, not miles) get dropped. Remote jobs are kept. If a listing doesn't say which town it's in, it goes to borderline so I can check it myself.

Getting drive times right took a few tries. The tool works them out with OpenStreetMap's routing, to the center of the job's town, and around here that's off from Google Maps by different amounts depending on direction: about 15% too slow heading south toward Atlanta, and about 3% too fast heading west to Cleveland, TN. One correction factor can't fix both. So now:

- When I've checked a town myself on Google Maps, that time always wins. I record it with `indeed-sucks drive-set "Cleveland, TN" 72`, and it's saved in my private settings.
- Otherwise the tool uses its own estimate, scaled by the best fit to the towns I've checked.
- If an estimate lands within 10 minutes of my limit, either side, the job goes to borderline with "check drive time to <town>". That way a bad estimate can't quietly drop a job I'd take, or keep one that's really too far. I check it once on Google Maps, record it, and that town is settled for good.

Every job gets a reason that lists every rule it hit, like "dropped: drive time 1h12m > 65m; open-ended pay (up to $100,000/yr)", so I can check the tool's work.

## Privacy

My resume, my answers to screening questions, my settings, and my application history all live in a `private/` folder. That folder never gets committed: it's in `.gitignore`, and a pre-commit hook blocks any commit that includes a file from it, even if it gets added by accident. This repo is public, and none of that belongs on the internet.

The `config/` folder has example files with no personal info, so anyone can see what the tool expects.

## Setup

_Coming soon._

## Usage

```
indeed-sucks fetch                     # search every term in my settings, then screen the results
indeed-sucks fetch --term "help desk"  # search just one term (repeatable)
indeed-sucks list                      # today's jobs: drive time, pay, status and why
indeed-sucks list --status keep        # just the ones worth a look
indeed-sucks screen --again            # re-run the filters on today's jobs after changing a rule
indeed-sucks drive "Ellijay, GA"       # drive time, miles, and whether it's checked or estimated
indeed-sucks drive-set "Canton, GA" 58 # record a time I checked on Google Maps
```

`fetch` refuses to run more than twice a day. A run only counts if it finishes, or gets through more than half its searches. If I stop one early with Ctrl+C, it keeps the jobs it already found and doesn't use up a run.

## Built with

- [Python](https://www.python.org/)
- [JobSpy](https://github.com/speedyapply/JobSpy) for fetching listings
- [Ollama](https://ollama.com/) for local AI (free, runs on my own GPU)
- [OpenStreetMap](https://www.openstreetmap.org/) services for addresses and drive times: [Nominatim](https://nominatim.org/) to find towns and [OSRM](https://project-osrm.org/) for driving routes, both used within their free-use policies (one request a second, every result cached)
- SQLite to remember every job it has seen
