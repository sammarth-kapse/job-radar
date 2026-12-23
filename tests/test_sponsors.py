from __future__ import annotations

from conftest import FIXTURES
from job_radar.sponsors import company_history, read_petitions


def test_rows_of_one_company_are_added_up_and_unknown_companies_left_out() -> None:
    petitions = read_petitions([(FIXTURES / "h1b.csv").read_text()])
    jobs = [
        {"companyKey": "databricks", "company": "Databricks"},
        {"companyKey": "acme", "company": "Acme"},
    ]
    assert company_history(jobs, petitions) == {
        "databricks": {
            "name": "Databricks",
            "matchedName": "DATABRICKS INC",
            "h1bYear": 2023,
            "h1bApprovals": 78,
            "h1bNewHires": 4,
            "h1bDenials": 3,
            "byYear": {"2023": 78},
        }
    }
