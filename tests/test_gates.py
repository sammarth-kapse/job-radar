"""The gates on wording taken from live postings, mostly in pairs that share their keywords."""

from __future__ import annotations

from dataclasses import replace

import pytest

from job_radar.gates import graduation_months, judge
from job_radar.models import Gate, Job
from job_radar.pipeline import complete_facts
from job_radar.profile import Profile, ProfileError, parse_profile

# Every gate switched on, with made-up values: this is a test bench and not anybody's profile.
PROFILE = parse_profile("""
degree = "phd"
[titles]
want = ['software (engineer|intern)', 'back[- ]?end']
never = ['\\bfirmware\\b']
maybe = ['\\bdata engineer', '\\bjava\\b.*engineer', '\\bsre\\b']
[levels]
skip = ["staff"]
max_years = 9
[types.FT]
regions = ["US", "Europe"]
graduation = ["2031-02"]
[types.Intern]
regions = ["US", "Europe"]
graduation = ["2031-10"]
[gates]
title_family = "skip"
location = "skip"
level = "skip"
citizenship_required = "skip"
no_sponsorship = "skip"
right_to_work_required = "skip"
degree = "skip"
graduation_window = "skip"
program_type = "skip"
[search]
terms = ["software engineer"]
""")


def judged(
    text: str | None = "Build services.",
    title: str = "Software Engineer",
    place: str = "Austin, TX",
    profile: Profile = PROFILE,
    system: str = "greenhouse",
) -> tuple[Gate, Job]:
    job = Job(system, "acme", "1", "Acme", title, "", locations=[place] if place else [], text=text)
    complete_facts(job)
    return judge(job, profile), job


def result(text: str | None = "Build services.", **about: str) -> tuple[str, str]:
    gate, _ = judged(text, **about)  # type: ignore[arg-type]
    return gate.result, gate.name


INTERN = {"title": "Software Intern"}
LONDON = {"title": "Software Intern", "place": "London, UK"}


@pytest.mark.parametrize(
    "words",
    [
        "- Must be a U.S. Person due to required access to U.S. export-controlled information",
        "- U.S. citizenship is required.",
        "- Visa sponsorship is not available; candidates must be US citizens or green card holders",
        "- U.S. citizen able to pass a background investigation and to work now and then at "
        "government or customer sites",
        "U.S. Citizenship, Lawful Permanent Residency, or Refugee/Asylee Status Required",
        "US Citizenship Required:\nYes",
        "- Eligible to obtain and maintain an active U.S. Secret security clearance",
        "- You must be eligible for a security clearance",
        "- Currently possesses and is able to maintain an active U.S. Top Secret SCI clearance",
        "Clearance Level: Top Secret",
        "Preferred Qualifications\n- U.S. Person status is required as this position needs to "
        "access export controlled data.",
    ],
)
def test_citizenship_or_clearance_required(words: str) -> None:
    assert result(words) == ("skip", "citizenship_required")


@pytest.mark.parametrize(
    "words",
    [
        "US Citizenship Required:\nNo",
        "Clearance Level Must Currently Possess:\nNone",
        "Does this position require a security clearance? No",
        "No security clearance is required for this role.",
        "All applicants are considered regardless of citizenship status or national origin.",
        "- Analyses on problems of importance to the US national security community",
        "- Contributions in accordance with the CPF Act (for Singapore Citizens and Permanent "
        "Residents)",
        "Nice to have\n- Active Secret security clearance",
        "- An active security clearance is a plus",
        "- H-1B and Green Card sponsorship available for exceptional talent.",
        "- Visa sponsorship and green card support for qualified candidates.",
        "Security Clearance Requirements:\nWe will talk about this in the first call.",
    ],
)
def test_words_that_only_look_like_a_citizenship_demand(words: str) -> None:
    assert result(words) == ("pass", "all")


@pytest.mark.parametrize(
    "words",
    [
        "Except for U.S. citizens and lawful permanent residents, all applicants may be subject "
        "to an export license review process prior to employment.",
        "Applicant must be a U.S. citizen, lawful permanent resident, or eligible to obtain the "
        "required authorizations from the U.S. Department of State.",
        "To follow export regulations, applicant must either be (A) a U.S. person,\n(B) eligible "
        "to access the information without an authorization, or (C) likely to obtain one.",
        "- Some projects may require a security clearance.",
        "Employment may be contingent on verification of US citizenship or lawful permanent "
        "resident status, or confirmation that a license, exemption, or exception applies.",
        "- Must meet contract eligibility requirements, including any citizenship or security "
        "clearance requirements associated with assigned work.",
    ],
)
def test_an_export_notice_or_another_way_in_is_unclear(words: str) -> None:
    assert result(words) == ("unclear", "citizenship_required")


