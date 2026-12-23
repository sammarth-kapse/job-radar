"""What to keep. The rules live in a TOML file, so the code says how a gate reads a posting and
the profile says what follows from it. The file used for the scheduled run is a repository
secret; `profile.example.toml` shows the format.
"""

from __future__ import annotations

import hashlib
import os
import re
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

Action = Literal["skip", "flag", "off"]
VARIABLE = "JOB_RADAR_PROFILE"
EXAMPLE = Path(__file__).parents[2] / "profile.example.toml"


class ProfileError(ValueError):
    """The profile cannot be used. The message never repeats what the profile says."""


@dataclass(frozen=True, slots=True)
class Titles:
    want: re.Pattern[str]
    never: re.Pattern[str]
    maybe: re.Pattern[str]


@dataclass(frozen=True, slots=True)
class TypeRules:
    """Rules that differ between full-time jobs and internships."""

    regions: frozenset[str]
    gates: Mapping[str, Action]
    graduation: tuple[str, ...] = ()
    """Months, as YYYY-MM, that a posting's graduation window has to include."""


@dataclass(frozen=True, slots=True)
class Profile:
    titles: Titles
    types: Mapping[str, TypeRules]
    skip_levels: frozenset[str]
    max_years: int
    degree: str
    searches: tuple[str, ...]
    always: tuple[str, ...] = ()
    companies: tuple[str, ...] = ()
    fingerprint: str = field(default="", compare=False)
    """Changes when the profile does, so that boards are read again under the new rules."""

    def action(self, job_type: str, gate: str) -> Action:
        return self.types[job_type].gates.get(gate, "flag")


def load_profile(path: Path | None = None) -> Profile:
    """From a file when one is given, else from the environment, else the example."""
    if path is None and os.environ.get(VARIABLE):
        return parse_profile(os.environ[VARIABLE])
    return parse_profile((path or EXAMPLE).read_text())


def parse_profile(text: str) -> Profile:
    try:
        return _build(tomllib.loads(text), hashlib.sha256(text.encode()).hexdigest()[:12])
    except (KeyError, TypeError, re.error, tomllib.TOMLDecodeError) as error:
        # The run's log is public and the profile is not, so say what kind of problem it is only.
        raise ProfileError(f"profile not usable ({type(error).__name__})") from None


def _build(data: dict[str, Any], fingerprint: str) -> Profile:
    titles, boards = data["titles"], data.get("boards", {})
    gates = data.get("gates", {})
    return Profile(
        titles=Titles(*(_any_of(titles[name]) for name in ("want", "never", "maybe"))),
        types={
            name: TypeRules(
                regions=frozenset(rules["regions"]),
                gates={**gates, **rules.get("gates", {})},
                graduation=tuple(rules.get("graduation", ())),
            )
            for name, rules in data["types"].items()
        },
        skip_levels=frozenset(data["levels"]["skip"]),
        max_years=data["levels"]["max_years"],
        degree=data.get("degree", ""),
        searches=tuple(data["search"]["terms"]),
        always=tuple(boards.get("always", ())),
        companies=tuple(boards.get("companies", ())),
        fingerprint=fingerprint,
    )


def _any_of(patterns: list[str]) -> re.Pattern[str]:
    return re.compile("|".join(f"(?:{p})" for p in patterns) or r"(?!)", re.I)
