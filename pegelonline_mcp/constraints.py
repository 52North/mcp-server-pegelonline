"""Declarative argument constraints shared by the tool modules.

FastMCP validates them before the tool runs and publishes them in the tool
input schema.
"""

from typing import Annotated, Literal

from pydantic import Field

from pegelonline_mcp.client import HISTORY_MINUTES

# Station limits: more than the ~790 stations
Count = Annotated[int, Field(ge=1, le=1000)]
# One station per item: the API splits ids at commas and returns every
# station for an empty filter
StationId = Annotated[str, Field(pattern=r"^[^,]*[^\s,][^,]*$")]
# Stations compared at once; the official API takes at most 30 ids per request
StationIds = Annotated[list[StationId], Field(min_length=1, max_length=30)]
# "The last N values" of a timeseries; time spans go to get_measurement_history
RecentCount = Annotated[int, Field(ge=1, le=100)]
# 1000 km around any point in Germany covers the whole country
RadiusKm = Annotated[float, Field(gt=0, le=1000)]
Latitude = Annotated[float, Field(ge=-90, le=90)]
Longitude = Annotated[float, Field(ge=-180, le=180)]
# A time span reaching back further than the kept history adds nothing
Hours = Annotated[float, Field(gt=0, le=HISTORY_MINUTES // 60)]
# The states of a water level relative to MNW and MHW (stateMnwMhw)
WaterLevelState = Literal["low", "normal", "high", "unknown", "commented", "out-dated"]
# Rows of a measurement history: raw values, or min/mean/max/n per hour or
# day; auto takes raw values while they fit
Resolution = Literal["auto", "raw", "hour", "day"]
# How the text filters of search_stations compare: parts or whole names
Match = Literal["contains", "exact"]
# The search_stations filters whose values list_search_values lists
SearchField = Literal[
    "land", "agency", "einzugsgebiet", "kreis", "country", "gewaesser", "parameter"
]
