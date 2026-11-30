"""Smoke tests for every MCP tool against mocked upstream APIs.

The structured tool results are frozen as JSON snapshots so later refactoring
steps can prove the responses stay identical.
"""

import base64
import json
import logging
import re
from datetime import UTC, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import httpx2
import pytest
from fastmcp import Client
from fastmcp.apps import UI_EXTENSION_ID
from fastmcp.exceptions import ToolError
from mcp.client import advertise
from mcp.types import ImageContent

from conftest import (
    CHART_PNG,
    CHART_URL,
    FORECAST_URL,
    KAUB_URL,
    KAUB_UUID,
    KOELN_UUID,
    MEASUREMENTS_URL,
    SEARCH_URL,
    STATION_URL,
    STATIONS_URL,
    TIMESERIES_URL,
    all_stations,
    fake_measurements_api,
    load_fixture,
)
from pegelonline_mcp import (
    tools_charts,
    tools_forecast,
    tools_measurements,
    tools_overview,
)
from pegelonline_mcp.client import HISTORY_MINUTES
from pegelonline_mcp.config import OFFICIAL_API_URL
from pegelonline_mcp.series import MAX_RAW_SLOTS
from pegelonline_mcp.server import mcp
from pegelonline_mcp.tools_measurements import MAX_RESULT_CHARS
from pegelonline_mcp.ui import CHART_UI_URI, MAP_UI_URI

KOELN_LAT, KOELN_LON = 50.94, 6.96
KOELN = {"latitude": KOELN_LAT, "longitude": KOELN_LON}
KOELN_W = {"uuid": KOELN_UUID, "parameter": "W"}
BONN_UUID = "593647aa-9fea-43ec-a7d6-6476a76ae868"
ALTENGAMME_UUID = "2ee12b9a-f7fd-4856-82b9-6bdd850c2bba"

BERLIN = ZoneInfo("Europe/Berlin")
# A time window may start at most 35 days back, so windows follow the clock
NOW = datetime.now(UTC).replace(microsecond=0)
START = (NOW - timedelta(days=2)).astimezone(BERLIN)
END = START + timedelta(hours=6)

# Tools that take a time window, by hours or by start and end
WINDOW_TOOLS = ["get_measurement_history", "get_measurements_chart", "show_measurements_chart"]
# Window arguments and the query parameters the API receives for them:
# hours counts back from the API's now, a window is sent as given
WINDOW_PARAMS = [
    pytest.param({"hours": 1.5}, {"start": "PT90M"}, id="hours"),
    pytest.param({"start": START.isoformat()}, {"start": START.isoformat()}, id="start"),
    pytest.param(
        {"start": START.isoformat(), "end": END.isoformat()},
        {"start": START.isoformat(), "end": END.isoformat()},
        id="start-end",
    ),
]
CHART_SIZE = {"width": "900", "height": "400"}
# The window the chart UI passes to get_chart_values
CHART_WINDOW = {"start": START.isoformat(), "end": END.isoformat()}


@pytest.fixture
def timeseries_w(respx_mock):
    """Köln W metadata, which get_recent_measurements fetches before the values."""
    return respx_mock.get(TIMESERIES_URL).respond(json=load_fixture("timeseries_koeln_w"))


@pytest.fixture
def three_days_of_minutes(respx_mock):
    """Köln W as a 1-minute series over three days: 433 rows of 10 minutes."""
    respx_mock.get(TIMESERIES_URL).respond(
        json=load_fixture("timeseries_koeln_w") | {"equidistance": 1}
    )
    respx_mock.get(MEASUREMENTS_URL).mock(
        side_effect=fake_measurements_api(days=3, interval_minutes=1)
    )


def series(
    first: datetime, values: list[float | None], interval_minutes: int = 15
) -> list[dict[str, Any]]:
    """Measurements every ``interval_minutes`` from ``first`` on, in German time.

    ``first`` is in UTC, so the steps also cross a change of daylight saving
    time evenly. A None value leaves a gap.
    """
    return [
        {
            "timestamp": (first + timedelta(minutes=i * interval_minutes))
            .astimezone(BERLIN)
            .isoformat(),
            "value": value,
        }
        for i, value in enumerate(values)
        if value is not None
    ]


def mock_history(respx_mock, measurements: list[dict[str, Any]], **timeseries: Any):
    """Mock Köln W with ``measurements``; ``timeseries`` overrides its metadata."""
    respx_mock.get(TIMESERIES_URL).respond(
        json=load_fixture("timeseries_koeln_w") | timeseries
    )
    respx_mock.get(MEASUREMENTS_URL).respond(json=measurements)


def mock_chart(respx_mock, measurements: list[dict[str, Any]]):
    """Mock Köln with its timeseries and W ``measurements``; returns the latter's route."""
    respx_mock.get(STATION_URL).respond(json=load_fixture("station_koeln"))
    return respx_mock.get(MEASUREMENTS_URL).respond(json=measurements)


async def test_search_stations(client, respx_mock, snapshot_json):
    route = respx_mock.get(SEARCH_URL).respond(json=load_fixture("search_rhein"))

    result = await client.call_tool(
        "search_stations", {"gewaesser": "Rhein", "land": "Nordrhein-Westfalen"}
    )

    assert dict(route.calls.last.request.url.params) == {
        "gewaesser": "Rhein",
        "land": "Nordrhein-Westfalen",
    }
    assert result.structured_content == snapshot_json


@pytest.mark.parametrize(
    ("arguments", "sort"),
    [({"q": "Dresden"}, {"sort": "relevance"}), ({"station": "Dresden"}, {})],
)
async def test_search_stations_ranks_the_matches_of_q(client, respx_mock, arguments, sort):
    route = respx_mock.get(SEARCH_URL).respond(json=load_fixture("search_sachsen_exact"))

    await client.call_tool("search_stations", arguments)

    # Only q has a ranking; the limit then keeps its best matches
    assert dict(route.calls.last.request.url.params) == arguments | sort


async def test_search_stations_truncated(client, respx_mock, snapshot_json):
    respx_mock.get(SEARCH_URL).respond(json=load_fixture("search_rhein"))

    result = await client.call_tool("search_stations", {"gewaesser": "Rhein", "limit": 2})

    data = result.structured_content
    assert data["total_matches"] == 3
    assert data["returned"] == 2
    assert data["truncated"] is True
    assert len(data["stations"]) == 2
    assert data == snapshot_json


async def test_search_stations_matches_whole_names(client, respx_mock):
    route = respx_mock.get(SEARCH_URL).respond(json=load_fixture("search_sachsen_exact"))

    result = await client.call_tool("search_stations", {"land": "Sachsen", "match": "exact"})

    assert dict(route.calls.last.request.url.params) == {"land": "Sachsen", "match": "exact"}
    # Recorded land=Sachsen&match=exact response: no Niedersachsen or Sachsen-Anhalt
    assert {s["land"] for s in result.structured_content["stations"]} == {"Sachsen"}


async def test_search_stations_by_place(client, respx_mock):
    data = load_fixture("search_rhein")
    data["stations"] = [s for s in data["stations"] if s["longname"] == "KÖLN"]
    route = respx_mock.get(SEARCH_URL).respond(json=data)

    result = await client.call_tool("search_stations", {"ort": "Köln", "match": "exact"})

    assert dict(route.calls.last.request.url.params) == {"ort": "Köln", "match": "exact"}
    assert [s["longname"] for s in result.structured_content["stations"]] == ["KÖLN"]


async def test_search_stations_is_compact(client, respx_mock):
    # Recorded land=Sachsen response, raw with alternative names and phone
    # numbers; the substring search also matched Niedersachsen and Sachsen-Anhalt.
    respx_mock.get(SEARCH_URL).respond(json=load_fixture("search_sachsen"))

    result = await client.call_tool("search_stations", {"land": "Sachsen"})

    data = result.structured_content
    stations = data["stations"]
    # land stays, so the model can still tell the states apart
    assert [s["land"] for s in stations] == [
        "Niedersachsen", "Sachsen", "Sachsen", "Sachsen-Anhalt"
    ]
    assert not [k for s in stations for k in s if k.endswith("_alternatives")]
    assert not [s for s in stations if "voiceServiceNumber" in s]
    assert "mqtttopics" not in data
    assert "pegelonlinelinks" not in data


async def test_search_stations_tolerates_missing_fields(client, respx_mock):
    # Live, some stations lack a district, catchment area or state. The server
    # validates every response against the output schema, so the schema has to
    # allow that or the whole call fails.
    data = load_fixture("search_rhein")
    for key in ("kreis", "city", "einzugsgebiet", "land", "water", "mqtttopic"):
        del data["stations"][0][key]
    respx_mock.get(SEARCH_URL).respond(json=data)

    result = await client.call_tool("search_stations", {"gewaesser": "Rhein"})

    station = result.structured_content["stations"][0]
    for key in ("kreis", "city", "einzugsgebiet", "land", "water", "mqtttopic"):
        assert station[key] is None, key


