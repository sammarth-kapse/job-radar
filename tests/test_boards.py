from __future__ import annotations

import pytest

from job_radar.boards import Link, locate
from job_radar.sources.lists import boards_in, parse_simplify

UUID = "79fdda46-4ff5-42c7-b208-55f2084cdb8c"


@pytest.mark.parametrize(
    ("url", "link"),
    [
        (
            "https://job-boards.eu.greenhouse.io/acme/jobs/5027626101?utm=x",
            Link("greenhouse", "acme", "5027626101"),
        ),
        (
            "https://boards.greenhouse.io/embed/job_app?for=acme&token=812",
            Link("greenhouse", "acme", "812"),
        ),
        ("https://acme.com/careers/job.8187?gh_jid=8187", Link("greenhouse", "", "8187")),
        (f"https://jobs.eu.lever.co/acme/{UUID}/apply", Link("lever", "acme", UUID)),
        (f"https://jobs.ashbyhq.com/Acme%20Inc/{UUID}", Link("ashby", "Acme Inc", UUID)),
        (
            "https://jobs.smartrecruiters.com/AcmeGroup/744000168532854-software-intern",
            Link("smartrecruiters", "AcmeGroup", "744000168532854"),
        ),
        ("https://apply.workable.com/acme/j/427D8B6A74/", Link("workable", "acme", "427D8B6A74")),
        ("https://apply.workable.com/j/427D8B6A74", Link("workable", "", "427D8B6A74")),
        (
            "https://acme.wd5.myworkdayjobs.com/en-US/Careers/job/Austin-TX/Engineer_JR-104-2/apply",
            Link("workday", "acme.wd5/Careers", "JR-104-2"),
        ),
        (
            "https://acme.wd1.myworkdayjobs.com/lc/job/Detroit-MI/Engineer-I_R9639",
            Link("workday", "acme.wd1/lc", "R9639"),
        ),
        (
            "https://wd3.myworkdaysite.com/en-US/recruiting/acme/Jobs/job/London/Engineer_R1",
            Link("workday", "acme.wd3/Jobs", "R1"),
        ),
        ("https://www.linkedin.com/jobs/view/123", None),
    ],
)
def test_a_job_link_names_its_board(url: str, link: Link | None) -> None:
    assert locate(url) == link


def test_boards_that_differ_only_in_case_are_one_board() -> None:
    def row(board: str, active: bool) -> dict[str, object]:
        return {
            "id": board,
            "company_name": "Acme",
            "title": "Engineer",
            "url": f"https://acme.wd5.myworkdayjobs.com/{board}/job/X/Y_R1",
            "active": active,
        }

    rows = parse_simplify(
        "newgrad", [row("Careers", True), row("careers", False), row("Careers", True)]
    )
    [board] = boards_in(rows)
    assert (board.board, board.active, board.seen) == ("acme.wd5/Careers", 2, 3)


def test_a_link_with_only_a_number_leads_to_a_guess() -> None:
    rows = parse_simplify(
        "intern",
        [
            {
                "id": "1",
                "company_name": "SambaNova Systems",
                "title": "Engineer",
                "url": "https://sambanova.ai/jobs?gh_jid=812",
                "active": True,
            }
        ],
    )
    [board] = boards_in(rows)
    assert (board.system, board.board, board.guessed) == ("greenhouse", "sambanovasystems", True)
