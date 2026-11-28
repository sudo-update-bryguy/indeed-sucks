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

That last part cost me four job boards. The library I use, JobSpy, can only reach Glassdoor and ZipRecruiter by making its requests look like they come from a real Chrome or Safari browser, at the network level. That's a way of getting past bot detection, so I left those two out. Google Jobs is out too: Google now shows a "turn on JavaScript" page to anything that isn't a real browser, and getting around that is the same kind of trick.

LinkedIn is out as well. It answered "too many requests" to the very first search of a full run, before the tool had loaded a single job page. After waiting a minute, it said the same thing again. The only ways past that are proxies and other tricks I've ruled out, so I turned it off.

That leaves Indeed as the only source. It still gets JobSpy's standard browser-style User-Agent header, which is one fixed value, not rotated or randomized. The tool waits between every search. If a site says "too many requests", it waits a minute and tries once more. If it says no again, the tool leaves that site alone until the next run.

## What it does now

1. **Fetch** listings from the last 3 days on Indeed, and merge duplicates (the same job posted more than once).
2. **Drive-time filter**: keep jobs within a 65-minute drive of Blue Ridge, GA. Remote jobs are kept.
3. **Screen pay and categories with plain rules**: drop commission and open-ended pay and the sales jobs I don't want (rules below).
4. **AI screening on my own computer**: a local model (qwen2.5:7b through Ollama, free) reads each job that's left, next to my resume, and checks for degree requirements, hidden commission, the wrong kind of job, and requirements I don't meet. It has to quote the posting for anything it flags, and the tool checks those quotes.
5. **Rank** what's left: the local AI gives each kept job a fit score from 1 to 10 against my resume, with a one-sentence reason.
6. **Review page**: one page on my own computer with kept jobs first, then borderline ones with the reasons, then the dropped ones tucked away at the bottom.
7. **Draft answers**: I paste an employer's screener questions and get drafts I can edit and copy. Facts come from my facts file, written answers from my resume and my own stories.
8. **I review and submit** every application myself, on the job site, by hand.
9. **Track** what I've applied to, skipped or passed on, so those jobs (and reposts of them) never show up again.

Every job that gets filtered is marked **keep**, **borderline**, or **dropped**, with a plain-English reason, so I can see why and catch mistakes.

## What gets filtered out

**Degree requirements.** Jobs that *require* an associate's degree or higher, or require being currently enrolled in a degree program, get dropped. "Degree preferred" and "degree or equivalent experience" don't count. Those stay in.

**What the AI checks, and how I keep it honest.** After the rules, a local AI model reads each remaining posting next to my resume. Nothing leaves my computer. It answers in a fixed format: does the job require a degree, does it require being enrolled in school, what kind of job is it really, does the pay secretly depend on sales, and what does the job require that my resume doesn't show. That last one only counts licenses, certifications, and a set number of years in a specific field or role. General skills like computer use, communication, customer service or lifting don't count, even when a posting puts "6 months" in front of them. Then:

- A required degree or required enrollment drops the job. So does a job that's really door-to-door, B2B or outside sales, or insurance.
- Pay that sounds like commission ("performance-based", "your earnings are up to you") goes to borderline.
- A missing license or certification goes to borderline, like "requires CompTIA A+ certification", so I can decide.
- A sales job with fixed pay and no commission talk stays in, and so does a store job that mentions sales targets.

AI models can make things up, so the AI never gets the last word on its own. It has to quote the posting word for word for anything it flags, and the tool checks that the quote is really there. If it isn't, the job goes to borderline marked "AI unsure" instead of being dropped. A simple keyword search runs on every posting too, and if it and the AI disagree, the job goes to borderline. The AI also only knows what's on my resume and in my facts file, so it can't decide I have experience I don't.

I test it with `indeed-sucks eval`, which runs it on a set of test postings with known right answers. Most are made up; one uses the exact wording of a real Lowe's posting the AI once flagged by mistake.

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

## The review page