async def test_list_search_values(client, respx_mock, snapshot_json):
    route = respx_mock.get(SEARCH_URL).respond(json=all_stations())

    result = await client.call_tool("list_search_values", {"field": "land"})

    assert not route.calls.last.request.url.params
    assert result.structured_content == snapshot_json


@pytest.mark.parametrize(
    ("field", "expected"),
    [
        (
            "agency",
            [
                ("HAMBURG PORT AUTHORITY", 1), ("STANDORT DUISBURG", 1),
                ("STANDORT KÖLN", 2), ("STANDORT LAUENBURG", 2),
            ],
        ),
        ("einzugsgebiet", [("Elbe", 3), ("Rhein", 3)]),
        ("kreis", [("Bonn", 1), ("Düsseldorf", 1), ("Hamburg", 3), ("Köln", 1)]),
        ("country", [("Deutschland", 6)]),
    ],
)
async def test_list_search_values_counts_stations(client, respx_mock, field, expected):
    respx_mock.get(SEARCH_URL).respond(json=all_stations())

    result = await client.call_tool("list_search_values", {"field": field})

    values = result.structured_content["values"]
    assert [(v["value"], v["stations"]) for v in values] == expected
    # The filter takes these values themselves, so there are no long names
    assert not [v for v in values if "longnames" in v]


async def test_list_search_values_of_water_bodies(client, respx_mock):
    data = all_stations()
    data["stations"][0]["water"] = {"shortname": "NOK", "longname": "NORD-OSTSEE-KANAL"}
    respx_mock.get(SEARCH_URL).respond(json=data)

    result = await client.call_tool("list_search_values", {"field": "gewaesser"})

    # gewaesser takes the short name or the whole long name, which tells which
    # water body it is
    assert result.structured_content["values"] == [
        {"value": "ELBE", "longnames": ["ELBE"], "stations": 3},
        {"value": "NOK", "longnames": ["NORD-OSTSEE-KANAL"], "stations": 1},
        {"value": "RHEIN", "longnames": ["RHEIN"], "stations": 2},
    ]


async def test_list_search_values_of_parameters(client, respx_mock):
    data = all_stations()
    # Live, the long names of one parameter come with and without ROHDATEN
    # (ABFLUSS, ABFLUSS_ROHDATEN); as the filter compares them they are one,
    # and a station with two such timeseries counts once
    data["stations"][1]["timeseries"].append({"shortname": "Q", "longname": "ABFLUSS"})
    respx_mock.get(SEARCH_URL).respond(json=data)

    result = await client.call_tool("list_search_values", {"field": "parameter"})

    assert result.structured_content["values"] == [
        {"value": "Q", "longnames": ["ABFLUSS"], "stations": 3},
        {"value": "W", "longnames": ["WASSERSTAND"], "stations": 6},
        {"value": "WV", "longnames": ["WASSERSTANDVORHERSAGE"], "stations": 2},
    ]


@pytest.mark.parametrize(
    ("field", "expected"),
    [
        ("kreis", [("Düsseldorf", 1), ("Hamburg", 3), ("Köln", 1)]),
        ("gewaesser", [("ELBE", 3), ("RHEIN", 2)]),
        ("parameter", [("Q", 2), ("W", 5), ("WV", 2)]),
    ],
)
async def test_list_search_values_skips_missing_values(client, respx_mock, field, expected):
    # Live, some stations lack a district or catchment area
    data = all_stations()
    for key in ("kreis", "water", "timeseries"):
        del data["stations"][0][key]
    respx_mock.get(SEARCH_URL).respond(json=data)

    result = await client.call_tool("list_search_values", {"field": field})

    values = result.structured_content["values"]
    assert [(v["value"], v["stations"]) for v in values] == expected


async def test_list_search_values_shares_the_resources_download(client, respx_mock):
    route = respx_mock.get(SEARCH_URL).respond(json=all_stations())

    await client.call_tool("list_search_values", {"field": "kreis"})
    await client.call_tool("list_search_values", {"field": "parameter"})
    contents = await client.read_resource("states://list")

    assert contents[0].text
    assert route.call_count == 1


async def test_get_station_info(client, respx_mock, snapshot_json):
    route = respx_mock.get(STATION_URL).respond(json=load_fixture("station_koeln"))

    result = await client.call_tool("get_station_info", {"uuid": KOELN_UUID})

    assert route.calls.last.request.url.params["includeTimeseries"] == "true"
    assert result.structured_content == snapshot_json


async def test_get_station_info_tolerates_missing_fields(client, respx_mock):
    # Live, some stations lack coordinates or a river kilometer
    station = load_fixture("station_koeln")
    for key in ("km", "latitude", "longitude", "water"):
        del station[key]
    for ts in station["timeseries"]:
        for key in ("equidistance", "gaugeZero", "comment"):
            ts.pop(key, None)
    respx_mock.get(STATION_URL).respond(json=station)

    result = await client.call_tool("get_station_info", {"uuid": KOELN_UUID})

    data = result.structured_content
    for key in ("km", "latitude", "longitude", "water"):
        assert data[key] is None, key
    for parameter in data["parameters"]:
        for key in ("equidistance_minutes", "gaugeZero", "comment"):
            assert parameter[key] is None, key


async def test_find_nearest_stations(client, respx_mock, snapshot_json):
    # Live, some stations have no coordinates; here Düsseldorf
    data = load_fixture("search_rhein")
    for key in ("latitude", "longitude"):
        del data["stations"][2][key]
    route = respx_mock.get(SEARCH_URL).respond(json=data)

    result = await client.call_tool(
        "find_nearest_stations",
        {"latitude": KOELN_LAT, "longitude": KOELN_LON, "radius_km": 30},
    )

    assert "bbox" in route.calls.last.request.url.params
    data = result.structured_content
    # Köln and Bonn lie within 30 km; Düsseldorf, without coordinates, is skipped
    assert [s["longname"] for s in data["stations"]] == ["KÖLN", "BONN"]
    assert data == snapshot_json


async def test_show_stations_map(client, respx_mock, snapshot_json):
    respx_mock.get(SEARCH_URL).respond(json=load_fixture("search_rhein"))
    respx_mock.get(STATIONS_URL).respond(json=load_fixture("stations_water_levels"))

    result = await client.call_tool(
        "show_stations_map",
        {"latitude": KOELN_LAT, "longitude": KOELN_LON, "radius_km": 50},
    )

    data = result.structured_content
    assert data["center"] == {"latitude": KOELN_LAT, "longitude": KOELN_LON}
    assert data["radius_km"] == 50
    # The markers show the water level as the overview rates it; Köln stands
    # at its record low, not below it
    levels = {s["longname"]: s["water_level"] for s in data["stations"]}
    assert levels["KÖLN"] == {
        "value": 69, "unit": "cm", "state_mnw_mhw": "low", "notes": []
    }
    # Not among the stations of the overview fixture
    assert levels["BONN"] is None
    assert data == snapshot_json


async def test_show_stations_map_without_water_levels(client, respx_mock, caplog):
    respx_mock.get(SEARCH_URL).respond(json=load_fixture("search_rhein"))
    respx_mock.get(STATIONS_URL).respond(503)

    with caplog.at_level(logging.WARNING, logger="pegelonline_mcp.tools_stations"):
        result = await client.call_tool(
            "show_stations_map",
            {"latitude": KOELN_LAT, "longitude": KOELN_LON, "radius_km": 50},
        )

    # The map still shows where the stations are
    stations = result.structured_content["stations"]
    assert [s["longname"] for s in stations] == ["KÖLN", "BONN", "DÜSSELDORF"]
    assert all(s["water_level"] is None for s in stations)
    assert "map without water levels" in caplog.text


async def test_get_latest_measurements(client, respx_mock, snapshot_json):
    route = respx_mock.get(STATION_URL).respond(
        json=load_fixture("station_koeln_current")
    )

    result = await client.call_tool("get_latest_measurements", {"uuid": KOELN_UUID})

    assert route.calls.last.request.url.params["includeCurrentMeasurement"] == "true"
    assert result.structured_content == snapshot_json


async def test_get_latest_measurements_reports_both_states(client, respx_mock):
    # The API sends "unknown" instead of omitting a state, so the known
    # NSW/HSW state must not be hidden behind it.
    data = load_fixture("station_koeln_current")
    w_series = next(ts for ts in data["timeseries"] if ts["shortname"] == "W")
    w_series["currentMeasurement"]["stateMnwMhw"] = "unknown"
    respx_mock.get(STATION_URL).respond(json=data)

    result = await client.call_tool("get_latest_measurements", {"uuid": KOELN_UUID})

    measurements = result.structured_content["measurements"]
    w = next(m for m in measurements if m["shortname"] == "W")
    assert (w["state_mnw_mhw"], w["state_nsw_hsw"]) == ("unknown", "normal")


