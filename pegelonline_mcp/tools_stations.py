"""Tools that locate stations and describe them."""

import asyncio
import logging
from collections import Counter, defaultdict

from fastmcp import FastMCP
from fastmcp.apps import AppConfig
from fastmcp.exceptions import ToolError

from pegelonline_mcp import client
from pegelonline_mcp.annotations import READ_ONLY
from pegelonline_mcp.constraints import (
    Count,
    Latitude,
    Longitude,
    Match,
    RadiusKm,
    SearchField,
)
from pegelonline_mcp.geo import bbox_around, haversine_km
from pegelonline_mcp.mapping import (
    normalize_timeseries,
    parameter_info,
    search_values,
    station_summary,
    timeseries_comment,
    water_name,
)
from pegelonline_mcp.models import (
    MapStation,
    MapWaterLevel,
    NearbyStation,
    NearbyStations,
    SearchResult,
    SearchValue,
    SearchValues,
    StationInfo,
    StationParameter,
    StationsMap,
)
from pegelonline_mcp.tools_overview import overview_station, water_level_of
from pegelonline_mcp.ui import MAP_UI_URI

logger = logging.getLogger(__name__)


async def search_stations(
    station: str | None = None,
    gewaesser: str | None = None,
    agency: str | None = None,
    land: str | None = None,
    country: str | None = None,
    einzugsgebiet: str | None = None,
    kreis: str | None = None,
    ort: str | None = None,
    parameter: str | None = None,
    bbox: str | None = None,
    q: str | None = None,
    match: Match | None = None,
    limit: Count = 50
) -> SearchResult:
    """
    Search for Pegelonline stations using various optional parameters.
    Multiple parameters, q included, are combined with AND. Text filters match
    case-insensitive substrings, also of alternative (e.g., English) names:
    land='Sachsen' also returns stations in Niedersachsen and Sachsen-Anhalt.
    With match='exact' they take only whole names or alternative names, so
    land='Sachsen' finds only Sachsen. parameter takes only a whole short or
    long name, gewaesser a long name only as a whole. list_search_values
    lists the values of each filter.

    Each station comes in compact form: uuid, names, agency, water body,
    coordinates, MQTT topic, observation parameters and the country, land,
    kreis, city (the place ort matches) and einzugsgebiet it lies in. Use
    get_station_info for details.

    Args:
        station: Search by station name (e.g., 'Köln').
        gewaesser: Search by water body, by short name or whole long name
            (e.g., 'Rhein', 'NOK' or 'Nord-Ostsee-Kanal').
        agency: Search by agency (e.g., 'Dresden').
        land: Search by state/land (e.g., 'Hamburg').
        country: Search by country (e.g., 'Deutschland').
        einzugsgebiet: Search by catchment area (e.g., 'Ems').
        kreis: Search by district/county (e.g., 'Emsland').
        ort: Search by place, the city, town, village or municipality from
            OpenStreetMap (e.g., 'Köln').
        parameter: Search by observation parameter, its whole short or long
            name (e.g., 'WT' for water temperature).
        bbox: Search by bounding box (minLon, minLat, maxLon, maxLat, e.g., '7,52,8,53').
        q: General search across all fields, also alternative names (e.g.,
            'Havel'). The best matches come first: whole names, then water
            bodies, places and districts, then parts of names.
        match: How station, gewaesser, agency, land, country, einzugsgebiet,
            kreis and ort compare: 'contains' (default) also finds parts of a name,
            'exact' only whole names. q, parameter and bbox stay as they are.
        limit: Maximum number of stations to return (default: 50). The response
            reports the total number of matches, so a truncated result is visible.
    """
    params = {
        "station": station,
        "gewaesser": gewaesser,
        "agency": agency,
        "land": land,
        "country": country,
        "einzugsgebiet": einzugsgebiet,
        "kreis": kreis,
        "ort": ort,
        "parameter": parameter,
        "bbox": bbox,
        "q": q,
        "match": match,
    }
    # Remove None values
    params = {k: v for k, v in params.items() if v is not None}
    if q:
        # The best matches of q first, so that the limit keeps them
        params["sort"] = "relevance"
    logger.info("search_stations: filters=%s limit=%d", params, limit)

    stations = await client.search(params)
    total = len(stations)
    truncated = total > limit
    if truncated:
        stations = stations[:limit]
    logger.info(
        "search_stations: %d matches, returning %d (truncated=%s)",
        total, len(stations), truncated,
    )

    return {
        "total_matches": total,
        "returned": len(stations),
        "truncated": truncated,
        "stations": [
            {
                **station_summary(s),
                "country": s.get("country"),
                "land": s.get("land"),
                "kreis": s.get("kreis"),
                "city": s.get("city"),
                "einzugsgebiet": s.get("einzugsgebiet"),
            }
            for s in stations
        ],
    }


