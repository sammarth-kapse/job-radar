from __future__ import annotations

import pytest

from job_radar.places import place_in_title, regions_of, with_country


@pytest.mark.parametrize(
    ("regions", "places"),
    [
        (
            {"US"},
            [
                "San Francisco, CA", "Remote - US", "Remote (USA)", "US, CA, Santa Clara", "NYC",
                "USA-Wilmington--MA---HQ", "US - CO - Westminster", "OFallon, Missouri",
                "Burlington, MA 01803", "California-Remote", "Georgia", "Washington DC",
                "New Mexico",
            ],
        ),
        ({"US"}, ["Dublin, CA", "Paris, TX", "Vancouver, WA", "Athens, GA", "Rome, NY"]),
        ({"US"}, ["Lebanon, NJ", "Peru, IL", "Mexico, MO", "Wilmington, DE", "Cambridge, MA"]),
        (
            {"Europe"},
            [
                "Dublin", "Berlin, DE", "Germany, Munich", "Cambridge, UK", "Barcelona, CT, Spain",
                "NLD - North Brabant - Eindhoven", "Remote - EMEA", "England, United Kingdom",
            ],
        ),
        (
            {"elsewhere"},
            [
                "Toronto, ON, CA", "Bangalore, IN", "IN - Bengaluru", "London, ON", "Mexico City",
                "Tel Aviv, IL", "Latin America", "Vancouver, BC",
            ],
        ),
        ({"Europe", "US"}, ["London, New York", "New York, NY, London, United Kingdom"]),
        ({"Europe", "elsewhere"}, ["London, Warsaw, Singapore, Bangalore"]),
        ({"elsewhere"}, ["London, ON, Canada", "Singapore", "Remote - Worldwide"]),
        (set(), ["Remote", "Hybrid", "", "Home Office", "Join us", "Ontario, CA", "New England"]),
    ],
)  # fmt: skip
def test_regions(regions: set[str], places: list[str]) -> None:
    assert {place: set(regions_of(place)) for place in places} == dict.fromkeys(places, regions)


@pytest.mark.parametrize(
    ("place", "country", "full"),
    [
        ("Cambridge", "GB", "Cambridge, United Kingdom"),
        ("London", "United Kingdom", "London"),
        ("Armenia, Yerevan", "Armenia", "Armenia, Yerevan"),
        ("Hub", "US", "Hub, United States"),
        ("", "Germany", "Germany"),
    ],
)
def test_a_separate_country_is_added_when_the_place_does_not_tell(
    place: str, country: str, full: str
) -> None:
    assert with_country(place, country) == full


@pytest.mark.parametrize(
    ("title", "place"),
    [
        ("Software Engineer, AI Data - Fresno, CA, USA", "Fresno, CA, USA"),
        ("Software Intern (London)", "London"),
        ("Software Engineer - Payments", ""),
        ("Software Engineer", ""),
    ],
)
def test_a_place_at_the_end_of_a_title(title: str, place: str) -> None:
    assert place_in_title(title) == place