async def test_get_latest_measurements_skips_malformed_current_measurement(
    client, respx_mock
):
    data = load_fixture("station_koeln_current")
    q_series = next(ts for ts in data["timeseries"] if ts["shortname"] == "Q")
    q_series["currentMeasurement"] = ["unexpected"]
    respx_mock.get(STATION_URL).respond(json=data)

    result = await client.call_tool("get_latest_measurements", {"uuid": KOELN_UUID})

    [w] = result.structured_content["measurements"]
    assert w["shortname"] == "W"
    # The model reads the fields in this order; the snapshots sort them
    assert list(w) == [
        "parameter", "shortname", "value", "unit", "timestamp",
        "state_mnw_mhw", "state_nsw_hsw", "comment",
    ]


async def test_get_characteristic_values(client, respx_mock, snapshot_json):
    route = respx_mock.get(TIMESERIES_URL).respond(
        json=load_fixture("timeseries_koeln_w_characteristic")
    )

    # W by default: only water levels have characteristic values
    result = await client.call_tool("get_characteristic_values", {"uuid": KOELN_UUID})

    # Current value and characteristic values come in a single request
    assert dict(route.calls.last.request.url.params) == {
        "includeCurrentMeasurement": "true",
        "includeCharacteristicValues": "true",
    }
    assert result.structured_content == snapshot_json


async def test_get_characteristic_values_without_values(client, respx_mock):
    # Recorded Köln Q: no characteristic values, here also no current value
    station = f"{OFFICIAL_API_URL}/stations/{KOELN_UUID}"
    respx_mock.get(f"{station}/Q.json").respond(json=load_fixture("timeseries_koeln_q"))

    result = await client.call_tool(
        "get_characteristic_values", {"uuid": KOELN_UUID, "parameter": "Q"}
    )

    data = result.structured_content
    assert data["characteristic_values"] == []
    assert data["current"] is None
    assert data["unit"] == "m³/s"
    assert data["comment"] == "Abflussermittlung unter W = 50cm aktuell nicht möglich"


async def test_get_characteristic_values_tolerates_missing_fields(client, respx_mock):
    timeseries = load_fixture("timeseries_koeln_w_characteristic")
    del timeseries["unit"]
    for key in ("stateMnwMhw", "stateNswHsw"):
        del timeseries["currentMeasurement"][key]
    for cv in timeseries["characteristicValues"]:
        for key in ("longname", "unit", "value"):
            del cv[key]
    respx_mock.get(TIMESERIES_URL).respond(json=timeseries)

    result = await client.call_tool("get_characteristic_values", KOELN_W)

    data = result.structured_content
    assert data["unit"] is None
    assert data["current"]["state_mnw_mhw"] is None
    for cv in data["characteristic_values"]:
        for key in ("longname", "unit", "value"):
            assert cv[key] is None, key


async def test_compare_stations(client, respx_mock, snapshot_json):
    route = respx_mock.get(STATIONS_URL).respond(json=load_fixture("stations_compare_w"))

    result = await client.call_tool(
        "compare_stations", {"uuids": [KOELN_UUID, BONN_UUID, ALTENGAMME_UUID]}
    )

    # One request for all stations, with only the requested timeseries
    assert route.call_count == 1
    assert dict(route.calls.last.request.url.params) == {
        "ids": f"{KOELN_UUID},{BONN_UUID},{ALTENGAMME_UUID}",
        "timeseries": "W",
        "includeTimeseries": "true",
        "includeCurrentMeasurement": "true",
        "includeCharacteristicValues": "true",
    }
    assert result.structured_content == snapshot_json


async def test_compare_stations_keeps_requested_order(client, respx_mock):
    # The API returns the stations in its own order: Altengamme, Bonn, Köln
    route = respx_mock.get(STATIONS_URL).respond(json=load_fixture("stations_compare_w"))

    result = await client.call_tool(
        "compare_stations",
        {"uuids": [BONN_UUID, KOELN_UUID.upper(), f" {ALTENGAMME_UUID}", BONN_UUID]},
    )

    data = result.structured_content
    assert [s["station"] for s in data["stations"]] == ["BONN", "KÖLN", "ALTENGAMME"]
    assert data["not_found"] == []
    # Duplicates are asked for once
    assert route.calls.last.request.url.params["ids"].split(",") == [
        BONN_UUID, KOELN_UUID.upper(), ALTENGAMME_UUID
    ]


async def test_compare_stations_reports_stations_not_returned(client, respx_mock):
    # The API leaves out unknown stations and those without the parameter
    stations = load_fixture("stations_compare_w")
    respx_mock.get(STATIONS_URL).respond(json=[s for s in stations if s["uuid"] == KOELN_UUID])
    unknown = "00000000-0000-0000-0000-000000000000"

    result = await client.call_tool(
        "compare_stations", {"uuids": [unknown, KOELN_UUID, ALTENGAMME_UUID]}
    )

    data = result.structured_content
    assert [s["station"] for s in data["stations"]] == ["KÖLN"]
    assert data["not_found"] == [unknown, ALTENGAMME_UUID]


async def test_compare_stations_none_returned(client, respx_mock):
    respx_mock.get(STATIONS_URL).respond(json=[])

    result = await client.call_tool(
        "compare_stations", {"uuids": [KOELN_UUID], "parameter": "XYZ"}
    )

    assert result.structured_content == {
        "parameter": "XYZ", "stations": [], "not_found": [KOELN_UUID]
    }


async def test_compare_stations_without_characteristic_values(client, respx_mock):
    # Discharge has neither characteristic values nor a gauge zero
    q = load_fixture("timeseries_koeln_q")
    station = load_fixture("station_koeln") | {"timeseries": [q]}
    route = respx_mock.get(STATIONS_URL).respond(json=[station])

    result = await client.call_tool(
        "compare_stations", {"uuids": [KOELN_UUID], "parameter": "Q"}
    )

    assert route.calls.last.request.url.params["timeseries"] == "Q"
    compared = result.structured_content["stations"][0]
    assert compared["unit"] == q["unit"]
    assert compared["gaugeZero"] is None
    assert compared["characteristic_values"] == {}


async def test_compare_stations_tolerates_missing_fields(client, respx_mock):
    stations = load_fixture("stations_compare_w")
    station = next(s for s in stations if s["uuid"] == KOELN_UUID)
    for key in ("km", "water"):
        del station[key]
    for key in ("gaugeZero", "currentMeasurement", "comment"):
        station["timeseries"][0].pop(key, None)
    respx_mock.get(STATIONS_URL).respond(json=stations)

    result = await client.call_tool("compare_stations", {"uuids": [KOELN_UUID]})

    compared = result.structured_content["stations"][0]
    for key in ("km", "water", "gaugeZero", "current", "comment"):
        assert compared[key] is None, key
    assert compared["characteristic_values"]


async def test_get_recent_measurements(client, respx_mock, timeseries_w, snapshot_json):
    route = respx_mock.get(MEASUREMENTS_URL).respond(json=load_fixture("measurements_w"))

    result = await client.call_tool(
        "get_recent_measurements", {"uuid": KOELN_UUID, "parameter": "W", "count": 2}
    )

    # The time window holds enough values, so no full-history request follows
    assert route.call_count == 1
    assert route.calls.last.request.url.params["start"] == "PT60M"
    assert result.structured_content == snapshot_json


async def test_get_recent_measurements_falls_back_to_full_history(
    client, respx_mock, timeseries_w, snapshot_json
):
    measurements = load_fixture("measurements_w")
    route = respx_mock.get(MEASUREMENTS_URL).mock(
        side_effect=[
            httpx2.Response(200, json=measurements[-3:]),
            httpx2.Response(200, json=measurements),
        ]
    )

    result = await client.call_tool(
        "get_recent_measurements", {"uuid": KOELN_UUID, "parameter": "W", "count": 5}
    )

    assert route.call_count == 2
    assert route.calls[0].request.url.params["start"] == "PT150M"
    assert route.calls[1].request.url.params["start"] == f"PT{HISTORY_MINUTES}M"
    assert len(result.structured_content["measurements"]) == 5
    assert result.structured_content == snapshot_json


async def test_get_recent_measurements_window_follows_interval(client, respx_mock):
    # A 1-minute series: the window covers 200 minutes, not 100 × 30
    timeseries = load_fixture("timeseries_koeln_w") | {"equidistance": 1}
    respx_mock.get(TIMESERIES_URL).respond(json=timeseries)
    route = respx_mock.get(MEASUREMENTS_URL).mock(
        side_effect=fake_measurements_api(days=3, interval_minutes=1)
    )

    result = await client.call_tool("get_recent_measurements", {**KOELN_W, "count": 100})

    assert route.call_count == 1
    assert route.calls.last.request.url.params["start"] == "PT200M"
    measurements = result.structured_content["measurements"]
    assert len(measurements) == 100
    assert measurements[0]["timestamp"] > measurements[-1]["timestamp"]


