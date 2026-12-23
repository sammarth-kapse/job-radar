"""The gates: does a posting rule itself out?

Every gate answers `pass`, `skip` or `unclear`, and quotes the words that led there. Two
rules shape all of them:

1. Unclear passes. A good job that is thrown away is never seen again, while an extra one
   costs a minute of reading. So a gate skips only on words that leave no other reading.
2. Sentences are read, not single words. "Must be able to obtain a clearance" and "no
   clearance required" share every keyword and mean opposite things.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from functools import lru_cache

from job_radar.facts import years_asked
from job_radar.models import Gate, Job, Verdict
from job_radar.places import ELSEWHERE, EUROPE, US, is_worldwide, place_in_title, regions_of
from job_radar.profile import Profile
from job_radar.text import snippet

# --- Sentences --------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Statement:
    words: str
    optional: bool
    """It stands under a heading such as "Nice to have", so it asks for nothing."""
    bullet: bool = False


_OPTIONAL_HEADING = re.compile(
    r"\b(nice to haves?|preferred|bonus|plus(es)?|desired|desirable|we value|ideal(ly)?|extra"
    r"|great to have|good to have|optional|stand out|even better|a plus)\b",
    re.I,
)
_SPELLINGS = [
    (re.compile(pattern), plain)
    for pattern, plain in [
        (r"\bU\.\s?S\.\s?A\.?", "USA"),
        (r"\bU\.\s?S\.?(?=\W|$)", "US"),
        (r"\bU\.K\.?", "UK"),
        (r"\bPh\.\s?D\.?", "PhD"),
        (r"\bB\.\s?(S|A|Sc)\.?(?=\W)", r"B\1"),
        (r"\bM\.\s?(S|Sc|Eng)\.?(?=\W)", r"M\1"),
        (r"\b(e\.g|i\.e)\.", "eg"),
        (r"[’‘`]", "'"),
        (r"[“”]", '"'),
    ]
]


# Pasted text often loses the space: "a strong record.Must be returning to school".
# And a question keeps its answer: "Is a clearance required? No".
_SENTENCE_END = re.compile(
    r"(?<=[.!?;])\s+(?=[A-Z(\"*])(?!(?:Yes|No)\b)|(?<=[a-z]{3}\.)(?=[A-Z][a-z])"
)


@lru_cache(maxsize=512)
def statements(text: str) -> tuple[Statement, ...]:
    """Split a posting into sentences, each knowing whether its section is a wish list."""
    for pattern, plain in _SPELLINGS:
        text = pattern.sub(plain, text)
    lines = text.split("\n")
    found: list[Statement] = []
    optional = False
    for number, line in enumerate(lines):
        bullet = line.startswith("- ")
        if not bullet and _is_heading(line):
            optional = bool(_OPTIONAL_HEADING.search(line))
            following = lines[number + 1] if number + 1 < len(lines) else ""
            if line.endswith((":", "?")) and len(following) <= 60:
                # "US Citizenship Required:" with its "No" on the next line is one statement.
                line = f"{line} {following}"
        for sentence in _SENTENCE_END.split(line):
            found.append(Statement(sentence.strip(), optional, bullet))
    return tuple(found)


def _is_heading(line: str) -> bool:
    return (
        len(line) <= 90
        and (line.endswith((":", "?")) or not re.search(r"[.!;,]$", line))
        and (len(line.split()) <= 10)
    )


# --- Title, place and level -------------------------------------------------------------------

_CODING = re.compile(
    r"\b(python|java|javascript|typescript|c\+\+|golang|rust|kotlin|scala|c#|sql|linux|git"
    r"|kubernetes|docker|algorithms?|data structures|computer science|programming|coding"
    r"|software (development|engineering)|distributed systems?|apis?|microservices?|backend"
    r"|machine learning|databases?|aws|cloud|devops|site reliability|sre|terraform|ci/cd|gpus?"
    r"|pytorch)(?!\w)",
    re.I,
)
# Programs for students and graduates have the vaguest titles: "Technical Intern (Seasonal)".
_TECHNICAL = re.compile(
    r"engineer|technic|technolog|software|comput|digital|data|develop|program|\btech\b|r&d", re.I
)
_EARLY = {"intern", "new_grad", "entry"}
_ENGINEER = re.compile(r"\b(engineer|developer|programmer|technical staff|architect)\b", re.I)
ENOUGH_CODING = 3
PLENTY_OF_CODING = 7
TOO_SHORT_TO_TELL = 1_000


def title_family(job: Job, profile: Profile) -> Gate:
    """Is this the kind of work the profile is after?

    The title decides when it can. When it cannot, the text does: a job whose text names
    enough programming passes as unclear.
    """
    if job.system != "hn":
        return _title_family(job, job.title, profile)
    # One ad on Hacker News lists several roles. One that fits is enough.
    roles = [role for role in re.split(r"\s*[|,;/]\s*|\s+(?:and|&)\s+", job.title) if role]
    gates = [_title_family(job, role, profile) for role in roles or [job.title]]
    return min(gates, key=lambda gate: ("pass", "unclear", "skip").index(gate.result))


def _title_family(job: Job, title: str, profile: Profile) -> Gate:
    name = "title_family"
    title = title.replace("_", " ")  # "Software Architect_HC" ends in a word of its own.
    if match := profile.titles.never.search(title):
        return Gate("skip", name, match[0])
    if match := profile.titles.want.search(title):
        return Gate("pass", name, match[0])
    match = profile.titles.maybe.search(title)
    vague = job.level in _EARLY and _TECHNICAL.search(title)
    if job.text is None:
        if match or vague:
            return Gate("unclear", name, match[0] if match else title)
        return Gate("skip", name, "no title word matches")
    signals = sorted({found[0].lower() for found in _CODING.finditer(job.text)})
    enough = ENOUGH_CODING if match or vague else PLENTY_OF_CODING
    short = bool(match) and len(job.text) < TOO_SHORT_TO_TELL
    if (match or vague or _ENGINEER.search(title)) and (len(signals) >= enough or short):
        job.flag("title_unclear")
        return Gate("unclear", name, f"text names: {', '.join(signals[:6])}")
    if match or vague:
        return Gate("skip", name, f"title unclear, text names only: {', '.join(signals) or '-'}")
    return Gate("skip", name, "no title word matches")


def location(job: Job, profile: Profile) -> Gate:
    """Skips only when every place is known and none of them is in a wanted region."""
    name = "location"
    wanted = profile.types[job.type].regions
    named = [(place, regions_of(place)) for place in job.locations]
    regions = frozenset[str]().union(*(found for _, found in named))
    unknown = [place for place, found in named if not found]
    if not regions:
        # "Remote", but the title ends in "- Austin, TX", or the source names an office.
        regions = regions_of(place_in_title(job.title)) or frozenset[str]().union(
            *(regions_of(hint) for hint in job.place_hints)
        )
        unknown = [] if regions else unknown
    reachable = regions & wanted
    if reachable:
        job.region = US if US in reachable else sorted(reachable)[0]
        return Gate("pass", name)
    places = "; ".join(job.locations or job.place_hints)
    if unknown or not regions:
        return Gate("unclear", name, snippet(places) or "no location given")
    if any(is_worldwide(place) for place in job.locations):
        job.flag("worldwide")  # Includes every region, if the company can hire there.
        return Gate("unclear", name, snippet(places))
    if job.remote and regions == {ELSEWHERE} and not job.locations:
        return Gate("unclear", name, snippet(places))
    return Gate("skip", name, snippet(places))


def level(job: Job, profile: Profile) -> Gate:
    name = "level"
    if job.system == "hn":
        return Gate("pass", name)  # Several roles, several levels.
    if job.level in profile.skip_levels:
        return Gate("skip", name, f"{job.level}: {job.title}")
    asked = years_asked(job.text or "") if job.type == "FT" else None
    if asked and asked[0] > profile.max_years:
        return Gate("skip", name, snippet(asked[1]))
    if job.level == "senior":
        job.flag("senior")
        return Gate("unclear", name, f"senior: {snippet(asked[1]) if asked else 'by its title'}")
    return Gate("pass", name)


# --- Citizenship and clearance ----------------------------------------------------------------

_CITIZEN = re.compile(
    r"\b(US|USA|United States|American)\s+(citizen(s|ship)?\b|nationals\b"
    r"|national(?=\s*([,.;)/]|$|or\b|and\b)))"  # Not "US national security".
    r"|\bcitizen(s|ship)? of the (US|United States)\b|\bUS[- ]?persons?\b"
    r"|\b(lawful|US) permanent residen(ts?|cy)\b|\bpermanent residents? of the (US|United States)\b"
    r"|\bgreen card\b",
    re.I,
)
_FAIR_HIRING = re.compile(
    r"regardless of|without regard|discriminat|equal (employment )?opportunit|irrespective"
    r"|(citizenship|immigration) status|protected (class|status|characteristic)",
    re.I,
)
_NOT_REQUIRED = re.compile(
    r"\b(not|no|never)\b[^.]{0,40}\b(requir|need|necessary|mandatory)"
    r"|n't (require|need)|required\s*[?:]+\s*(no|none|n/?a)\b",
    re.I,
)
_LICENCE_NOTICE = re.compile(
    r"\bexcept (for|that)\b|\bother than\b|licen[sc]e (review|may|might)|may (require|need) "
    r"(an? )?(export )?licen[sc]e|subject to (an )?export licen[sc]e|foreign (nationals?|persons?)",
    re.I,
)
_ANOTHER_WAY_IN = re.compile(
    r"\bor\b[^.]{0,120}\b(authori[sz]ed to work|eligible (to|for)|work authori[sz]ation"
    r"|(valid|work|employment|long[- ]term) visa|visa holders?|able to obtain"
    r"|(a|an|export|required|government|necessary) (licen[sc]e|exemption|authori[sz]ations?"
    r"|approvals?))"
    r"|\beither (be )?\(?(A|i|1)\)|\bany applicable\b",  # The other ways follow on later lines.
    re.I,
)
_REQUIRED = re.compile(
    r"\b(must|shall|require[sd]?|requirements?|requiring|only|mandatory|proof of|needs? to be"
    r"|(limited|restricted) to|have to be|verification of)\b",
    re.I,
)
# "Security clearance requirements:", when what follows does not say which.
_ONLY_A_HEADING = re.compile(
    r"^(security )?clearance( requirements?| level)?\s*:?"
    r"(?!.*(secret|\bTS\b|active|obtain|must|yes))",
    re.I,
)
# "H-1B and green card sponsorship available" is the opposite of a demand.
_OFFERS_HELP = re.compile(
    r"\b(visa|green card|H-?1B)\b[^.]{0,40}\b(sponsor|support|assist)[^.]*"
    r"(?<!not )(?<!no )\b(available|offered|provided|for|candidates)\b",
    re.I,
)
# A bullet that opens with it: "- U.S. citizen willing to undergo a background investigation".
_DEMANDS_CITIZEN = re.compile(
    r"^- (an? )?(US|United States) citizen(ship)?\b(?!.*(welcome|encourag))"
)
# Strong enough to count even under "Preferred qualifications".
_PLAINLY_REQUIRED = re.compile(
    r"\b(status|citizenship|clearance|citizen)\s+(is |are )?(required|mandatory)\b"
    r"|\bmust (be|have|possess|hold|qualify)\b",
    re.I,
)
_CLEARANCE = re.compile(
    r"\b(security|secret|top[- ]secret|TS|DoD|DOE|government|federal|interim|active|[QL][- ]level|"
    r"[QL])\b[^.]{0,40}\bclearances?\b|\bclearances?\b[^.]{0,40}\b(secret|TS|government|level)\b"
    r"|\bTS/SCI\b",
    re.I,
)
_NO_CLEARANCE = re.compile(
    r"clearances?[^.?:]{0,70}[?:]\s*(none|no|n/?a|not (required|applicable))\b"
    r"|\bno (security |active )?clearances?\b"
    r"|clearances? (is |are )?not (required|needed|necessary)"
    r"|\b(not|n't)\b[^.]{0,30}(require|need)[^.]{0,40}clearance|without an? ([\w-]+ )?clearance",
    re.I,
)
_WISH = re.compile(
    r"\b(plus|prefer\w*|nice|desir\w*|bonus|differential|beneficial|helpful"
    r"|advantage\w*|ideal\w*|optional)\b",
    re.I,
)
_SOMETIMES = re.compile(
    r"\bmay (also )?(be )?(requir|need|ask|necess)|\bsome (roles|positions|projects|teams)\b"
    r"|\bcertain (roles|positions|projects)\b|\bif (required|needed|applicable)\b|\bdepending on\b"
    r"|\bcould require\b|\bmight\b|\bany (required )?(citizenship|(security )?clearance)\b",
    re.I,
)
_ASKS_CLEARANCE = re.compile(
    r"clearances?( level| required| type)?\s*:\s*(active |current )?(top |TS|secret|DoD|DOE)"
    r"|\b(must|requir\w*|abilit(y|ies) to|able to|eligib\w*|possess\w*|hold\w*|active|current(ly)?"
    r"|maintain\w*|obtain\w*)\b",
    re.I,
)


def citizenship_required(job: Job, profile: Profile) -> Gate:
    """US citizenship, permanent residency, "US person" status or a clearance."""
    name = "citizenship_required"
    doubt: str | None = None
    title = Statement(statements(job.title)[0].words, optional=False, bullet=True)
    for said in (title, *statements(job.text or "")):
        words = said.words
        if words.endswith("?"):
            continue
        if _ONLY_A_HEADING.match(words):
            continue
        if _OFFERS_HELP.search(words) and not _NO_SPONSOR.search(words):
            continue
        optional = said.optional and not _PLAINLY_REQUIRED.search(words)
        if _CITIZEN.search(words) and not _FAIR_HIRING.search(words):
            if _NOT_REQUIRED.search(words):
                continue
            if _LICENCE_NOTICE.search(words) or _ANOTHER_WAY_IN.search(words):
                job.flag("export_control")
                doubt = doubt or words
            elif optional or _WISH.search(words) or _SOMETIMES.search(words):
                doubt = doubt or words
            elif (
                _REQUIRED.search(words)
                or _DEMANDS_CITIZEN.search(words)
                or len(words.split()) <= (12 if said.bullet else 8)
            ):
                return Gate("skip", name, snippet(words))
            else:
                doubt = doubt or words
        if _CLEARANCE.search(words) and not _NO_CLEARANCE.search(words):
            if optional or _WISH.search(words):
                job.flag("clearance_preferred")
            elif said is not title and (  # In a title, to name it is to ask for it.
                _SOMETIMES.search(words) or not _ASKS_CLEARANCE.search(words)
            ):
                doubt = doubt or words
            else:
                return Gate("skip", name, snippet(words))
        if re.search(r"\bexport[- ]control|\bITAR\b|\bEAR\b", words):
            job.flag("export_control")
    return Gate("unclear", name, snippet(doubt)) if doubt else Gate("pass", name)


# --- Sponsorship and the right to work --------------------------------------------------------

_QUESTION = re.compile(r"\?\s*\*?$|^\W*(do|does|will|are|is|would|have) you\b", re.I)
_NO = r"\b(not|no|unable|cannot|without|never|ineligible|nor|neither|unavailable)\b|n't\b"
# "Company-sponsored benefits do not apply" is about something else.
_SPONSOR = r"\b(?<!-)(sponsor(s|ship|ships|ing)?|be sponsored)\b"
_NO_SPONSOR = re.compile(
    rf"({_NO})[^.]{{0,110}}{_SPONSOR}|{_SPONSOR}[^.]{{0,60}}({_NO})"
    rf"|{_SPONSOR}[^.:]{{0,40}}:\s*(no|none|n/?a)\b",
    re.I,
)
_SPONSORS = re.compile(
    r"\bwe (do |can |will |also |are able to |are happy to )*sponsor\b"
    r"|\b(visa|immigration|H-?1B)\b[^.]{0,40}\b(available|offered|provided|supported)\b"
    r"|\b(offer|provide|support)s?\b[^.]{0,40}\b(visa|immigration|H-?1B)\b"
    r"|\b(will(ing)?|open|able|happy) to (consider )?sponsor"
    r"|\bsponsorship ((is|(may|can|could|might) be) )?(available|considered|possible|offered)"
    r"|\bvisa sponsorship\s*:?\s*(yes|available)",
    re.I,
)
_FOREVER = re.compile(
    r"\b(now|currently|current|present)\b[^.]{0,25}\bfuture\b|\b(any|some) (time|point)\b"
    r"|\bin the future\b|\bnever\b|\bongoing basis\b|\bindefinite|\bunrestricted\b"
    r"|without (any )?restrictions?|\bpermanent(ly)?\b|\blong[- ]term\b",
    re.I,
)
# Upper case only: "opt" is also a verb.
_NO_STUDENT_VISA = re.compile(
    r"\b([Nn]ot?|[Uu]nable|[Cc]annot|[Ii]neligible|[Nn]or|[Ww]ithout)\b[^.]{0,130}"
    r"\b((STEM[- ]?)?OPT|CPT|F-?1)\b"
    r"|\b(OPT|CPT|F-?1)\b[^.]{0,60}\b(not|ineligible|excluded|unable)\b"
)
_WELCOMES = re.compile(
    r"\b(accept\w*|welcome\w*|encourage\w*|(are|is) (eligible|fine|ok)|may apply|consider\w*)\b",
    re.I,
)
_NEVER_FOR_INTERNS = re.compile(r"\b(CPT|F-?1)\b|\b(student )?visa holders\b")
_RIGHT_TO_WORK = re.compile(
    r"\bright to (live and |legally )?work\b|\b(eligib|authori[sz]|entitl|permi)\w*\b[^.]{0,30}"
    r"\bto (live and |legally )?work (in|for|within) (?!an?\b)|\b(valid|existing) (work )?"
    r"(permit|visa)\b|\bwork permit\b",
    re.I,
)
# "We cannot sponsor candidates with citizenship from Russia" says that others can be sponsored.
_SOME_NATIONALITIES = re.compile(
    r"\b(citizen(s|ship)?|nationals?|passports?) (from|of)\b(?! (the )?(US|UK|EU|United|European))"
    r"|\b(Russian?|Belarus(ian)?|Iran(ian)?|Syrian?|North Korean?)\b",
    re.I,
)
_MUST_ALREADY = re.compile(
    r"\b(must|require[sd]?|need(ed)? to|only|already|existing|valid|essential|necessary)\b", re.I
)


def sponsorship(job: Job, profile: Profile) -> Gate:
    """Three refusals that share their keywords.

    "Not now or in the future" is a company's policy. "Not for this role" limits one opening,
    so it is only flagged. And in Europe the question is the right to work in that country,
    which gets a gate name of its own.
    """
    name = "no_sponsorship"
    offered = never = this_role = abroad = None
    for said in statements(job.text or ""):
        words = said.words
        if _QUESTION.search(words) or "export" in words.lower():
            continue  # "Without sponsorship for an export license" is not about visas.
        if _SOME_NATIONALITIES.search(words):
            continue
        refuses = bool(_NO_SPONSOR.search(words))
        shuts_students = bool(_NO_STUDENT_VISA.search(words)) and not _WELCOMES.search(words)
        if _SPONSORS.search(words) and not refuses:
            offered = offered or words
        if job.type == "Intern":
            if shuts_students and _NEVER_FOR_INTERNS.search(words):
                never = never or words
        elif shuts_students or (refuses and _FOREVER.search(words)):
            never = never or words
        if refuses:
            this_role = this_role or words
        must_already = (
            _RIGHT_TO_WORK.search(words)
            and _MUST_ALREADY.search(words)
            and not _SOMETIMES.search(words)
        )
        if job.region == EUROPE and (refuses or must_already):
            abroad = abroad or words
    if offered:
        job.flag("sponsorship_offered")
    if abroad:
        # "Must be authorized to work in Ireland. Sponsorship may be available for some roles."
        verdict: Verdict = "unclear" if offered else "skip"
        return Gate(verdict, "right_to_work_required", snippet(abroad))
    if never:
        return Gate("unclear" if offered else "skip", name, snippet(never))
    if this_role and not offered:
        job.flag("no_sponsorship_this_role")
        return Gate("unclear", name, snippet(this_role))
    return Gate("pass", name)


# --- Degree and graduation --------------------------------------------------------------------

_UNDERGRAD_ONLY = re.compile(
    r"\brising (sophomore|junior|senior)s?\b|\b(sophomore|junior)s?( status| standing)?"
    r"(/|,? or |, | and )(a )?(rising )?(junior|senior)s?\b(?![- ]level)"
    r"|\b(current|currently|enrolled|pursuing|must be|open to)\b[^.]{0,50}\bundergraduates?\b",
    re.I,
)
_BACHELOR = re.compile(r"\b(bachelor'?s?|BS|BA|BSc|undergraduate)\b", re.I)
# "MS" and "BS" count in capitals only; the words around them in any case.
_BEYOND_BACHELOR = re.compile(
    r"\b(MSc?|MEng|PhD)\b"
    r"|(?i:\bmaster'?s?\b|\bgrad(uate)? (students?|degree|program|school|level)\b"
    r"|\bgraduate or undergraduate|undergraduates?( students?)?(/| or | and |, )(post)?graduate"
    r"|\badvanced degree|\bpost-?grad|\bdoctora"
    r"|\b(degree|bachelor'?s?( degree)?|BS) or (higher|above|equivalent)\b)"
)
_PHD = re.compile(r"\bph\.?\s?d\b|\bdoctora(l|te)\b", re.I)
_BELOW_PHD = re.compile(r"\b(MSc?|MEng|BSc?)\b|(?i:\b(master|bachelor)'?s?\b)")

# "Enrolled in an undergraduate, graduate, or PhD program" is open to everyone.
_ALL_LEVELS = re.compile(r"\b(under)?graduate( students?)?(,| or| and|/)[ \w,/]{0,20}ph\.?d", re.I)
_RECENT_GRADUATE = re.compile(r"\brecent(ly)? (\w+ )?grad", re.I)


def degree(job: Job, profile: Profile) -> Gate:
    """Programs for undergraduates only, or for PhDs only."""
    name = "degree"
    if job.type == "FT" and job.level not in ("new_grad", "entry") and not _PHD.search(job.title):
        return Gate("pass", name)
    said = statements(job.text or "")
    text = " ".join(one.words for one in said)
    if profile.degree != "phd":
        if _PHD.search(job.title) and not _BELOW_PHD.search(job.title):
            verdict: Verdict = "unclear" if _BELOW_PHD.search(text) else "skip"
            return Gate(verdict, name, job.title)
        for one in said:
            if re.search(r"\b(pursuing|enrolled|candidates?)\b", one.words, re.I) and _PHD.search(
                one.words
            ):
                if _ALL_LEVELS.search(one.words):
                    break
                if not _BELOW_PHD.search(text) and not one.optional:
                    return Gate("skip", name, snippet(one.words))
                break
    program = job.type == "Intern" or job.level == "new_grad"
    if program and profile.degree != "bachelors" and not _BEYOND_BACHELOR.search(text):
        for one in said:
            if _UNDERGRAD_ONLY.search(one.words) and not one.optional:
                open_to_more = any(
                    more.search(one.words) for more in (_WISH, _WELCOMES, _RECENT_GRADUATE)
                )
                return Gate("unclear" if open_to_more else "skip", name, snippet(one.words))
        for one in said:
            if job.type == "Intern" and _BACHELOR.search(one.words) and not one.optional:
                job.flag("bachelors_named")
                return Gate("unclear", name, snippet(one.words))
    return Gate("pass", name)


_SEASONS = {
    "spring": (1, 6),
    "summer": (5, 9),
    "fall": (8, 12),
    "autumn": (8, 12),
    "winter": (11, 15),
}
_MONTH_NUMBERS = {
    month: number
    for number, month in enumerate(
        ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"],
        start=1,
    )
}
_WHEN = re.compile(
    r"\b(?:(?P<season>spring|summer|fall|autumn|winter)|(?P<month>jan|feb|mar|apr|may|jun|jul|aug"
    r"|sep|oct|nov|dec)[a-z]*\.?)[\s,/-]*(?:of )?(?P<year>20\d\d)\b|\b(?P<only>20\d\d)\b"
    r"|\b(?P<bare>jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?(?=\s*(?:-|–|to|and|or|/))",
    re.I,
)
_GRADUATING = re.compile(
    r"\bgraduat(e|es|ing|ion)\b(?! (school|from))|\bclass of\b|\bdegree (by|in|between)\b"
    r"|\bcomplet\w+ (your |their |a )?(degree|studies)\b",
    re.I,
)
# "Summer 2027 internship" and "after the internship in Summer 2027" are not graduation dates.
_PROGRAM_DATE = re.compile(
    r"\b(spring|summer|fall|autumn|winter)[\s,']*(of )?(20\d\d)?\s*"
    r"(intern\w*|co-?op\w*|program\w*|term|session|cohort|position|role)\b"
    r"|\b(intern(ship)?|co-?op|program|role|position)s?\b[^.,;]{0,30}"
    r"\b(spring|summer|fall|autumn|winter)[\s,']*(20\d\d)?",
    re.I,
)
FIRST, LAST = -10_000, 10_000


def graduation_window(job: Job, profile: Profile) -> Gate:
    """Programs that name when their people graduate."""
    name = "graduation_window"
    mine = [
        _month_index(*map(int, month.split("-"))) for month in profile.types[job.type].graduation
    ]
    if not mine or (job.type == "FT" and job.level not in ("new_grad", "entry")):
        return Gate("pass", name)
    named: list[tuple[int, int, str]] = []
    for said in statements(job.text or ""):
        if _GRADUATING.search(said.words) and (window := graduation_months(said.words)):
            named.append((*window, said.words))
    if not named:
        return Gate("pass", name)
    evidence = snippet(named[0][2])
    job.flag("graduation_window")
    if any(first <= month <= last for first, last, _ in named for month in mine):
        return Gate("pass", name, evidence)
    if any(_WISH.search(words) or _WELCOMES.search(words) for _, _, words in named):
        return Gate("unclear", name, evidence)
    if job.type == "FT" and all(first > max(mine) for first, _, _ in named):
        return Gate("unclear", name, evidence)  # Asks for someone who finishes even later.
    return Gate("skip", name, evidence)


def graduation_months(words: str) -> tuple[int, int] | None:
    """`between December 2027 and June 2028` → first and last month, counted from year 0."""
    words = _PROGRAM_DATE.sub("", words)
    spans: list[tuple[int, int]] = []
    found = list(_WHEN.finditer(words))
    for number, match in enumerate(found):
        if match["season"]:
            first, last = _SEASONS[match["season"].lower()]
            year = int(match["year"])
            spans.append((_month_index(year, first), _month_index(year, last)))
        elif match["month"]:
            at = _month_index(int(match["year"]), _MONTH_NUMBERS[match["month"].lower()[:3]])
            spans.append((at, at))
        elif match["only"]:
            spans.append(
                (_month_index(int(match["only"]), 1), _month_index(int(match["only"]), 12))
            )
        else:  # "May - August 2028": the year follows the second month.
            later = next((m for m in found[number + 1 :] if m["year"]), None)
            if later:
                at = _month_index(int(later["year"]), _MONTH_NUMBERS[match["bare"].lower()])
                spans.append((at, at))
    if not spans:
        return None
    first, last = min(span[0] for span in spans), max(span[1] for span in spans)
    if re.search(
        r"\b(or later|or after|onwards?|and beyond|or beyond|after|no earlier)\b", words, re.I
    ):
        last = LAST * 12
    if re.search(r"\b(by|before|prior to|no later than|or earlier|or sooner|until)\b", words, re.I):
        first = FIRST
    return first, last


def _month_index(year: int, month: int) -> int:
    return year * 12 + month - 1


# --- Kind of program --------------------------------------------------------------------------

_LONG_PROGRAM = re.compile(
    r"\bapprentice(ship)?\b|\bplacement year\b|\byear in industry\b|\b(12|13)[- ]month\b"
    r"|\bindustrial placement\b|\b(year|yearlong|year-long) placement\b|\bwerkstudent\w*"
    r"|\bstudentische\b|\bausbildung\b|\bduales studium\b|\balternan\w+\b",
    re.I,
)


# Depends on the country: a job for enrolled students in Germany, any internship elsewhere.
_WORKING_STUDENT = re.compile(r"\bworking student\b", re.I)


def program_type(job: Job, profile: Profile) -> Gate:
    """European programs that need a year, or enrolment in that country."""
    name = "program_type"
    if job.type != "Intern" or job.region != EUROPE:
        return Gate("pass", name)
    if match := _LONG_PROGRAM.search(job.title):
        return Gate("skip", name, match[0])
    for words in (job.title, *(said.words for said in statements(job.text or ""))):
        if _LONG_PROGRAM.search(words) or _WORKING_STUDENT.search(words):
            return Gate("unclear", name, snippet(words))
    return Gate("pass", name)


# --- All of them ------------------------------------------------------------------------------

Rule = Callable[[Job, Profile], Gate]
FROM_LISTING: tuple[Rule, ...] = (title_family, location, level)
FROM_TEXT: tuple[Rule, ...] = (
    citizenship_required,
    sponsorship,
    degree,
    graduation_window,
    program_type,
)


def judge(job: Job, profile: Profile) -> Gate:
    """Run the gates in order. The first skip decides; otherwise the first doubt is reported."""
    job.flags = []
    doubt: Gate | None = None
    for rule in FROM_LISTING + (FROM_TEXT if job.text is not None else ()):
        gate = rule(job, profile)
        if gate.result == "pass":
            continue
        action = profile.action(job.type, gate.name)
        if action == "off":
            continue
        if gate.result == "skip" and action == "skip":
            return gate
        if gate.result == "skip":
            job.flag(gate.name)
        doubt = doubt or Gate("unclear", gate.name, gate.evidence)
    if doubt:
        return doubt
    if job.text is None:
        job.flag("text_missing")
        return Gate("unclear", "text_missing", "only the listing was read")
    return Gate("pass", "all")
