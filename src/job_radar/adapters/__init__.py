"""One module per job-board system. Adding a system means adding one class to this list."""

from job_radar.adapters.ashby import Ashby
from job_radar.adapters.base import Adapter, Ask, BoardRef, Listing
from job_radar.adapters.greenhouse import Greenhouse
from job_radar.adapters.lever import Lever
from job_radar.adapters.smartrecruiters import SmartRecruiters
from job_radar.adapters.workable import Workable
from job_radar.adapters.workday import Workday

ADAPTERS: dict[str, Adapter] = {
    adapter.system: adapter
    for adapter in (Greenhouse(), Lever(), Ashby(), SmartRecruiters(), Workable(), Workday())
}

__all__ = ["ADAPTERS", "Adapter", "Ask", "BoardRef", "Listing"]