async def test_get_recent_measurements_reports_unit_and_comment(client, respx_mock):
    # Recorded Köln Q: its unit is not cm, and the timeseries carries a comment
    station = f"{OFFICIAL_API_URL}/stations/{KOELN_UUID}"
    respx_mock.get(f"{station}/Q.json").respond(json=load_fixture("timeseries_koeln_q"))
    respx_mock.get(f"{station}/Q/measurements.json").respond(
        json=[{"timestamp": "2026-10-06T09:45:00+02:00", "value": 577.0}]
    )

    result = await client.call_tool(
        "get_recent_measurements", {"uuid": KOELN_UUID, "parameter": "Q", "count": 1}
    )

    data = result.structured_content
    assert data["unit"] == "m³/s"
    assert data["comment"] == "Abflussermittlung unter W = 50cm aktuell nicht möglich"
    assert [m["value"] for m in data["measurements"]] == [577.0]


async def test_get_measurement_history(client, respx_mock, timeseries_w, snapshot_json):
    route = respx_mock.get(MEASUREMENTS_URL).respond(json=load_fixture("measurements_w"))

    result = await client.call_tool("get_measurement_history", KOELN_W)

    # The last 24 hours by default
    assert dict(route.calls.last.request.url.params) == {"start": "PT1440M"}
    assert result.structured_content == snapshot_json


@pytest.mark.parametrize(("window", "params"), WINDOW_PARAMS)
async def test_get_measurement_history_requests_window(
    client, respx_mock, timeseries_w, window, params
):
    route = respx_mock.get(MEASUREMENTS_URL).respond(json=[])

    await client.call_tool("get_measurement_history", {**KOELN_W, **window})

    assert dict(route.calls.last.request.url.params) == params


# Time windows the tools reject, with a part of the message
INVALID_WINDOWS = pytest.mark.parametrize(
    ("window", "message"),
    [
        ({"hours": 24, "start": START.isoformat()}, "either hours or start"),
        ({"end": END.isoformat()}, "end needs start"),
        ({"start": END.isoformat(), "end": START.isoformat()}, "before end"),
        ({"start": (NOW + timedelta(hours=1)).isoformat()}, "before end"),
        ({"start": (NOW - timedelta(days=36)).isoformat()}, "a little over 31 days"),
        (
            {"start": START.isoformat(), "end": (NOW + timedelta(days=34)).isoformat()},
            "at most 840 hours apart",
        ),
    ],
    ids=[
        "hours-and-start", "end-without-start", "end-before-start",
        "start-in-future", "start-too-old", "window-too-long",
    ],
)


@INVALID_WINDOWS
@pytest.mark.parametrize("tool", WINDOW_TOOLS)
async def test_invalid_time_windows_are_rejected(client, respx_mock, tool, window, message):
    # Rejected before any upstream request, which respx would refuse unmocked
    with pytest.raises(ToolError, match=message):
        await client.call_tool(tool, {**KOELN_W, **window})


@INVALID_WINDOWS
async def test_invalid_time_windows_are_logged_as_warnings(respx_mock, window, message):
    # Called directly, since the client does not see the log level. Without
    # the client, nothing parses the timestamps.
    arguments: dict[str, Any] = {
        key: datetime.fromisoformat(value) if isinstance(value, str) else value
        for key, value in window.items()
    }

    with pytest.raises(ToolError, match=message) as exc:
        await tools_measurements.get_measurement_history(KOELN_UUID, "W", **arguments)
    assert exc.value.log_level == logging.WARNING


async def test_get_measurement_history_marks_gaps(client, respx_mock):
    # 12:30 and the whole hour from 13:00 are missing
    mock_history(respx_mock, series(
        datetime(2026, 10, 6, 10, 0, tzinfo=UTC),
        [50.0, 50.5, None, 51.0, None, None, None, None, 52.0, 52.0, 52.0, 52.0],
    ))

    result = await client.call_tool("get_measurement_history", KOELN_W)

    data = result.structured_content
    assert (data["resolution"], data["columns"]) == ("raw", ["+0", "+15", "+30", "+45"])
    assert data["rows"] == {
        "2026-10-06T12:00+02:00": [50, 50.5, None, 51],
        "2026-10-06T14:00+02:00": [52, 52, 52, 52],
    }
    assert (data["summary"]["count"], data["summary"]["missing"]) == (7, 5)


async def test_get_measurement_history_counts_values_per_hour(client, respx_mock):
    # 12:30 and the whole hour from 13:00 are missing
    mock_history(respx_mock, series(
        datetime(2026, 10, 6, 10, 0, tzinfo=UTC),
        [50.0, 50.5, None, 51.0, None, None, None, None, 52.0, 52.0, 52.0, 52.0],
    ))

    result = await client.call_tool(
        "get_measurement_history", {**KOELN_W, "resolution": "hour"}
    )

    # n shows the sparse hour; the empty one is left out
    assert result.structured_content["rows"] == {
        "2026-10-06T12:00+02:00": [50, 50.5, 51, 3],
        "2026-10-06T14:00+02:00": [52, 52, 52, 4],
    }


async def test_get_measurement_history_names_repeated_hour_by_offset(client, respx_mock):
    # On 25 October 2026 the clocks go back from 03:00 CEST to 02:00 CET
    mock_history(respx_mock, series(datetime(2026, 10, 24, 23, 0, tzinfo=UTC), [48.0] * 16))

    result = await client.call_tool("get_measurement_history", KOELN_W)

    data = result.structured_content
    assert list(data["rows"]) == [
        "2026-10-25T01:00+02:00",
        "2026-10-25T02:00+02:00",
        "2026-10-25T02:00+01:00",
        "2026-10-25T03:00+01:00",
    ]
    assert data["summary"]["missing"] == 0


async def test_get_measurement_history_minute_series_in_rows_of_ten(client, respx_mock):
    # 12:03 to 12:27, each value the minute it was measured
    mock_history(
        respx_mock,
        series(
            datetime(2026, 10, 6, 10, 3, tzinfo=UTC),
            [float(minute) for minute in range(3, 28)],
            interval_minutes=1,
        ),
        equidistance=1,
    )

    result = await client.call_tool("get_measurement_history", KOELN_W)

    data = result.structured_content
    assert data["columns"] == [f"+{minute}" for minute in range(10)]
    # The slot is the last digit of the minute
    assert data["rows"] == {
        "2026-10-06T12:00+02:00": [None, None, None, 3, 4, 5, 6, 7, 8, 9],
        "2026-10-06T12:10+02:00": list(range(10, 20)),
        "2026-10-06T12:20+02:00": [20, 21, 22, 23, 24, 25, 26, 27, None, None],
    }


async def test_get_measurement_history_auto_summarizes_per_hour(
    client, three_days_of_minutes
):
    result = await client.call_tool("get_measurement_history", {**KOELN_W, "hours": 72})

    data = result.structured_content
    assert (data["resolution"], data["truncated"]) == ("hour", False)
    assert data["columns"] == ["min", "mean", "max", "n"]
    assert len(data["rows"]) == 73
    assert data["rows"]["2026-10-08T11:00+02:00"] == [48, 48, 48, 60]
    # The window ends at 12:00, so the last hour holds a single value
    assert data["rows"]["2026-10-08T12:00+02:00"] == [48, 48, 48, 1]
    assert data["summary"]["count"] == 3 * 24 * 60


async def test_get_measurement_history_raw_keeps_newest_rows(client, three_days_of_minutes):
    result = await client.call_tool(
        "get_measurement_history", {**KOELN_W, "hours": 72, "resolution": "raw"}
    )

    data = result.structured_content
    assert (data["resolution"], data["truncated"]) == ("raw", True)
    rows = list(data["rows"])
    assert len(rows) == MAX_RAW_SLOTS // 10
    assert (rows[0], rows[-1]) == ("2026-10-06T04:10+02:00", "2026-10-08T12:00+02:00")
    # The summary still covers every value
    assert data["summary"]["count"] == 3 * 24 * 60


async def test_get_measurement_history_by_day(client, respx_mock):
    # Hourly from 22:00 to 02:00 the next day
    mock_history(
        respx_mock,
        series(
            datetime(2026, 10, 6, 20, 0, tzinfo=UTC),
            [1.0, 2.0, 1.0, 1.0, 2.0],
            interval_minutes=60,
        ),
        equidistance=60,
    )

    result = await client.call_tool(
        "get_measurement_history", {**KOELN_W, "resolution": "day"}
    )

    data = result.structured_content
    assert (data["resolution"], data["columns"]) == ("day", ["min", "mean", "max", "n"])
    assert data["rows"] == {"2026-10-06": [1, 1.5, 2, 2], "2026-10-07": [1, 1.33, 2, 3]}