async def list_search_values(field: SearchField) -> SearchValues:
    """
    List the values of a search_stations filter with the number of stations
    per value. Use it when a search finds nothing or too much, to see which
    values exist: the text filters match case-insensitive substrings, also of
    alternative names, while parameter matches a whole short or long name and
    gewaesser a long name only as a whole.

    Pass value to the filter. For gewaesser and parameter, value is the short
    name (e.g., 'NOK', 'WT') and longnames gives the names behind it, which
    the filter takes as well.

    Args:
        field: The search_stations filter whose values to list.
    """
    logger.info("list_search_values: field=%s", field)
    stations: Counter[str] = Counter()
    longnames: defaultdict[str, set[str]] = defaultdict(set)
    for s in await client.all_stations():
        pairs = search_values(s, field)
        # A station with two timeseries of one parameter counts once
        stations.update({value for value, _ in pairs})
        for value, longname in pairs:
            if longname:
                longnames[value].add(longname)

    values: list[SearchValue] = []
    for value, count in sorted(stations.items()):
        entry: SearchValue = {"value": value, "stations": count}
        if value in longnames:
            entry["longnames"] = sorted(longnames[value])
        values.append(entry)
    logger.info("list_search_values: field=%s -> %d values", field, len(values))
    return {"field": field, "values": values}


async def get_station_info(uuid: str) -> StationInfo:
    """
    Fetch static metadata for a specific station (name, agency, coordinates,
    water body, gauge zero and available observation parameters with their
    comments, e.g. disturbances) without any measurement values. WV
    (WASSERSTANDVORHERSAGE) is a water level forecast, not a measured
    parameter: get_water_level_forecast returns it.

    Args:
        uuid: The unique identifier (UUID) of the station.
    """
    logger.info("get_station_info: uuid=%s", uuid)
    data = await client.fetch_station(uuid)

    parameters: list[StationParameter] = [
        {
            **parameter_info(ts),
            "equidistance_minutes": ts.get("equidistance"),
            "gaugeZero": ts.get("gaugeZero"),
            "comment": timeseries_comment(ts),
        }
        for ts in normalize_timeseries(data)
    ]
    logger.info(
        "get_station_info: uuid=%s -> %s (%d parameters)",
        uuid, data.get("longname"), len(parameters),
    )

    return {
        "uuid": data.get("uuid"),
        "number": data.get("number"),
        "shortname": data.get("shortname"),
        "longname": data.get("longname"),
        "agency": data.get("agency"),
        "longitude": data.get("longitude"),
        "latitude": data.get("latitude"),
        "km": data.get("km"),
        "water": water_name(data),
        "parameters": parameters,
    }


async def _fetch_nearest_stations(
    latitude: float, longitude: float, radius_km: float, limit: int
) -> NearbyStations:
    """Fetch stations around a coordinate, sorted nearest-first."""
    # The dict API has no radius filter but supports a bounding box and
    # enriches each station with its MQTT topic and timeseries. Query the
    # box enclosing the radius, then filter precisely by distance.
    min_lon, min_lat, max_lon, max_lat = bbox_around(latitude, longitude, radius_km)
    bbox = f"{min_lon},{min_lat},{max_lon},{max_lat}"
    stations: list[NearbyStation] = []
    for s in await client.search({"bbox": bbox}):
        if s.get("latitude") is None or s.get("longitude") is None:
            continue
        distance = haversine_km(latitude, longitude, s["latitude"], s["longitude"])
        if distance > radius_km:
            continue
        stations.append({**station_summary(s), "distance_km": round(distance, 2)})
    stations.sort(key=lambda s: s["distance_km"])

    total = len(stations)
    logger.info(
        "nearest stations: %d within %.1f km of (%.4f, %.4f), returning %d",
        total, radius_km, latitude, longitude, min(total, limit),
    )
    return {
        "total_matches": total,
        "returned": min(total, limit),
        "truncated": total > limit,
        "stations": stations[:limit],
    }


