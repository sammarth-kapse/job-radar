"""What a posting says about itself: type, level, years, pay, closing date.

These are readings, not decisions. Whether a senior job or a December deadline is a problem
is up to the gates.
"""

from __future__ import annotations

import re
from datetime import UTC, date, datetime, timedelta

from job_radar.models import Job, JobType, Level, Pay, PayUnit, from_date

# --- Type and level ---------------------------------------------------------------------------

_INTERN = re.compile(
    r"\b(intern(ship)?s?|co-?ops?|summer analyst|placement (student|year)|industrial placement"
    r"|praktik(um|ant)\w*|stage (de|en|pfe)|stagiaire|werkstudent\w*|working student)\b",
    re.I,
)
_STAFF = re.compile(
    r"(?<!technical )(?<!of )\bstaff\b(?! augment)|\bprincipal\b|\bdistinguished\b|\bfellow\b"
    r"|\b(tech(nical)?|team|engineering|squad) lead\b|^lead\b|\blead (software|backend|back-end"
    r"|platform|infrastructure|data|machine|ml|ai|site|systems?|cloud|devops|full|member|engineer"
    r"|developer|sre)|[,\-–(] ?lead\b(?! gen)|\bengineer(ing)? lead\b|\bdeveloper lead\b"
    r"|\bmanager\b|\bdirector\b|\bvp\b|\bvice president\b|\bhead of\b|\bchief\b|\bcto\b"
    r"|\bmanaging\b",
    re.I,
)
_MANAGES_THINGS = re.compile(r"\b(package|secrets?|task|memory|password|device) manager\b", re.I)
_SENIOR = re.compile(
    r"\b(senior|sr\.?|snr)(?!\w)|\b(engineer|developer|swe|sde) (iv|v|4|5)\b", re.I
)
_UP_TO_STAFF = re.compile(
    r"\b(senior|sr\.?|mid|ii|iii)\s*(/|or|,|&|and|-|–|to)\s*(staff|principal|lead)\b", re.I
)
_NEW_GRAD = re.compile(
    r"\b(new|recent|college|university|campus) (college )?grad(uate)?s?\b|\bgraduates?\b"
    r"|\bearly[- ]careers?\b|\bearly talent\b|\buniversity\b|\bcampus\b|\b20\d\d (start|grads?)\b",
    re.I,
)
_ENTRY = re.compile(
    r"\b(junior|jr\.?|entry[- ]level|associate|apprentice|trainee)(?!\w)"
    r"|\b(engineer|developer|swe|sde|programmer|analyst|engineering) (i|1)\b(?!\+)",
    re.I,
)
_MID = re.compile(
    r"\b(engineer|developer|swe|sde|programmer) (ii|iii|2|3)\b|\bmid[- ]level\b", re.I
)


def type_of(job: Job) -> JobType:
    if _INTERN.search(job.title) or _INTERN.search(job.kind_hint):
        return "Intern"
    return "Intern" if "intern" in job.level_hint.lower() else "FT"


def is_for_new_grads(title: str) -> bool:
    return bool(_NEW_GRAD.search(title))


def level_of(job: Job) -> Level | None:
    title = _MANAGES_THINGS.sub("", job.title)
    if job.type == "Intern":
        return "intern"
    # A title that spans rungs, "Senior/Staff Engineer" or "Engineer II - Senior", counts as
    # the lowest one.
    if _STAFF.search(title) and not _UP_TO_STAFF.search(title):
        return "staff"
    for pattern, level in _LADDER:
        if pattern.search(title):
            return level
    if is_for_new_grads(job.kind_hint):
        return "new_grad"
    if asked := years_asked(job.text or ""):
        return "entry" if asked[0] <= 1 else "mid" if asked[0] <= 5 else "senior"
    hint = job.level_hint.lower()
    return "entry" if "entry" in hint else "mid" if "associate" in hint else None


_LADDER: list[tuple[re.Pattern[str], Level]] = [
    (_NEW_GRAD, "new_grad"),
    (_ENTRY, "entry"),
    (_MID, "mid"),
    (_SENIOR, "senior"),
]