`indeed-sucks review` opens a page in my browser. It runs on my own computer and only my computer can reach it (it listens on 127.0.0.1, and every request needs a secret key the page gets when it opens). It never talks to a job site.

Each job card shows the title, company, town, drive time, pay as listed, what the AI thinks the job is, every reason it was kept or flagged (with the quotes from the posting), the fit score, and a link to the posting.

**Drafting answers.** I paste the employer's screener questions into the box on a card, one per line, and click "Draft answers":

- Yes/no and fact questions (driver's license, transportation, lifting, weekends, nights, background check, drug test, start date, work authorization, sponsorship) come straight from my facts file. No AI.
- Pay questions get the job's own rate if it lists a fixed one, the top of the range if it lists a narrow one, and my desired pay if it lists nothing.
- Written questions are drafted by the local AI from my resume, my stories and the posting. It's told to write like me: first person, plain, short sentences, 2 to 5 of them, real details, no buzzwords, no dashes. A draft that uses a phrase on my banned list gets redone, and anything with a number that isn't in my files gets flagged.
- Questions that ask for a story ("tell us about a time you handled an upset customer", "why do you want to work here") only get drafted from the matching story I wrote myself in `private/stories.md`. If I haven't written it, the answer says "ASK BRYAN: write your story" instead. The AI made one up the first time I tried it without that rule, which is exactly what I don't want.
- If an answer needs something that isn't in my files, it says "ASK BRYAN: ..." instead of guessing.

Every answer can be edited and copied. When I fix an answer and save it, it goes in my answer bank, and next time a similar question shows up I get my own version first instead of a new AI draft.

**Tracking.** Each card has Applied, Skip and Not interested buttons. Jobs I've dealt with disappear, and so do reposts of the same job (same company, similar title, same town). `indeed-sucks applied` lists everything I've applied to with dates.

**Catching AI mistakes.** "AI got this wrong" on a card lets me say which part was wrong (degree, category, commission, a missing requirement, or the fit score) and what the right answer is. Those get saved as real test cases, and `indeed-sucks eval --real` runs the current AI on them. That's the honest accuracy test, because I tuned the prompt on the made-up test postings, not on these.

## Privacy

My resume, my facts, my stories, my settings, my saved answers, the jobs I've applied to, and the AI mistakes I've labeled all live in a `private/` folder. That folder never gets committed: it's in `.gitignore`, and a pre-commit hook blocks any commit that includes a file from it, even if it gets added by accident. This repo is public, and none of that belongs on the internet.

The `config/` folder has example files with no personal info, so anyone can see what the tool expects.

## Setup

**What you need**

- Linux. I run it on CachyOS; I haven't tried other systems.
- [uv](https://docs.astral.sh/uv/) to manage Python. The project needs Python 3.12 or newer, and uv sets that up for you.
- [Ollama](https://ollama.com/) with the model named by `ai_model` in the settings (`qwen2.5:7b` by default).
- A GPU with about 6 GB of memory for the model. I use an RTX 2060.
- `pdftotext` from Poppler, to read the resume (the package is `poppler` or `poppler-utils` on most distros).

**Install**

```
git clone https://github.com/sudo-update-bryguy/indeed-sucks.git
cd indeed-sucks
uv sync
git config core.hooksPath hooks   # turns on the hook that blocks commits from private/
ollama pull qwen2.5:7b
```

**Private files**

Everything personal goes in `private/`, which never gets committed. Start from the examples:

```
mkdir -p private
cp config/settings.example.toml private/settings.toml
cp config/facts.example.toml    private/facts.toml
cp config/stories.example.md    private/stories.md
cp /path/to/your/resume.pdf     private/resume.pdf
```

Then fill them in:

- `private/settings.toml`: set `home` to your town, `contact_url` to a URL that identifies you (a GitHub profile works; OpenStreetMap's map services require one), and `search_terms` to the jobs you want. Every other setting has a comment saying what it does.
- `private/facts.toml`: your true answers to common screener questions. Anything left blank comes back as "ASK BRYAN" instead of a guess.
- `private/stories.md`: your own stories, in your own words. Story questions are only drafted from these.
- `private/resume.pdf`: turned into text on your computer the first time the tool needs it.

**Check that it works**

```
uv run pytest
uv run indeed-sucks eval   # needs Ollama running; scores the model on the made-up test postings
```

## Usage

Run the commands from the project folder with `uv run indeed-sucks ...` (or activate `.venv` first and leave off `uv run`).

**My daily routine**

1. Run `indeed-sucks daily`. It fetches new jobs (or skips that with a note if I've used today's fetches), screens them, and opens the review page.
2. Work down the page. Kept jobs come first, best fit first. Borderline jobs list exactly what needs a look. Dropped jobs are folded up at the bottom in case the tool got one wrong.
3. If a job says "check drive time to <town>", I look the town up once on Google Maps and record it, like `indeed-sucks drive-set "Canton, GA" 58`. Then `indeed-sucks screen --again` re-checks today's jobs with it, and that town is settled for good.
4. For a job I want, I click **Open posting**, paste its screener questions into **Draft answers to screener questions**, and click **Draft answers**. I fix anything that needs it, click **Copy** to paste each answer into the application, and click **Save to my answers** on the ones I'll want again.
5. I submit the application myself on the job site, then click **Applied**. **Skip** and **Not interested** hide a job I'm not applying to. Either way it won't show up again, reposts included, and the note that pops up has an **Undo**.
6. When the AI gets something wrong, I click **AI got this wrong**, pick the part and the right answer, and save it. `indeed-sucks eval --real` shows whether a later change fixed it.
7. `indeed-sucks applied` lists everything I've applied to, with dates.

**All commands**

```
indeed-sucks daily                     # the usual morning: fetch, screen, then open the review page
indeed-sucks fetch                     # search every term in my settings, then screen the results
indeed-sucks fetch --term "help desk"  # search just one term (repeatable)
indeed-sucks list                      # today's jobs: drive time, pay, status and why
indeed-sucks list --status keep        # just the ones worth a look
indeed-sucks screen                    # AI screening for jobs that passed the rules (results are cached)
indeed-sucks screen --again            # re-run the filters on today's jobs after changing a rule
indeed-sucks eval                      # score the AI on the made-up test postings
indeed-sucks eval --real               # score it on real jobs I marked "AI got this wrong"
indeed-sucks review                    # open the review page (only reachable from this computer)
indeed-sucks applied                   # everything I've applied to, with dates
indeed-sucks drive "Ellijay, GA"       # drive time, miles, and whether it's checked or estimated
indeed-sucks drive-set "Canton, GA" 58 # record a time I checked on Google Maps
```

`daily` skips the fetch with a short note if I've already used today's fetches, and still screens and opens the review page. If I cancel the fetch with Ctrl+C, it stops there.

`fetch` refuses to run more than twice a day. A run only counts if it finishes, or gets through more than half its searches. If I stop one early with Ctrl+C, it keeps the jobs it already found and doesn't use up a run.

## Engineering notes

Things I found while building this, and what I did about them.

### Job boards
- **JobSpy disguises itself as a browser.** For Glassdoor and ZipRecruiter it fakes a Chrome/Safari network fingerprint to get past bot detection. That breaks my own no-workarounds rule, so I turned both boards off. Losing Glassdoor costs less than it sounds: according to Indeed's employer guide, jobs posted on Indeed automatically appear on Glassdoor, and Glassdoor legally merged into Indeed, Inc. on July 1, 2026.
- **LinkedIn and Google block automated requests.** LinkedIn returned a 429 ("too many requests") on the very first search of a full run, and again after waiting a minute. Google now serves a JavaScript redirect page to anything that isn't a real browser. Getting past either would take the kind of workaround I ruled out, so both are off. Indeed is the only source right now.
- **Canceled runs used to count against the daily limit.** Jobs were only saved at the end, so Ctrl+C lost everything. Now jobs are saved after each search, and a run only counts if it finishes or gets through more than half of its searches.

### Pay
- **Indeed fills in its own pay estimate** when the employer doesn't list one, and labels it like real pay. I patched that so estimates count as "no pay listed", and pinned python-jobspy below 1.6 because the patch depends on its internals.
- **The pay fields and the description don't always agree.** When they say roughly the same thing, both get judged and the stricter result wins. When they disagree, the job goes to borderline. Either way, a range in one place can't hide behind a single rate in the other.
- **Keyword false alarms:** "1099" matched a contract job's "W-2, 1099, C2C" line, which isn't commission, so 1099 is now its own borderline flag. Phrases like "no commission" and "The Joint Commission" (a hospital accreditation group) are ignored. The insurance keyword rule only looks at job titles, because almost every description mentions health insurance as a benefit. The AI step catches insurance jobs from the description instead.

### Drive time
- **One correction factor can't fit the mountains.** OpenStreetMap routing ran 15 to 19% slower than Google Maps for towns south of Blue Ridge (Canton and Dahlonega), but only about 3% slower toward Cleveland, TN. Any single factor was minutes off somewhere. Now times I've checked on Google Maps always win, the factor is only a fallback, and any unchecked town within 10 minutes of my limit goes to borderline so I can look it up once with `drive-set`.
- **Geocoding bug:** "Jasper, GA" matched Jasper County in central Georgia and came back as over 3 hours. Lookups now only accept a match that is the town itself.

### AI screening (local model on an RTX 2060)
- **Fitting the GPU:** an 8,192-token context pushed part of the model onto the CPU, so I set it to 6,144, which keeps it almost entirely on the GPU and still fits long postings.
- **The model can't be trusted to quote correctly,** so every evidence quote is checked against the actual posting. If the quote isn't there, the job goes to borderline as "AI unsure" instead of being dropped. A cheap keyword pre-check runs too, and disagreements go to borderline.
- **My own prompt leaked into the answers.** The first eval scored 25/28: an example I put in the prompt ("CompTIA A+") showed up in answers, soft skills were listed as missing requirements, and "performance-based pay" was missed. I removed the example and added code-level guards.
- **Missing requirements were too broad.** "6 months experience using a computer" got flagged even though my resume obviously covers it. Now only licenses, certifications, and years or months of experience in a specific named field or role count.
- **The eval was tuned on its own test set,** so a perfect score proves the rules work, not that the model reads real postings well. The review page has an "AI got this wrong" button, and those cases become a separate real-world test with `eval --real`.

### Drafting answers
- **The model made up a story** for an upset-customer question when I hadn't written one. Story questions now only use what I wrote in my stories file, or come back as "ASK BRYAN".
- **Pay answers use the posting first:** a fixed rate or the top of a narrow range, and my own desired pay only when the job doesn't list either.

### Known limitations
- Indeed is the only source.
- Fit scores from a 7B model are rough. A strong local match scored 3/10 for "lacking leadership experience" even though my resume shows I trained new reps, so I treat the score as a hint.
- Whether my resume covers "N years in field X" is still the model's call. When it's wrong, the job lands in borderline, never dropped.

## Built with

- [Python](https://www.python.org/)
- [JobSpy](https://github.com/speedyapply/JobSpy) for fetching listings
- [Ollama](https://ollama.com/) for local AI (free, runs on my own GPU), with [Qwen2.5 7B](https://ollama.com/library/qwen2.5)
- pdftotext (Poppler) to read my resume locally
- [OpenStreetMap](https://www.openstreetmap.org/) services for addresses and drive times: [Nominatim](https://nominatim.org/) to find towns and [OSRM](https://project-osrm.org/) for driving routes, both used within their free-use policies (one request a second, every result cached)
- SQLite to remember every job it has seen

## License

MIT. See [LICENSE](LICENSE).