async def test_get_measurement_history_summary(client, respx_mock):
    mock_history(respx_mock, series(
        datetime(2026, 10, 6, 10, 0, tzinfo=UTC), [3.0, 1.0, 5.0, 1.0, 5.0, 2.0]
    ))

    result = await client.call_tool("get_measurement_history", KOELN_W)

    # The earliest of equal extremes counts; mean is rounded to two decimals
    assert result.structured_content["summary"] == {
        "count": 6,
        "missing": 0,
        "first": {"timestamp": "2026-10-06T12:00:00+02:00", "value": 3},
        "last": {"timestamp": "2026-10-06T13:15:00+02:00", "value": 2},
        "min": {"timestamp": "2026-10-06T12:15:00+02:00", "value": 1},
        "max": {"timestamp": "2026-10-06T12:30:00+02:00", "value": 5},
        "mean": 2.83,
    }


async def test_get_measurement_history_without_values(client, respx_mock):
    # E.g. a window before the kept history
    mock_history(respx_mock, [])

    result = await client.call_tool("get_measurement_history", KOELN_W)

    data = result.structured_content
    assert data["summary"] == {
        "count": 0, "missing": None, "first": None, "last": None,
        "min": None, "max": None, "mean": None,
    }
    assert data["rows"] == {}


@pytest.mark.parametrize(
    ("first", "timeseries"),
    [
        (datetime(2026, 10, 6, 10, 0, tzinfo=UTC), {"equidistance": None}),
        (datetime(2026, 10, 6, 10, 7, tzinfo=UTC), {}),
    ],
    ids=["unknown-interval", "off-grid"],
)
async def test_get_measurement_history_without_grid_summarizes_per_hour(
    client, respx_mock, first, timeseries
):
    mock_history(respx_mock, series(first, [48.0] * 3), **timeseries)

    result = await client.call_tool(
        "get_measurement_history", {**KOELN_W, "resolution": "raw"}
    )

    data = result.structured_content
    assert (data["resolution"], data["truncated"]) == ("hour", False)
    assert data["rows"] == {"2026-10-06T12:00+02:00": [48, 48, 48, 3]}
    assert data["summary"]["missing"] is None


async def test_get_measurements_chart(client, respx_mock):
    # Only the chart is mocked, and respx refuses any other request: the tool
    # fetches no timeseries metadata first
    route = respx_mock.get(CHART_URL).respond(content=CHART_PNG, content_type="image/png")

    result = await client.call_tool("get_measurements_chart", KOELN_W)

    # The last 24 hours by default
    assert dict(route.calls.last.request.url.params) == {"start": "PT1440M", **CHART_SIZE}
    assert result.content == [
        ImageContent(
            type="image", data=base64.b64encode(CHART_PNG).decode(), mime_type="image/png"
        )
    ]
    assert result.structured_content is None


@pytest.mark.parametrize(("window", "params"), WINDOW_PARAMS)
async def test_get_measurements_chart_requests_window(client, respx_mock, window, params):
    route = respx_mock.get(CHART_URL).respond(content=CHART_PNG, content_type="image/png")

    await client.call_tool("get_measurements_chart", {**KOELN_W, **window})

    assert dict(route.calls.last.request.url.params) == params | CHART_SIZE


async def test_get_measurements_chart_rejects_other_content(client, respx_mock):
    # E.g. a maintenance page delivered with status 200
    respx_mock.get(CHART_URL).respond(200, html="<html>Wartungsarbeiten</html>")

    with pytest.raises(ToolError, match="no PNG image.*text/html"):
        await client.call_tool("get_measurements_chart", KOELN_W)


async def test_show_measurements_chart(client, respx_mock, snapshot_json):
    route = mock_chart(respx_mock, load_fixture("measurements_w"))

    result = await client.call_tool("show_measurements_chart", KOELN_W)

    data = result.structured_content
    # The last 24 hours by default, requested by both ends, which the chart
    # UI passes on to get_chart_values
    assert dict(route.calls.last.request.url.params) == {
        "start": data["start"], "end": data["end"]
    }
    start, end = datetime.fromisoformat(data["start"]), datetime.fromisoformat(data["end"])
    assert end - start == timedelta(hours=24)
    # The model reads only the text, so it carries the summary as well
    assert json.loads(result.content[0].text) == data
    assert {k: v for k, v in data.items() if k not in ("start", "end")} == snapshot_json


async def test_show_measurements_chart_note_without_apps(client, respx_mock, caplog):
    mock_chart(respx_mock, [])

    with caplog.at_level(logging.INFO, logger="pegelonline_mcp.tools_charts"):
        result = await client.call_tool("show_measurements_chart", KOELN_W)

    assert result.structured_content["note"] == tools_charts.CHART_NOT_SHOWN_NOTE
    assert f"declares {UI_EXTENSION_ID}: False" in caplog.text


async def test_show_measurements_chart_note_with_apps(respx_mock, caplog):
    mock_chart(respx_mock, [])

    async with Client(mcp, extensions=[advertise(UI_EXTENSION_ID)]) as apps_client:
        with caplog.at_level(logging.INFO, logger="pegelonline_mcp.tools_charts"):
            result = await apps_client.call_tool("show_measurements_chart", KOELN_W)

    assert result.structured_content["note"] == tools_charts.CHART_SHOWN_NOTE
    assert f"declares {UI_EXTENSION_ID}: True" in caplog.text


@pytest.mark.parametrize("window", [{}, {"start": START.isoformat()}], ids=["hours", "start"])
async def test_show_measurements_chart_window_ends_now(client, respx_mock, window):
    mock_chart(respx_mock, [])

    result = await client.call_tool("show_measurements_chart", {**KOELN_W, **window})

    end = datetime.fromisoformat(result.structured_content["end"])
    assert NOW <= end <= datetime.now(UTC)


async def test_show_measurements_chart_window_in_utc(client, respx_mock):
    mock_chart(respx_mock, [])

    result = await client.call_tool("show_measurements_chart", {**KOELN_W, **CHART_WINDOW})

    # START and END are in German time
    data = result.structured_content
    assert (data["start"], data["end"]) == (
        START.astimezone(UTC).isoformat(), END.astimezone(UTC).isoformat()
    )


async def test_show_measurements_chart_unknown_parameter(client, respx_mock):
    # Rejected before the measurements, which respx would refuse unmocked
    respx_mock.get(STATION_URL).respond(json=load_fixture("station_koeln"))

    with pytest.raises(ToolError, match="has no parameter 'LT'; it has Q, W"):
        await client.call_tool(
            "show_measurements_chart", {"uuid": KOELN_UUID, "parameter": "LT"}
        )


async def test_show_measurements_chart_ignores_case_of_parameter(client, respx_mock):
    # The API takes "w" as well; respx serves only the measurements of "W"
    route = mock_chart(respx_mock, load_fixture("measurements_w"))

    result = await client.call_tool(
        "show_measurements_chart", {"uuid": KOELN_UUID, "parameter": "w"}
    )

    # The chart UI shows the short name and passes it on to its tool calls
    assert result.structured_content["parameter"] == "W"
    assert route.called


async def test_show_measurements_chart_unknown_parameter_is_logged_as_warning(respx_mock):
    respx_mock.get(STATION_URL).respond(json=load_fixture("station_koeln"))

    with pytest.raises(ToolError, match="has no parameter 'LT'") as exc:
        await tools_charts.show_measurements_chart(KOELN_UUID, "LT")
    assert exc.value.log_level == logging.WARNING


async def test_get_chart_values(client, respx_mock, timeseries_w, snapshot_json):
    route = respx_mock.get(MEASUREMENTS_URL).respond(json=load_fixture("measurements_w"))

    result = await client.call_tool("get_chart_values", {**KOELN_W, **CHART_WINDOW})

    assert dict(route.calls.last.request.url.params) == CHART_WINDOW
    assert result.structured_content == snapshot_json
    # The values go only once, in structuredContent; the text just counts them
    assert result.content[0].text == (
        "8 values for the chart UI; they are not meant for the model."
    )


async def test_get_chart_values_marks_gaps(client, respx_mock):
    mock_history(respx_mock, series(
        datetime(2026, 10, 6, 10, 0, tzinfo=UTC), [50.0, 50.5, None, None, 51.0]
    ))

    result = await client.call_tool("get_chart_values", {**KOELN_W, **CHART_WINDOW})

    assert result.structured_content == {
        "start": "2026-10-06T12:00:00+02:00",
        "interval_minutes": 15,
        "timestamps": None,
        "values": [50, 50.5, None, None, 51],
    }


async def test_get_chart_values_across_change_of_time(client, respx_mock):
    # On 25 October 2026 the clocks go back from 03:00 CEST to 02:00 CET
    mock_history(respx_mock, series(datetime(2026, 10, 24, 23, 0, tzinfo=UTC), [48.0] * 16))

    result = await client.call_tool("get_chart_values", {**KOELN_W, **CHART_WINDOW})

    # The repeated hour takes four slots like any other, without gap or overlap
    data = result.structured_content
    assert (data["start"], data["values"]) == ("2026-10-25T01:00:00+02:00", [48] * 16)