_NUMBER_WORDS = {
    word: number
    for number, word in enumerate(
        [
            "zero",
            "one",
            "two",
            "three",
            "four",
            "five",
            "six",
            "seven",
            "eight",
            "nine",
            "ten",
            "eleven",
            "twelve",
        ]
    )
}
_NUMBER = rf"(\d{{1,2}}|{'|'.join(_NUMBER_WORDS)})"
_YEARS = re.compile(
    rf"\b{_NUMBER}\s*(?:\(\d+\)\s*)?(?:\+|plus|or more)?\s*(?:(?:-|–|—|to)\s*{_NUMBER}\s*\+?\s*)?"
    r"(?:years?|yrs?)\b(?:['’]s?)?(?=(?P<after>[^.;\n]{0,90}))",
    re.I,
)
_EXPERIENCE = re.compile(
    r"experien|working (with|in|as|on)|building|developing|writing|programming|software"
    r"|engineering|industry|professional|hands-on|designing|shipping|in a similar",
    re.I,
)


def years_asked(text: str) -> tuple[int, str] | None:
    """The fewest years of experience that any line asks for, with that line's words.

    "BS and 8 years, MS and 5, or PhD and 2" asks for 2: the lowest number is what a reader
    could qualify with, so it is the one that may count against a job.
    """
    found = [
        (_number(match[1]), f"{_line_start(text, match)}{match[0]}{match['after']}".strip())
        for match in _YEARS.finditer(text)
        if _EXPERIENCE.search(match["after"]) or _EXPERIENCE.search(_line_start(text, match))
    ]
    return min(found, default=None)


def _number(word: str) -> int:
    return int(word) if word.isdigit() else _NUMBER_WORDS[word.lower()]


def _line_start(text: str, match: re.Match[str]) -> str:
    return text[max(0, match.start() - 60) : match.start()].rsplit("\n", 1)[-1]


# --- Pay --------------------------------------------------------------------------------------

_MONEY = r"(?:US|CA|USD|CAD)?\s?([$€£])\s?(\d{1,3}(?:[,.]\d{3})+|\d+)(\.\d{1,2})?\s?([kK])?\b"
_RANGE = re.compile(
    rf"{_MONEY}(?:\s?(?:USD|EUR|GBP|CAD))?\s?(?:/?\s?(?:per |an? )?(?:hour|hr|year|yr|annum))?"
    rf"\s?(?:-|–|—|to|and|up to)+\s?{_MONEY.replace('([$€£])', '([$€£])?')}"
    r"(?P<after>[^\n]{0,60})"
)
_CURRENCY_AFTER = re.compile(
    r"(\d{2,3},\d{3})\s?(?:USD|EUR|GBP)\s?(?:-|–|to)\s?(\d{2,3},\d{3})\s?(?:USD|EUR|GBP)"
)
_SINGLE = re.compile(rf"{_MONEY}(?P<after>[^\n]{{0,40}})")
_PERKS = re.compile(
    r"\b(stipend|subsidy|reimburse\w*|allowance|meals?|housing|wellness|relocation|bonus|commuter)\b",
    re.I,
)
_UNIT_WORDS: list[tuple[re.Pattern[str], PayUnit]] = [
    (re.compile(r"\b(hour|hourly|hr|hrs)\b|/h\b", re.I), "hour"),
    (re.compile(r"\b(month|monthly|mo)\b", re.I), "month"),
    (re.compile(r"\b(week|weekly)\b", re.I), "week"),
    (re.compile(r"\b(year|yearly|annual|annually|annum|yr|salary)\b", re.I), "year"),
]
_PLAUSIBLE: dict[PayUnit, tuple[float, float]] = {
    "hour": (7, 500),
    "week": (300, 15_000),
    "month": (1_000, 60_000),
    "year": (15_000, 2_000_000),
}


def pay_in(text: str) -> Pay | None:
    """The first pay range in the text, or a single amount that names its unit."""
    for match in _RANGE.finditer(text):
        low = _amount(match[2], match[3], match[4] or match[8])
        high = _amount(match[6], match[7], match[8])
        near = match[0].removesuffix(match["after"]) + match["after"].split(". ")[0][:30]
        unit = _unit(near) or _unit(_line_start(text, match)) or _guess_unit(low)
        if unit and low <= high and _plausible(low, unit) and _plausible(high, unit):
            return Pay(match[0][: match.start("after") - match.start()].strip(), low, high, unit)
    if after := _CURRENCY_AFTER.search(text):
        return Pay(after[0], _amount(after[1], None, None), _amount(after[2], None, None), "year")
    for match in _SINGLE.finditer(text):
        amount = _amount(match[2], match[3], match[4])
        unit = _unit(match["after"][:20])
        around = _line_start(text, match)[-30:] + match["after"].split("+")[0][:30]
        if unit and _plausible(amount, unit) and not _PERKS.search(around):
            return Pay(match[0].strip(), amount, amount, unit)
    return None