@pytest.mark.parametrize(
    "words",
    [
        "Applicants must be authorized to work in the United States without the need for current "
        "or future company sponsorship.",
        "We cannot provide employment visa sponsorship for this position now or in the future.",
        "Applicants must have work authorization that does not now or in the future require "
        "sponsorship of a visa.",
        "The employer also does not provide documentation required for STEM OPT extensions.",
    ],
)
def test_a_refusal_for_good(words: str) -> None:
    assert result(words) == ("skip", "no_sponsorship")
    assert result(words, **INTERN)[0] != "skip"  # Internships are not ruled out by this.


def test_extra_pay_for_a_clearance_is_not_a_demand() -> None:
    words = "Those with an active clearance will receive a 10% differential."
    gate, job = judged(words)
    assert (gate.result, job.flags) == ("pass", ["clearance_preferred"])
    title = "Software Engineer, Special Programs - Top Secret Clearance"
    assert result(words, title=title) == ("skip", "citizenship_required")


@pytest.mark.parametrize(
    "words",
    [
        "At this time, Acme will not sponsor a new applicant for this position.",
        "We are unable to sponsor or take over sponsorship of an employment visa at this time.",
        "No visa sponsorship.",
    ],
)
def test_a_refusal_for_one_role_is_flagged_and_passes(words: str) -> None:
    gate, job = judged(words)
    assert (gate.result, gate.name) == ("unclear", "no_sponsorship")
    assert "no_sponsorship_this_role" in job.flags


@pytest.mark.parametrize(
    "words",
    [
        "Will you now or in the future require sponsorship for employment visa status?",
        "Company-sponsored benefits such as health insurance do not apply.",
        "You can opt out at any time, not only in the future.",
        "Offers may be conditioned on your authorization to receive controlled software without "
        "sponsorship for an export license.",
    ],
)
def test_words_that_only_look_like_a_refusal(words: str) -> None:
    gate, job = judged(words)
    assert (gate.result, job.flags) == ("pass", [])
    assert result(words, **LONDON)[0] == "pass"


def test_a_refusal_for_a_few_nationalities_says_nothing_about_the_others() -> None:
    words = (
        "We are unable to obtain immigration sponsorship for candidates who currently have "
        "citizenship from Russia, Belarus or Iran."
    )
    assert result(words)[0] == "pass"
    assert result(words, **LONDON)[0] == "pass"


def test_sponsorship_on_offer_is_flagged() -> None:
    words = "We sponsor visas! However, we cannot sponsor every role."
    gate, job = judged(words)
    assert (gate.result, job.flags) == ("pass", ["sponsorship_offered"])


def test_in_europe_the_question_is_the_right_to_work() -> None:
    demand = "Applicants must have, and maintain, the right to work in the United Kingdom."
    assert result(demand, **LONDON) == ("skip", "right_to_work_required")
    assert result("We cannot offer visa sponsorship.", **LONDON) == (
        "skip",
        "right_to_work_required",
    )
    assert result(f"We provide visa sponsorship. {demand}", **LONDON)[0] == "unclear"
    maybe = "Company sponsorship may be available for eligible candidates applying for some roles."
    assert result(f"Must be authorized to work in Ireland. {maybe}", **LONDON)[0] == "unclear"
    if_asked = "If required, please submit your residence permit and your work permit."
    assert result(if_asked, **LONDON)[0] == "pass"
    assert result("Must be able to work in a fast team.", **LONDON)[0] == "pass"
    assert result("Do you currently have the right to work in the UK?", **LONDON)[0] == "pass"


@pytest.mark.parametrize(
    ("words", "bachelors", "phd"),
    [
        ("- Rising junior or senior pursuing a bachelor's degree", "pass", "skip"),
        ("- Currently enrolled in an undergraduate program", "pass", "skip"),
        ("- Currently pursuing a PhD in Computer Science", "skip", "pass"),
        ("- Rising senior or graduate student in Computer Science", "pass", "pass"),
        ("- Pursuing a Bachelor's or Master's degree", "pass", "pass"),
        ("- Rising senior or recent graduate in Computer Science", "pass", "unclear"),
        ("- Recent college graduate or rising senior, with a degree in Math", "pass", "unclear"),
        ("- Enrolled in an undergraduate, graduate, or PhD program in Physics", "pass", "pass"),
        ("We prefer sophomores and juniors but are open to others.", "pass", "unclear"),
        ("- Currently enrolled in a bachelor's degree program", "pass", "unclear"),
    ],
)
def test_who_a_program_is_for(words: str, bachelors: str, phd: str) -> None:
    for degree, expected in {"bachelors": bachelors, "phd": phd}.items():
        gate, _ = judged(words, title="Software Intern", profile=replace(PROFILE, degree=degree))
        assert (degree, gate.result) == (degree, expected)