@pytest.mark.parametrize(
    ("first", "timeseries", "timestamps"),
    [
        (
            datetime(2026, 10, 6, 10, 0, tzinfo=UTC),
            {"equidistance": None},
            ["2026-10-06T12:00:00+02:00", "2026-10-06T12:30:00+02:00"],
        ),
        (
            datetime(2026, 10, 6, 10, 7, tzinfo=UTC),
            {},
            ["2026-10-06T12:07:00+02:00", "2026-10-06T12:37:00+02:00"],
        ),
    ],
    ids=["unknown-interval", "off-grid"],
)
async def test_get_chart_values_without_grid(
    client, respx_mock, first, timeseries, timestamps
):
    mock_history(respx_mock, series(first, [48.0, None, 49.0]), **timeseries)

    result = await client.call_tool("get_chart_values", {**KOELN_W, **CHART_WINDOW})

    assert result.structured_content == {
        "start": None, "interval_minutes": None, "timestamps": timestamps, "values": [48, 49]
    }


async def test_get_chart_values_past_the_kept_history(client, respx_mock):
    # E.g. a chart reopened weeks later: the API returns what it still keeps,
    # here nothing
    mock_history(respx_mock, [])
    window = {
        "start": (NOW - timedelta(days=40)).isoformat(),
        "end": (NOW - timedelta(days=33)).isoformat(),
    }

    result = await client.call_tool("get_chart_values", {**KOELN_W, **window})

    assert result.structured_content == {
        "start": None, "interval_minutes": 15, "timestamps": None, "values": []
    }


def mock_forecast(respx_mock, values: list[dict[str, Any]]):
    """Kaub with its forecast WV, serving ``values`` as the latest run."""
    respx_mock.get(KAUB_URL).respond(json=load_fixture("station_kaub_forecast"))
    return respx_mock.get(FORECAST_URL).respond(json=values)


async def test_get_water_level_forecast(client, respx_mock, snapshot_json):
    mock_forecast(respx_mock, load_fixture("forecast_kaub"))

    result = await client.call_tool("get_water_level_forecast", {"uuid": KAUB_UUID})

    data = result.structured_content
    # The last forecast; the estimates follow it
    assert data["forecast_until"] == "2026-11-07T07:00+01:00"
    assert data["values"]["2026-11-07T09:00+01:00"] == 15
    # The measured W and its reference values, to compare the run with
    assert data["current"]["value"] == 19
    assert data["characteristic_values"]["NNW"] == 25
    assert json.loads(result.content[0].text) == data
    assert data == snapshot_json


async def test_get_water_level_forecast_with_range(client, respx_mock):
    # Values from the Oder, whose source gives a range around each value
    mock_forecast(respx_mock, load_fixture("forecast_kietz"))

    result = await client.call_tool("get_water_level_forecast", {"uuid": KAUB_UUID})

    values = result.structured_content["values"]
    assert values["2026-11-07T06:00+01:00"] == [180, 184, 188]


async def test_get_water_level_forecast_names_nearest_stations_with_one(respx_mock):
    # The fixture has no WV, while the list of the Rhine's stations with one
    # holds Köln as well
    respx_mock.get(STATION_URL).respond(json=load_fixture("station_koeln"))
    route = respx_mock.get(STATIONS_URL).respond(
        json=load_fixture("stations_forecast_rhein")
    )

    with pytest.raises(ToolError) as exc:
        await tools_forecast.get_water_level_forecast(KOELN_UUID)

    assert dict(route.calls.last.request.url.params) == {
        "waters": "RHEIN", "timeseries": "WV"
    }
    # The three nearest by river kilometer, in the order of the river
    assert re.fullmatch(
        r"Station KÖLN has no water level forecast \(WV\)\. Nearest stations on "
        r"RHEIN with one: KOBLENZ \(km 591\.49, uuid [-0-9a-f]+\), "
        r"DÜSSELDORF \(km 744\.2, uuid [-0-9a-f]+\), "
        r"DUISBURG-RUHRORT \(km 780\.8, uuid [-0-9a-f]+\)\.",
        str(exc.value),
    )
    assert exc.value.log_level == logging.WARNING


async def test_get_water_level_forecast_none_on_the_water(client, respx_mock):
    respx_mock.get(STATION_URL).respond(json=load_fixture("station_koeln"))
    respx_mock.get(STATIONS_URL).respond(json=[])

    with pytest.raises(
        ToolError, match=r"has no water level forecast \(WV\)\. No station on RHEIN has one\.$"
    ):
        await client.call_tool("get_water_level_forecast", {"uuid": KOELN_UUID})


@pytest.mark.parametrize(
    ("tool", "arguments"),
    [
        ("get_recent_measurements", {"uuid": KAUB_UUID}),
        ("get_measurement_history", {"uuid": KAUB_UUID}),
        ("get_measurements_chart", {"uuid": KAUB_UUID}),
        ("show_measurements_chart", {"uuid": KAUB_UUID}),
        ("compare_stations", {"uuids": [KAUB_UUID]}),
    ],
)
async def test_measurement_tools_reject_the_forecast(client, respx_mock, tool, arguments):
    # Rejected before any request, which respx would refuse unmocked
    with pytest.raises(
        ToolError, match="wv is a water level forecast.*call get_water_level_forecast"
    ):
        await client.call_tool(tool, {**arguments, "parameter": "wv"})


def water_levels(changes: dict[str, tuple[float, str, str]]) -> list[dict[str, Any]]:
    """The stations of the overview fixture, with the current W of some, by
    name, set to (value, state_mnw_mhw, state_nsw_hsw)."""
    stations = load_fixture("stations_water_levels")
    for station in stations:
        if station["longname"] in changes:
            value, state_mnw_mhw, state_nsw_hsw = changes[station["longname"]]
            w = next(ts for ts in station["timeseries"] if ts["shortname"] == "W")
            w["currentMeasurement"].update(
                value=value, stateMnwMhw=state_mnw_mhw, stateNswHsw=state_nsw_hsw
            )
    return stations


def mock_water_levels(respx_mock, stations: list[dict[str, Any]] | None = None):
    return respx_mock.get(STATIONS_URL).respond(
        json=load_fixture("stations_water_levels") if stations is None else stations
    )


def names(result) -> list[str]:
    return [s["station"] for s in result.structured_content["stations"]]


async def test_get_water_level_overview(client, respx_mock, snapshot_json):
    mock_water_levels(respx_mock)

    result = await client.call_tool("get_water_level_overview", {"water": "rhein"})

    data = result.structured_content
    # A longitudinal section, by river kilometer
    assert names(result) == ["KONSTANZ-RHEIN", "RHEINWEILER", "WORMS", "KAUB", "KÖLN"]
    assert data["counts"] == {"low": 3, "normal": 1, "unknown": 1}
    kaub, koeln = data["stations"][3], data["stations"][4]
    assert (kaub["notes"], kaub["forecast"]) == (["below NNW"], True)
    # Köln stands at its record low, not below it
    assert koeln["value"] == koeln["characteristic_values"]["NNW"]
    assert koeln["notes"] == []
    assert data["latest"] == "2026-11-05T09:45+01:00"
    assert json.loads(result.content[0].text) == data
    assert data == snapshot_json


async def test_get_water_level_overview_of_germany(client, respx_mock):
    mock_water_levels(respx_mock)

    result = await client.call_tool("get_water_level_overview", {})

    data = result.structured_content
    # Only the notable stations, but every station counted
    assert names(result) == ["KAUB"]
    assert data["counts"] == {
        "low": 4, "normal": 1, "unknown": 4, "commented": 1, "out-dated": 1
    }
    assert list(data["waters"]) == [
        "ALTE MAAS", "DATTELN-HAMM-KANAL", "DONAU", "DORTMUND-EMS-KANAL", "ELBE",
        "NORDSEE", "RHEIN",
    ]
    assert data["waters"]["RHEIN"] == {"low": 3, "normal": 1, "unknown": 1}
    assert data["latest"] == "2026-11-05T09:51+01:00"


async def test_get_water_level_overview_most_severe_first(client, respx_mock):
    mock_water_levels(respx_mock, water_levels({
        "WORMS": (900.0, "high", "high"),  # above HHW (822)
        "KÖLN": (1000.0, "high", "high"),  # above HSW (830)
        "DRESDEN": (480.0, "high", "normal"),
    }))

    result = await client.call_tool("get_water_level_overview", {})

    # Records first, by water body and km, then above HSW, then high
    assert names(result) == ["WORMS", "KAUB", "KÖLN", "DRESDEN"]
    notes = [s["notes"] for s in result.structured_content["stations"]]
    assert notes == [["above HHW", "above HSW"], ["below NNW"], ["above HSW"], []]


async def test_get_water_level_overview_of_several_waters(client, respx_mock):
    mock_water_levels(respx_mock)

    result = await client.call_tool(
        "get_water_level_overview", {"water": "Elbe, dortmund-ems-kanal"}
    )

    # Short and long names, in the requested order
    assert names(result) == ["DRESDEN", "HERBRUM HAFENDAMM"]
    assert list(result.structured_content["waters"]) == ["ELBE", "DORTMUND-EMS-KANAL"]