def _amount(whole: str, cents: str | None, thousands: str | None) -> float:
    value = float(re.sub(r"[,.]", "", whole) + (cents or ""))
    return value * 1000 if thousands else value


def _unit(words: str) -> PayUnit | None:
    return next((unit for pattern, unit in _UNIT_WORDS if pattern.search(words)), None)


def _guess_unit(amount: float) -> PayUnit | None:
    return "hour" if 10 <= amount <= 200 else "year" if amount >= 25_000 else None


def _plausible(amount: float, unit: PayUnit) -> bool:
    low, high = _PLAUSIBLE[unit]
    return low <= amount <= high


# --- Closing date -----------------------------------------------------------------------------

_MONTHS = {
    name: number
    for number, names in enumerate(
        [
            "jan january",
            "feb february",
            "mar march",
            "apr april",
            "may",
            "jun june",
            "jul july",
            "aug august",
            "sep sept september",
            "oct october",
            "nov november",
            "dec december",
        ],
        start=1,
    )
    for name in names.split()
}
_MONTH = rf"({'|'.join(sorted(_MONTHS, key=len, reverse=True))})\.?"
_DATE = re.compile(
    rf"\b{_MONTH}\s+(\d{{1,2}})(?:st|nd|rd|th)?(?:,?\s*(20\d\d))?\b"
    rf"|\b(\d{{1,2}})(?:st|nd|rd|th)?\s+(?:of\s+)?{_MONTH}(?:,?\s*(20\d\d))?\b"
    r"|\b(20\d\d)-(\d\d)-(\d\d)\b"
    r"|\b(\d{1,2})/(\d{1,2})/(20\d\d|\d\d)\b",
    re.I,
)
_CLOSES = re.compile(
    r"applications? (?:\w+ ){0,6}?(?:accepted|considered|received|open|reviewed)\b[^.\n]{0,60}?"
    r"\b(?:until|through|by|before)\b"
    r"|\b(?:application|posting|position|job|requisition|role|opening|vacancy|window)s?"
    r"(?: \w+){0,7}? (?:deadline|clos(?:es?|ed|ing)|expires?|ends?|end date|until|through)\b"
    r"|deadline (?:to apply|for appl)|closing date|apply (?:by|before|no later than)\b"
    r"|(?:deadline|end date|close date)\s*:|submit (?:\w+ ){0,6}(?:by|before|no later than)\b",
    re.I,
)


# "The internship runs from May 17 through August 6" is about the work, not the application.
_ABOUT_THE_WORK = re.compile(
    r"\b(from|runs?|starts?|begins?|lasts?|weeks?|term|assignment)\b", re.I
)


def deadline_in(text: str, today: date | None = None) -> datetime | None:
    """A closing date given in words, such as "applications are accepted until December 25"."""
    now = today or datetime.now(UTC).date()
    for match in _CLOSES.finditer(text):
        if _ABOUT_THE_WORK.search(match[0]):
            continue
        nearby = re.split(r"\.\s+(?=[A-Z])", text[match.end() : match.end() + 60])[0]
        if (found := _DATE.search(nearby)) and (day := _day(found, now)):
            return from_date(day)
    return None


def _day(match: re.Match[str], today: date) -> date | None:
    month1, day1, year1, day2, month2, year2, y, m, d, us_month, us_day, us_year = match.groups()
    try:
        if y:
            return date(int(y), int(m), int(d))
        if us_month:
            return date(
                int(us_year) + (2000 if len(us_year) == 2 else 0), int(us_month), int(us_day)
            )
        month = _MONTHS[(month1 or month2).lower()]
        number, year = int(day1 or day2), year1 or year2
        if year:
            return date(int(year), month, number)
        day = date(today.year, month, number)
        # "Until January 5", read in December, is next January. Read in spring, it is past.
        return day.replace(year=today.year + 1) if today - day > timedelta(days=180) else day
    except ValueError:
        return None


# --- Internship term --------------------------------------------------------------------------

_TERM = re.compile(
    r"\b(spring|summer|fall|autumn|winter)(?: (?:intern(?:ship)?|co-?op))?[\s,'’]*(20\d\d)\b"
    r"|\b(20\d\d) (spring|summer|fall|autumn|winter)\b",
    re.I,
)


def terms_in(words: str) -> list[str]:
    """`Software Intern (Summer 2027)` → `["summer_2027"]`."""
    found = [((m[1] or m[4]).lower(), m[2] or m[3]) for m in _TERM.finditer(words)]
    return sorted({f"{season.replace('autumn', 'fall')}_{year}" for season, year in found})
