# job-radar

Companies publish their openings as public JSON, the same JSON their own careers page is built
from. job-radar aims to read about 4,000 of those boards every two hours, keeps the postings that match
a profile, and publishes what is **new, changed and closed** as plain files on a branch.

Job aggregators show a posting hours or days after it goes up, without its closing date, and
never say when it is gone. Reading the source gives all three.

```mermaid
flowchart LR
    lists[Public job lists] -->|which boards exist| boards
    boards[Company boards<br>six systems] --> normal
    lists -->|jobs on other sites| pages[JobPosting metadata] --> normal
    hn[Hacker News<br>hiring thread] --> normal
    normal[One shape<br>for every job] --> gates{Gates}
    gates -->|skip| log[skipped/]
    gates -->|pass or unclear| merge[Merge copies] --> compare[Compare with<br>the last run]
    compare --> out[open.jsonl<br>changes/ · health.json]
```

## Run it

Needs [uv](https://docs.astral.sh/uv/) and Python 3.12 or later.

```sh
uv run job-radar run --minutes 3            # writes to ./data; run it again to see changes
uv run job-radar run --profile profile.toml # your own rules, see profile.example.toml
uv run job-radar run --push                 # what the scheduled run does: publish to a branch
uv run pytest                               # recorded answers only, no network
```

## The data

It is on the [`data`](../../tree/data) branch, which every run replaces with a single commit, so
the repository never grows: `git clone --depth 1 --branch data <this repo>`.

| File | Content |
|---|---|
| `open.jsonl` | Every open job that passed or was unclear, one per line, sorted by key |
| `changes/<UTC time>.jsonl` | What is `new`, `changed`, `closed` or `dropped` (still open, but its new wording fails a gate), with the text of new and changed jobs |
| `changes/<UTC time>-backlog-<n>.jsonl` | Jobs that were already open when their board was first read. Not news, so kept apart |
| `skipped/<date>.jsonl` | Every job that was skipped, the gate, and the words that triggered it |
| `health.json` | When it ran, how long it took, and what every active board answered |
| `companies.json` | H-1B petitions per company, from the USCIS Employer Data Hub, with the legal name that matched |
| `state/` | What the next run needs to know |

A record has a stable `key` (`system:board:id`), the company, title, type, level, region, places,
pay, posting date, `deadline`, `firstSeen`, `lastSeen`, the official `applyUrl`, `flags`, and
`gate`: the result, the gate's name, and the evidence. When a source gives a date without a
time, the time is 12:00 UTC, because that is the same calendar day from Honolulu to Tokyo.
`changes/` and `skipped/` go back 14 days.

## The main choices

**Unclear passes.** Every gate answers `pass`, `skip` or `unclear` and quotes the words behind
it. A good job that is thrown away is never seen again, while an extra one costs a minute of
reading. So a gate skips only on wording that leaves no other reading, and each skip is logged
so that wrong ones can be found.

**Sentences, not keywords.** "Must be able to obtain a clearance" and "no clearance required"
share every keyword. The gates split a posting into sentences, know whether a sentence stands
under a heading such as "Nice to have", and look for the demand, the negation and the
exception. Their tests are wording from live postings, mostly in pairs that look alike.

**A failure is not an answer.** A job is closed when its board answers twice without it. A
timeout, a refusal, or a board that breaks on page three changes nothing. Some companies take a
job off their board and keep its page open for whoever has the link. If a public list still shows
such a job, its own page decides, and it is flagged `unlisted`.

**The board list builds itself.** Nobody publishes a directory of job boards, but public job
lists link to thousands of postings, and each link names its board. Boards with something open
are read on every run, the rest once a day, oldest first. A dropped run then only delays them.

**One adapter per system, one shape for all.** Everything odd about a system stays in its own
file. The oddest is Workday: it shows 20 jobs per page, tells the total only on page one, and
runs newest first, except that some companies pin 40 old jobs to the top. A reader that stops
at the first page it knows would miss everything those companies post.

**Files on a branch, no database.** A run reads the last state, writes the next, and pushes one
commit. The push fails if another run published in between, so nothing is lost silently.

## How it treats the sites it reads

- At most 2 requests a second per host. Workday gives every company a host name of its own, but
  it is one service, so all of them together count as one host.
- Conditional requests where the host supports them, and back-off that the whole host respects.
- A refusal is respected. A page that asks for proof of being human is never retried: that board
  is left alone for a day, then two, then four. Five refusals in a row end the run for that host.
- A user agent that names this project and links here.
- Other careers pages are read only where `robots.txt` allows it, once per job. A site whose
  first five pages do not describe their job is left alone for a month.

## What it doesn't do

- No sign-ins, no CAPTCHAs, no way around a block. LinkedIn, Indeed, Glassdoor and Handshake are
  never read.
- No scoring and no applying. It finds and filters; judging is someone else's job.
- It does not see everything. Workday asks most callers from a data centre to prove they are
  human, so a run on GitHub Actions reads few of its boards. The ones it could not read are named
  in `health.json`, and their jobs from the public lists still come through, without the text.
  From an ordinary connection, `job-radar run --systems workday --push` adds them.
- It is not punctual. GitHub starts scheduled runs late, sometimes by hours. The schedule asks
  every half hour, and a run ends at once when the published jobs are less than 90 minutes old.
- Companies with their own careers system appear only when a list links to them.
- SmartRecruiters gives the same empty answer for a company without openings and for one that
  does not exist, so a dead board there looks empty.

## Where things are

| | |
|---|---|
| `adapters/` | One file per job-board system, behind the interface in `base.py` |
| `sources/` | The public lists, the hiring thread, single careers pages |
| `http.py` | Pacing, retries, conditional requests |
| `facts.py`, `places.py` | What a posting says: level, pay, closing date, where it is |
| `gates.py`, `profile.py` | What rules it out, and which of those rules apply |
| `pipeline.py` | One run, start to finish |
| `compare.py`, `dedupe.py` | New, changed, closed; several postings of one opening |
| `publish.py`, `state.py` | The files and the branch |

The profile of the scheduled run is a repository secret (`JOB_RADAR_PROFILE`), and run logs hold
counts only.