@pytest.mark.parametrize(
    ("words", "expected"),
    [
        ("Expected graduation between September 2031 and June 2032", "pass"),
        ("Graduating in October 2031 or later", "pass"),
        ("Expected graduation date of May 2032 or June 2032", "skip"),
        ("Must graduate by May 2031", "skip"),
        ("Must be returning to school after the Summer 2031 internship and graduate later", "pass"),
        ("We welcome rising seniors who graduate in Spring 2032 to apply.", "unclear"),
        ("A junior in the graduating class of 2032 is preferred; others can apply", "unclear"),
    ],
)
def test_graduation_window(words: str, expected: str) -> None:
    assert result(f"Graduate students welcome.\n{words}", **INTERN)[0] == expected


def test_a_senior_level_job_is_not_a_program_for_seniors() -> None:
    assert result("We seek a Junior/Senior level engineer.", title="Jr./Sr. Software Engineer")[
        1
    ] in (
        "all",
        "level",
    )


def test_new_graduates_of_earlier_years_only() -> None:
    new_grad = {"title": "Software Engineer, New Grad"}
    assert result("Open to December 2030 graduates.", **new_grad)[0] == "skip"
    assert result("Winter 2030 or Spring 2031 graduates.", **new_grad)[0] == "pass"


def test_months_of_a_window() -> None:
    december = 2031 * 12 + 11
    assert graduation_months("between December 2031 and June 2032") == (december, december + 6)
    assert graduation_months("May - August 2032") == (2032 * 12 + 4, 2032 * 12 + 7)
    assert graduation_months("a graduate program") is None


@pytest.mark.parametrize(
    ("title", "place", "expected"),
    [
        ("Software Engineer", "Toronto, Canada", ("skip", "location")),
        ("Software Engineer", "Toronto, Canada / Austin, TX", ("pass", "all")),
        ("Software Engineer", "Remote", ("unclear", "location")),
        ("Software Engineer", "Remote - Worldwide", ("unclear", "location")),
        ("Software Engineer_HC", "Austin, TX", ("pass", "all")),
        ("Software Engineer", "Anywhere in India", ("skip", "location")),
        ("Software Engineer", "Global Office, Singapore", ("skip", "location")),
        ("Software Engineer", "", ("unclear", "location")),
        ("Staff Software Engineer", "Austin, TX", ("skip", "level")),
        ("Senior Software Engineer", "Austin, TX", ("unclear", "level")),
        ("Software Engineer, Firmware", "Austin, TX", ("skip", "title_family")),
        ("Account Executive", "Austin, TX", ("skip", "title_family")),
        ("Apprentice Software Intern", "London, UK", ("skip", "program_type")),
        ("Working Student - Software Intern", "Amsterdam", ("unclear", "program_type")),
        ("Software Engineer - Mumbai, India", "Remote", ("skip", "location")),
        ("Software Engineer - Fresno, CA, USA", "Remote", ("pass", "all")),
        ("Senior Software  Engineer", "Austin, TX", ("unclear", "level")),
    ],
)
def test_what_the_listing_tells(title: str, place: str, expected: tuple[str, str]) -> None:
    assert result(title=title, place=place) == expected


def test_years_asked_for() -> None:
    assert result("10+ years of software engineering experience") == ("skip", "level")
    assert result("4+ years of software engineering experience") == ("pass", "all")


CODING = "Python, Java, SQL, Kubernetes, distributed systems, AWS, Docker and APIs. " * 15


@pytest.mark.parametrize(
    ("title", "text", "expected"),
    [
        ("Java Engineer", CODING, "unclear"),
        ("Data Engineer", "Excel and SQL. " * 100, "skip"),
        ("Mission Systems Engineer", CODING, "unclear"),  # No pattern matches, but the text does.
        ("Mission Systems Engineer", None, "skip"),
        ("Technical Intern (Seasonal)", CODING, "unclear"),
        ("Technical Intern (Seasonal)", None, "unclear"),
        ("Retail Intern", CODING, "skip"),
    ],
)
def test_vague_titles_are_decided_by_the_text(title: str, text: str | None, expected: str) -> None:
    assert result(text, title=title)[0] == expected


def test_an_ad_with_several_roles_needs_one_that_fits() -> None:
    title = "Technical Support, Staff Software Engineer, Firmware"
    assert result(title=title, system="hn")[0] == "pass"
    assert result(title=title)[0] == "skip"


def test_a_job_whose_text_was_not_read_is_unclear() -> None:
    gate, job = judged(None)
    assert (gate.result, job.flags) == ("unclear", ["text_missing"])


def test_a_broken_profile_is_reported_without_quoting_it() -> None:
    with pytest.raises(ProfileError) as caught:
        parse_profile('degree = "secret plans')
    assert "secret" not in str(caught.value)