async def find_nearest_stations(
    latitude: Latitude,
    longitude: Longitude,
    radius_km: RadiusKm = 25,
    limit: Count = 10
) -> NearbyStations:
    """
    Find gauge stations near a geographic coordinate, sorted by distance
    (nearest first).

    Args:
        latitude: Latitude of the search center (WGS84, e.g., 50.94).
        longitude: Longitude of the search center (WGS84, e.g., 6.96).
        radius_km: Search radius in kilometers (default: 25).
        limit: Maximum number of stations to return (default: 10).
    """
    logger.info(
        "find_nearest_stations: lat=%s lon=%s radius_km=%s limit=%d",
        latitude, longitude, radius_km, limit,
    )
    return await _fetch_nearest_stations(latitude, longitude, radius_km, limit)


async def _water_levels_by_uuid() -> dict[str, dict]:
    """The stations of the overview by uuid; none if the API fails, so the
    map still shows where the stations are."""
    try:
        stations = await client.all_water_levels()
    except ToolError as exc:
        logger.warning("show_stations_map: map without water levels: %s", exc)
        return {}
    return {s["uuid"]: s for s in stations if isinstance(s.get("uuid"), str)}


def _map_water_level(station: dict | None) -> MapWaterLevel | None:
    """A station's current water level as the overview rates it, or None."""
    overview = overview_station(station) if station is not None else None
    return water_level_of(overview[0]) if overview is not None else None


async def show_stations_map(
    latitude: Latitude,
    longitude: Longitude,
    radius_km: RadiusKm = 25,
    limit: Count = 50
) -> StationsMap:
    """
    Show an interactive map of all gauge stations within a search radius
    around a geographic coordinate. In MCP-Apps-capable clients the map is
    rendered inline (OpenStreetMap with radius circle and station markers
    colored by their current water level); other clients receive the
    station list as structured data.

    water_level holds a station's current water level W as
    get_water_level_overview rates it: value, unit, state_mnw_mhw and notes
    (e.g., "below NNW", "tidal"); it is null for stations without one. The
    values can be up to 5 minutes old.

    Args:
        latitude: Latitude of the search center (WGS84, e.g., 50.94).
        longitude: Longitude of the search center (WGS84, e.g., 6.96).
        radius_km: Search radius in kilometers (default: 25).
        limit: Maximum number of stations to show (default: 50).
    """
    logger.info(
        "show_stations_map: lat=%s lon=%s radius_km=%s limit=%d",
        latitude, longitude, radius_km, limit,
    )
    # Declared, since mypy types the result of gather as Any
    result: NearbyStations
    levels: dict[str, dict]
    result, levels = await asyncio.gather(
        _fetch_nearest_stations(latitude, longitude, radius_km, limit),
        _water_levels_by_uuid(),
    )
    stations: list[MapStation] = [
        {**s, "water_level": _map_water_level(levels.get(s["uuid"] or ""))}
        for s in result["stations"]
    ]
    logger.info(
        "show_stations_map: %d of %d stations with a water level",
        sum(s["water_level"] is not None for s in stations), len(stations),
    )
    return {
        "center": {"latitude": latitude, "longitude": longitude},
        "radius_km": radius_km,
        "total_matches": result["total_matches"],
        "returned": result["returned"],
        "truncated": result["truncated"],
        "stations": stations,
    }


def register(mcp: FastMCP) -> None:
    """Register the station tools on the server."""
    mcp.tool(search_stations, annotations=READ_ONLY)
    mcp.tool(list_search_values, annotations=READ_ONLY)
    mcp.tool(get_station_info, annotations=READ_ONLY)
    mcp.tool(find_nearest_stations, annotations=READ_ONLY)
    mcp.tool(
        show_stations_map,
        app=AppConfig(resource_uri=MAP_UI_URI),
        annotations=READ_ONLY,
    )
