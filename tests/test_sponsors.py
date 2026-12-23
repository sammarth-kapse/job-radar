from __future__ import annotations

from pathlib import Path

from conftest import FIXTURES
from job_radar.sponsors import (
    add_petitions,
    company_history,
    load_petitions,
    read_petitions,
    save_petitions,
)

JOBS = [
    {"companyKey": "databricks", "company": "Databricks"},
    {"companyKey": "acme", "company": "Acme"},
]


def test_rows_of_one_company_are_added_up_and_unknown_companies_left_out(tmp_path: Path) -> None:
    save_petitions(tmp_path, read_petitions((FIXTURES / "h1b.csv").read_text()))
    assert company_history(JOBS, load_petitions(tmp_path)) == {
        "databricks": {
            "name": "Databricks",
            "matchedName": "DATABRICKS INC",
            "match": "exact",
            "h1bYear": 2023,
            "h1bApprovals": 78,
            "h1bFirstTime": 4,
            "h1bDenials": 3,
            "approvalsByYear": {"2023": 78},
        }
    }


def test_a_year_that_is_read_again_replaces_the_old_numbers() -> None:
    store = {
        "databricks": {"name": "DATABRICKS INC", "years": {"2022": [9, 1, 0], "2023": [5, 0, 0]}}
    }
    add_petitions(store, read_petitions((FIXTURES / "h1b.csv").read_text()))
    assert store["databricks"]["years"] == {"2022": [9, 1, 0], "2023": [78, 4, 3]}


def test_a_legal_name_may_add_general_words_but_not_a_line_of_business() -> None:
    def filed(name: str, approved: int) -> dict[str, object]:
        return {"name": name, "years": {"2022": [approved, 0, 0]}}

    petitions = {
        "acme-services": filed("ACME SERVICES LLC", 3),
        "acme-com-services": filed("ACME.COM SERVICES LLC", 40),
        "acme-therapeutics": filed("ACME THERAPEUTICS INC", 90),
        "orbit-therapeutics": filed("ORBIT THERAPEUTICS INC", 5),
    }
    jobs = [*JOBS, {"companyKey": "orbit", "company": "Orbit"}]
    [(key, found)] = company_history(jobs, petitions).items()
    assert (key, found["matchedName"], found["match"]) == ("acme", "ACME.COM SERVICES LLC", "close")
