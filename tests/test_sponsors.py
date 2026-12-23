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