@pytest.mark.parametrize(
    ("water", "message"),
    [
        ("Rhine", "Unknown water 'Rhine'; did you mean RHEIN"),
        ("Amazonas", "Unknown water 'Amazonas'; water bodies have German names"),
    ],
)
async def test_get_water_level_overview_unknown_water(client, respx_mock, water, message):
    mock_water_levels(respx_mock)

    with pytest.raises(ToolError, match=message):
        await client.call_tool("get_water_level_overview", {"water": f"ELBE, {water}"})


async def test_get_water_level_overview_state_filters_only_stations(client, respx_mock):
    mock_water_levels(respx_mock)

    result = await client.call_tool(
        "get_water_level_overview", {"water": "RHEIN", "state": "low"}
    )

    data = result.structured_content
    assert names(result) == ["WORMS", "KAUB", "KÖLN"]
    assert data["counts"] == {"low": 3, "normal": 1, "unknown": 1}
    assert (data["total_matches"], data["returned"]) == (3, 3)


async def test_get_water_level_overview_notes(client, respx_mock):
    # A disturbed value below NNW (730) is no record
    mock_water_levels(
        respx_mock, water_levels({"ERLAU": (700.0, "commented", "commented")})
    )

    result = await client.call_tool(
        "get_water_level_overview", {"water": "DEK, NORDSEE, DONAU, DHK"}
    )

    stations = {s["station"]: s for s in result.structured_content["stations"]}
    # Tidal gauges have no MNW and MHW, so the API leaves them unknown
    assert stations["HERBRUM HAFENDAMM"]["notes"] == ["tidal"]
    assert stations["HERBRUM HAFENDAMM"]["state_mnw_mhw"] == "unknown"
    assert stations["BAKE Z"]["notes"] == ["tidal"]
    assert stations["ERLAU"]["notes"] == []
    # A canal in m+NN has no characteristic values in that unit
    assert stations["WALTROP"]["unit"] == "m+NN"
    assert stations["WALTROP"]["characteristic_values"] == {}


async def test_get_water_level_overview_truncated(client, respx_mock, monkeypatch):
    monkeypatch.setattr(tools_overview, "MAX_STATIONS", 2)
    mock_water_levels(respx_mock)

    result = await client.call_tool("get_water_level_overview", {"water": "RHEIN"})

    data = result.structured_content
    assert names(result) == ["KONSTANZ-RHEIN", "RHEINWEILER"]
    assert (data["total_matches"], data["returned"], data["truncated"]) == (5, 2, True)


async def test_get_water_level_overview_shares_a_download(client, respx_mock):
    route = mock_water_levels(respx_mock)

    await client.call_tool("get_water_level_overview", {})
    await client.call_tool("get_water_level_overview", {"water": "RHEIN"})

    assert route.call_count == 1


async def test_show_water_level_map(client, respx_mock):
    mock_water_levels(respx_mock)

    result = await client.call_tool("show_water_level_map", {"water": "RHEIN"})

    data = result.structured_content
    # The model gets the counts and the notable stations; the map UI loads
    # every station itself
    assert data["counts"] == {"low": 3, "normal": 1, "unknown": 1}
    assert names(result) == ["KAUB"]
    assert data["note"] == tools_overview.MAP_NOT_SHOWN_NOTE
    assert json.loads(result.content[0].text) == data


async def test_show_water_level_map_of_germany_matches_overview(client, respx_mock):
    mock_water_levels(respx_mock)

    overview = await client.call_tool("get_water_level_overview", {"state": "low"})
    shown = await client.call_tool("show_water_level_map", {"state": "low"})

    assert {k: v for k, v in shown.structured_content.items() if k != "note"} == (
        overview.structured_content
    )


async def test_show_water_level_map_note_with_apps(respx_mock):
    mock_water_levels(respx_mock)

    async with Client(mcp, extensions=[advertise(UI_EXTENSION_ID)]) as apps_client:
        result = await apps_client.call_tool("show_water_level_map", {})

    assert result.structured_content["note"] == tools_overview.MAP_SHOWN_NOTE


async def test_get_water_level_map_stations(client, respx_mock):
    mock_water_levels(respx_mock)

    result = await client.call_tool("get_water_level_map_stations", {"water": "RHEIN"})

    stations = result.structured_content["stations"]
    # Every station in scope, by km, with what a marker needs
    assert [s["longname"] for s in stations] == [
        "KONSTANZ-RHEIN", "RHEINWEILER", "WORMS", "KAUB", "KÖLN"
    ]
    kaub = stations[3]
    assert set(kaub) == {
        "uuid", "longname", "water", "km", "latitude", "longitude",
        "water_level", "forecast",
    }
    assert kaub["water_level"] == {
        "value": 19, "unit": "cm", "state_mnw_mhw": "low", "notes": ["below NNW"]
    }
    assert isinstance(kaub["latitude"], float) and kaub["forecast"] is True
    # The stations go only to the map UI; the text just counts them
    assert "5 stations" in result.content[0].text
    assert "KAUB" not in result.content[0].text


@pytest.mark.parametrize(
    ("arguments", "count"),
    [({}, 11), ({"state": "low"}, 4), ({"water": "RHEIN", "state": "low"}, 3)],
    ids=["germany", "low", "rhein-low"],
)
async def test_get_water_level_map_stations_scope(client, respx_mock, arguments, count):
    mock_water_levels(respx_mock)

    result = await client.call_tool("get_water_level_map_stations", arguments)

    assert len(result.structured_content["stations"]) == count


async def test_water_level_map_tools_are_linked_to_the_ui(client):
    tools = {t.name: t for t in await client.list_tools()}

    # The same UI as the stations map
    assert tools["show_water_level_map"].meta["ui"] == {"resourceUri": MAP_UI_URI}
    # Hosts keep the stations from the model; only the map UI calls the tool
    assert tools["get_water_level_map_stations"].meta["ui"] == {"visibility": ["app"]}


async def test_chart_tools_are_linked_to_the_ui(client):
    tools = {t.name: t for t in await client.list_tools()}

    assert tools["show_measurements_chart"].meta["ui"] == {"resourceUri": CHART_UI_URI}
    # Hosts keep get_chart_values from the model; only the chart UI calls it
    assert tools["get_chart_values"].meta["ui"] == {"visibility": ["app"]}


async def test_unknown_station_raises_tool_error(client, respx_mock):
    respx_mock.get(STATION_URL).respond(
        404, json={"status": 404, "message": "Station does not exist."}
    )

    with pytest.raises(ToolError, match=f"Unknown station '{KOELN_UUID}'"):
        await client.call_tool("get_station_info", {"uuid": KOELN_UUID})


@pytest.mark.parametrize(
    "tool",
    [
        "get_characteristic_values",
        "get_recent_measurements",
        "get_measurement_history",
        "get_measurements_chart",
    ],
)
async def test_unknown_parameter_names_those_of_the_station(client, respx_mock, tool):
    # The API answers with the same 404 for the metadata and the chart of an
    # unknown station or parameter; the station tells them apart
    respx_mock.get(
        url__startswith=f"{OFFICIAL_API_URL}/stations/{KOELN_UUID}/LT"
    ).respond(404, json={"status": 404, "message": "Timeseries does not exist."})
    respx_mock.get(STATION_URL).respond(json=load_fixture("station_koeln"))

    with pytest.raises(ToolError, match="has no parameter 'LT'; it has Q, W"):
        await client.call_tool(tool, {"uuid": KOELN_UUID, "parameter": "LT"})


async def test_upstream_non_json_raises_tool_error(client, respx_mock):
    # E.g. a maintenance page delivered with status 200
    respx_mock.get(STATION_URL).respond(200, html="<html>Wartungsarbeiten</html>")

    with pytest.raises(ToolError, match="no valid JSON.*text/html"):
        await client.call_tool("get_station_info", {"uuid": KOELN_UUID})


@pytest.mark.parametrize(
    ("mock", "message"),
    [
        ({"return_value": httpx2.Response(503)}, "HTTP 503"),
        ({"side_effect": httpx2.ReadTimeout("read timed out")}, "timed out"),
        ({"side_effect": httpx2.ConnectError("connection refused")},
         "Could not reach upstream API"),
    ],
    ids=["server-error", "timeout", "connection-error"],
)
async def test_upstream_failures_raise_tool_error(client, respx_mock, mock, message):
    respx_mock.get(STATION_URL).mock(**mock)

    with pytest.raises(ToolError, match=message):
        await client.call_tool("get_station_info", {"uuid": KOELN_UUID})


