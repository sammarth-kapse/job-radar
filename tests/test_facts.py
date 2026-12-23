from __future__ import annotations

from datetime import date

import pytest

from job_radar.facts import deadline_in, level_of, pay_in, terms_in, type_of, years_asked
from job_radar.models import Job

DECEMBER = date(2026, 12, 23)


@pytest.mark.parametrize(
    ("words", "closes"),
    [
        ("Applications will be accepted at least until December 25, 2026.", "2026-12-25"),
        ("This position will be posted until January 5", "2027-01-05"),
        ("The application window is expected to close on: 01/22/2027", "2027-01-22"),
        ("Apply by 31 December 2026", "2026-12-31"),
        ("The job posting is expected to close by Dec. 30.", "2026-12-30"),
        ("Job Posting End Date\nJanuary 4, 2027", "2027-01-04"),
        ("Applications are accepted on an ongoing basis.", None),
        ("The position runs from May 17 through August 6, 2027.", None),
        ("This position closes when filled. We were founded on March 3, 2001.", None),
    ],
)
def test_closing_dates_given_in_words(words: str, closes: str | None) -> None:
    found = deadline_in(words, DECEMBER)
    assert (found and found.date().isoformat()) == closes


@pytest.mark.parametrize(
    ("words", "low", "high", "unit"),
    [
        ("The base salary range is $120,000 - $160,000 per year", 120_000, 160_000, "year"),
        ("Pay: $20-$25/hr", 20, 25, "hour"),
        ("USD $45.00 to $60.50 per hour", 45, 60.5, "hour"),
        ("$150K – $200K • equity", 150_000, 200_000, "year"),
        ("is estimated to be $6,700/month", 6_700, 6_700, "month"),
        ("The base pay is 184,000 USD - 287,500 USD", 184_000, 287_500, "year"),
        ("£45,000 - £50,000", 45_000, 50_000, "year"),
        (
            "is $155,000 to $400,000 USD. Your base salary (or hourly wage)",
            155_000,
            400_000,
            "year",
        ),
        (
            "The salary for this role is $11,000 per month + housing stipend",
            11_000,
            11_000,
            "month",
        ),
    ],
)
def test_pay(words: str, low: float, high: float, unit: str) -> None:
    pay = pay_in(words)
    assert pay is not None
    assert (pay.low, pay.high, pay.unit) == (low, high, unit)


@pytest.mark.parametrize(
    "words",
    [
        "We raised $200M - $300M from great investors.",
        "- $1.5K monthly meal stipend",
        "- Housing subsidy of $2,500 per month",
    ],
)
def test_money_that_is_not_pay(words: str) -> None:
    assert pay_in(words) is None


@pytest.mark.parametrize(
    ("words", "years"),
    [
        ("5+ years of experience", 5),
        ("BS with 8 years of experience, MS with 5, or PhD and 2 years of experience", 2),
        ("minimum of five (5) years’ experience in software", 5),
        ("0-2 years of professional experience", 0),
        ("We have 25 years of history", None),
        ("must be 18 years of age", None),
    ],
)
def test_the_fewest_years_asked_for(words: str, years: int | None) -> None:
    asked = years_asked(words)
    assert (asked and asked[0]) == years


@pytest.mark.parametrize(
    ("title", "kind", "level"),
    [
        ("Software Engineer I", "FT", "entry"),
        ("Software Engineer, New Grad 2027", "FT", "new_grad"),
        ("Core Infrastructure Engineer 2", "FT", "mid"),
        ("Sr. Backend Engineer", "FT", "senior"),
        ("Senior/Staff Software Engineer", "FT", "senior"),
        ("Senior Staff Engineer", "FT", "staff"),
        ("Tech Lead Manager", "FT", "staff"),
        ("Member of Technical Staff", "FT", None),
        ("Software Engineer, Package Manager", "FT", None),
        ("Software Engineer - Lead Gen", "FT", None),
        ("International Tools Engineer", "FT", None),
        ("Early Stage Startup Engineer", "FT", None),
        ("Software Engineering Co-op", "Intern", "intern"),
    ],
)
def test_type_and_level_from_the_title(title: str, kind: str, level: str | None) -> None:
    job = Job("x", "y", "1", "Acme", title, "")
    job.type = type_of(job)
    assert (job.type, level_of(job)) == (kind, level)


def test_terms() -> None:
    assert terms_in("Software Intern (Summer 2027) or Fall Co-op 2027") == [
        "fall_2027",
        "summer_2027",
    ]


def test_the_kind_of_job_can_give_its_level() -> None:
    job = Job("greenhouse", "acme", "1", "Acme", "Software Engineer", "https://acme.example/1")
    job.kind_hint = "Full-Time: New Grad"
    assert (type_of(job), level_of(job)) == ("FT", "new_grad")
