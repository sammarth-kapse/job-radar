"""One module per job-board system. Adding a system means adding one class to this list."""

from job_radar.adapters.base import Adapter, Ask, BoardRef, Listing
from job_radar.adapters.greenhouse import Greenhouse

ADAPTERS: dict[str, Adapter] = {adapter.system: adapter for adapter in (Greenhouse(),)}

__all__ = ["ADAPTERS", "Adapter", "Ask", "BoardRef", "Listing"]