@pytest.mark.parametrize(
    ("tool", "arguments", "argument"),
    [
        ("search_stations", {"limit": 0}, "limit"),
        ("search_stations", {"limit": 1001}, "limit"),
        ("search_stations", {"land": "Sachsen", "match": "fuzzy"}, "match"),
        ("find_nearest_stations", {**KOELN, "limit": 0}, "limit"),
        ("find_nearest_stations", {**KOELN, "radius_km": 0}, "radius_km"),
        ("find_nearest_stations", {**KOELN, "radius_km": 1001}, "radius_km"),
        ("find_nearest_stations", {**KOELN, "latitude": 95}, "latitude"),
        ("find_nearest_stations", {**KOELN, "longitude": -181}, "longitude"),
        ("show_stations_map", {**KOELN, "radius_km": 0}, "radius_km"),
        ("show_stations_map", {**KOELN, "latitude": -91}, "latitude"),
        ("get_recent_measurements", {**KOELN_W, "count": 0}, "count"),
        ("get_recent_measurements", {**KOELN_W, "count": 101}, "count"),
        # Time spans moved to get_measurement_history; hours is not ignored
        ("get_recent_measurements", {**KOELN_W, "hours": 24}, "hours"),
        ("get_measurement_history", {**KOELN_W, "hours": 0}, "hours"),
        ("get_measurement_history", {**KOELN_W, "hours": 841}, "hours"),
        # Without an offset, the time is ambiguous
        ("get_measurement_history", {**KOELN_W, "start": "2026-09-20T00:00"}, "start"),
        ("get_measurement_history", {**KOELN_W, "resolution": "minute"}, "resolution"),
        ("get_measurements_chart", {**KOELN_W, "hours": 841}, "hours"),
        ("get_measurements_chart", {**KOELN_W, "start": "2026-09-20T00:00"}, "start"),
        ("list_search_values", {"field": "station"}, "field"),
        ("compare_stations", {"uuids": []}, "uuids"),
        ("compare_stations", {"uuids": [KOELN_UUID] * 31}, "uuids"),
        # An empty id makes the API return every station, a comma splits one
        ("compare_stations", {"uuids": [""]}, "uuids.0"),
        ("compare_stations", {"uuids": ["  "]}, "uuids.0"),
        ("compare_stations", {"uuids": [f"{KOELN_UUID},{BONN_UUID}"]}, "uuids.0"),
    ],
)
async def test_invalid_arguments_are_rejected(client, respx_mock, tool, arguments, argument):
    with pytest.raises(ToolError, match=rf"validation error for call\[{tool}\]\n{argument}\n"):
        await client.call_tool(tool, arguments)


@pytest.mark.parametrize(
    ("tool", "argument", "constraint"),
    [
        ("search_stations", "limit", {"minimum": 1, "maximum": 1000}),
        ("find_nearest_stations", "limit", {"minimum": 1, "maximum": 1000}),
        ("find_nearest_stations", "radius_km", {"exclusiveMinimum": 0, "maximum": 1000}),
        ("find_nearest_stations", "latitude", {"minimum": -90, "maximum": 90}),
        ("find_nearest_stations", "longitude", {"minimum": -180, "maximum": 180}),
        ("show_stations_map", "limit", {"minimum": 1, "maximum": 1000}),
        ("show_stations_map", "radius_km", {"exclusiveMinimum": 0, "maximum": 1000}),
        ("show_stations_map", "latitude", {"minimum": -90, "maximum": 90}),
        ("show_stations_map", "longitude", {"minimum": -180, "maximum": 180}),
        ("get_recent_measurements", "count", {"minimum": 1, "maximum": 100}),
        ("compare_stations", "uuids", {"minItems": 1, "maxItems": 30}),
        (
            "compare_stations",
            "uuids",
            {"items": {"pattern": r"^[^,]*[^\s,][^,]*$", "type": "string"}},
        ),
    ],
)
async def test_constraints_in_tool_schema(client, tool, argument, constraint):
    tools = {t.name: t for t in await client.list_tools()}
    schema = tools[tool].input_schema["properties"][argument]

    assert constraint.items() <= schema.items()


@pytest.mark.parametrize("tool", WINDOW_TOOLS)
async def test_hours_constraints_in_tool_schema(client, tool):
    tools = {t.name: t for t in await client.list_tools()}
    schema = tools[tool].input_schema["properties"]["hours"]

    # hours is optional, so its constraints sit in the non-null branch
    number = next(s for s in schema["anyOf"] if s.get("type") == "number")
    assert {"exclusiveMinimum": 0, "maximum": 840}.items() <= number.items()


@pytest.mark.parametrize("tool", WINDOW_TOOLS)
async def test_window_in_tool_schema(client, tool):
    tools = {t.name: t for t in await client.list_tools()}
    properties = tools[tool].input_schema["properties"]

    for argument in ("start", "end"):
        assert {"type": "string", "format": "date-time"} in properties[argument]["anyOf"]


async def test_resolution_in_tool_schema(client):
    tools = {t.name: t for t in await client.list_tools()}
    schema = tools["get_measurement_history"].input_schema["properties"]["resolution"]

    assert schema["enum"] == ["auto", "raw", "hour", "day"]


async def test_overview_state_in_tool_schema(client):
    tools = {t.name: t for t in await client.list_tools()}
    schema = tools["get_water_level_overview"].input_schema["properties"]["state"]

    # state is optional, so its values sit in the non-null branch
    values = next(s for s in schema["anyOf"] if "enum" in s)
    assert values["enum"] == ["low", "normal", "high", "unknown", "commented", "out-dated"]


async def test_search_field_in_tool_schema(client):
    tools = {t.name: t for t in await client.list_tools()}
    schema = tools["list_search_values"].input_schema["properties"]["field"]

    assert schema["enum"] == [
        "land", "agency", "einzugsgebiet", "kreis", "country", "gewaesser", "parameter"
    ]


async def test_history_allows_large_results(client):
    tools = {t.name: t for t in await client.list_tools()}

    # Claude Code reads the allowance from the tool's _meta in tools/list
    meta = tools["get_measurement_history"].meta
    assert meta["anthropic/maxResultSizeChars"] == MAX_RESULT_CHARS


@pytest.mark.parametrize(
    ("tool", "properties"),
    [
        ("search_stations", {"total_matches", "returned", "truncated", "stations"}),
        (
            "get_station_info",
            {
                "uuid", "number", "shortname", "longname", "agency",
                "longitude", "latitude", "km", "water", "parameters",
            },
        ),
        ("find_nearest_stations", {"total_matches", "returned", "truncated", "stations"}),
        (
            "show_stations_map",
            {"center", "radius_km", "total_matches", "returned", "truncated", "stations"},
        ),
        ("get_latest_measurements", {"station", "water", "measurements"}),
        (
            "get_characteristic_values",
            {"uuid", "parameter", "unit", "comment", "current", "characteristic_values"},
        ),
        (
            "get_recent_measurements",
            {"uuid", "parameter", "unit", "comment", "measurements"},
        ),
        (
            "get_measurement_history",
            {
                "uuid", "parameter", "unit", "comment", "interval_minutes",
                "summary", "resolution", "truncated", "columns", "rows",
            },
        ),
        (
            "show_measurements_chart",
            {
                "uuid", "parameter", "station", "water", "unit", "comment",
                "interval_minutes", "start", "end", "summary", "note",
            },
        ),
        (
            "get_water_level_forecast",
            {
                "uuid", "station", "water", "unit", "initialized", "source",
                "interval_minutes", "current", "characteristic_values",
                "forecast_until", "summary", "values",
            },
        ),
        (
            "get_water_level_overview",
            {
                "water", "state", "latest", "counts", "waters", "total_matches",
                "returned", "truncated", "stations",
            },
        ),
        (
            "show_water_level_map",
            {
                "water", "state", "latest", "counts", "waters", "total_matches",
                "returned", "truncated", "stations", "note",
            },
        ),
    ],
)
async def test_output_schema_describes_response(client, tool, properties):
    # A plain dict return type would publish only an open object schema
    tools = {t.name: t for t in await client.list_tools()}

    assert set(tools[tool].output_schema["properties"]) == properties


async def test_chart_has_no_output_schema(client):
    tools = {t.name: t for t in await client.list_tools()}

    # It returns image content, not structured data
    assert tools["get_measurements_chart"].output_schema is None


async def test_tools_are_annotated_read_only(client):
    tools = await client.list_tools()

    assert {t.name for t in tools} == {
        "search_stations",
        "list_search_values",
        "get_station_info",
        "find_nearest_stations",
        "show_stations_map",
        "get_latest_measurements",
        "get_characteristic_values",
        "compare_stations",
        "get_recent_measurements",
        "get_measurement_history",
        "get_measurements_chart",
        "show_measurements_chart",
        "get_chart_values",
        "get_water_level_forecast",
        "get_water_level_overview",
        "show_water_level_map",
        "get_water_level_map_stations",
    }
    for tool in tools:
        assert tool.annotations.read_only_hint is True, tool.name
        assert tool.annotations.open_world_hint is True, tool.name
