# Pegelonline MCP Server

An MCP server for gauge stations on German federal waterways: it finds stations via
the Pegelonline Dict API and reads their metadata and measurements from the official
Pegelonline REST API.

## Features

- **Station search**: `search_stations` filters by name, water body, agency, state,
  country, catchment area, district, observation parameter or bounding box;
  `find_nearest_stations` searches around a coordinate; `list_search_values` lists
  the values of each filter.
- **Station details**: `get_station_info` returns metadata and the observed
  parameters.
- **Measurements**: `get_latest_measurements` and `get_recent_measurements` return
  the latest values, `get_measurement_history` any span of the last 31 days as
  compact rows or hourly and daily summaries; all with unit and timeseries comment.
  `compare_stations` returns one parameter's current value at up to 30 stations.
- **Overview**: `get_water_level_overview` returns the current water levels along
  whole water bodies, by river kilometer, or the notable stations across Germany,
  with record lows and highs, from a single cached request.
- **Characteristic values**: `get_characteristic_values` returns a water level's
  reference values (MNW, MW, MHW, HSW, record low and high, tidal values) with the
  current value, so a reading can be told high or low.
- **Forecasts**: `get_water_level_forecast` returns the water level forecast of the
  43 stations that have one, on the Elbe, Oder, Rhine, Danube and Saale, with the
  current value and the characteristic values to compare it with.
- **Charts**: `get_measurements_chart` returns the official line chart of such a
  span as an image for the model, about 480 image tokens whatever the span.
- **Interactive maps**: `show_stations_map` renders the stations around a place on a
  Leaflet map (MCP App) in Claude Desktop and claude.ai, `show_water_level_map` those
  of whole water bodies or of Germany; markers show the current water level.
- **Interactive chart**: `show_measurements_chart` shows the user a zoomable chart
  of such a span (MCP App, uPlot) with switchable characteristic values in Claude
  Desktop and claude.ai; the model receives only the summary.
- **Resources**: water bodies, federal states, agencies, catchment areas and the
  stations per state.
- **Read-only**: every tool is annotated as read-only.
- **Deployment**: stdio for local clients, stateless Streamable HTTP for servers,
  packaged as an RPM for RHEL 9.

## Setup

### Prerequisites

- [uv](https://github.com/astral-sh/uv) installed on your system.

### Installation

1. Clone this repository (or copy the files).
2. Install dependencies:
   ```bash
   uv sync
   ```

## Usage

To run the server in dev mode (with inspector):
```bash
uv run fastmcp dev inspector pegelonline_mcp/server.py
```

To preview the MCP App UIs (station map, measurements chart) in the browser:
```bash
uv run fastmcp dev apps pegelonline_mcp/server.py
```

To run the server normally (stdio transport):
```bash
uv run mcp-server-pegelonline
```
`uv sync` installs the `mcp-server-pegelonline` command; `uv run python -m pegelonline_mcp`
does the same.

Without a clone, `uvx` runs the server straight from GitHub:
```bash
uvx --from git+https://github.com/52North/mcp-server-pegelonline mcp-server-pegelonline
```
In the client registrations below, this command can replace
`uv --directory /path/to/mcp-server-pegelonline run mcp-server-pegelonline`.
`uvx` resolves the dependencies afresh instead of using `uv.lock`, so it may run newer
versions than the tested ones.

To run the tests (upstream APIs are mocked; tool responses are compared against
JSON snapshots in `tests/__snapshots__/`, refresh them with `--snapshot-update`):
```bash
uv run pytest
```

Lint and type checks (both configured in `pyproject.toml`, versions pinned in `uv.lock`):
```bash
uv run ruff check
uv run mypy
```

The CI workflow (`.github/workflows/ci.yml`) runs these checks and the tests on
Python 3.12 and 3.14, imports the server without the dev dependencies, and checks
that `packaging/requirements.txt` matches `uv.lock`, on every push to `master` and
every pull request.

### Registering with Gemini CLI

To use this server with Gemini CLI, register it with the following command:

```bash
gemini mcp add pegelonline-dict -- uv --directory /path/to/mcp-server-pegelonline run mcp-server-pegelonline
```

*Note: Replace `/path/to/mcp-server-pegelonline` with the absolute path to this project's directory.*

### Registering with Claude Code

The repository ships a project-scoped [`.mcp.json`](.mcp.json), so Claude Code picks the
server up automatically when started inside this directory. To register it manually
(e.g., with user scope):

```bash
claude mcp add pegelonline-dict -- uv --directory /path/to/mcp-server-pegelonline run mcp-server-pegelonline
```

Note: Claude Code is a CLI and does not render MCP Apps — the `show_stations_map`
tool falls back to its structured station list there, and `show_measurements_chart`
returns only its summary; Claude Code keeps the app-only `get_chart_values` from the
model. Nor does it display images: the chart from `get_measurements_chart` reaches
only the model.

### Registering with Claude Desktop

Claude Desktop supports MCP Apps, so `show_stations_map` renders the interactive
Leaflet map inline and `show_measurements_chart` the interactive chart. The image from
`get_measurements_chart`, by contrast, appears only inside the expanded tool call. Add the server to `%APPDATA%\Claude\claude_desktop_config.json`
(Windows) or `~/Library/Application Support/Claude/claude_desktop_config.json` (macOS):

```json
{
  "mcpServers": {
    "pegelonline-dict": {
      "command": "uv",
      "args": [
        "--directory",
        "/path/to/mcp-server-pegelonline",
        "run", "mcp-server-pegelonline"
      ]
    }
  }
}
```

Use absolute paths; if Claude Desktop cannot find `uv`, use the absolute path to the
`uv` executable as `command`. Fully restart Claude Desktop afterwards (quit from the
tray icon, not just the window).

### Registering with claude.ai (web)

claude.ai cannot spawn local processes — the server must be reachable over HTTPS
using the Streamable HTTP transport:

1. Run the server with HTTP transport:
   ```bash
   uv run uvicorn pegelonline_mcp.asgi:app --port 8000 --log-config packaging/log-config.yaml
   ```
2. Expose it via a public HTTPS URL (for testing e.g. `cloudflared tunnel --url http://localhost:8000`;
   for production deploy it to a host).
3. In claude.ai open **Settings → Connectors → Add custom connector** and enter the
   MCP endpoint URL (FastMCP serves it under `/mcp`, e.g. `https://your-host/mcp`).
4. Enable the connector in a conversation. MCP Apps are rendered inline, so the
   station map and the interactive chart work there as well. The image from
   `get_measurements_chart` is visible in the chat.

## Tools

All tools only read from the Pegelonline APIs and are annotated with
`readOnlyHint` and `openWorldHint`, so clients can allow them without asking
for confirmation.

Each tool except `get_measurements_chart` and `get_chart_values` publishes an output
schema that describes its response, generated from the types in
[`pegelonline_mcp/models.py`](pegelonline_mcp/models.py). The server validates every
such response against it. Fields taken from the upstream APIs may be `null`, since
some stations lack e.g. coordinates or a district. `get_measurements_chart` returns
MCP image content (`image/png`) instead, `get_chart_values` its values in
`structuredContent` without a schema.

An unknown station or parameter fails with an error that says which, and a missing
parameter's error names those the station has. The official API answers both with
the same 404 for a station parameter, so the tools that request one directly
(`get_characteristic_values`, `get_recent_measurements`, `get_measurement_history`,
`get_measurements_chart`) then ask for the station in a second request.

### `search_stations`

Searches for stations with the following optional parameters:
- `station`: Station name (e.g., 'Köln').
- `gewaesser`: Water body, by short name or whole long name (e.g., 'Rhein', 'NOK' or
  'Nord-Ostsee-Kanal').
- `agency`: Competent agency (e.g., 'Dresden').
- `land`: Federal state (e.g., 'Hamburg').
- `country`: Country (e.g., 'Deutschland').
- `einzugsgebiet`: Catchment area (e.g., 'Ems').
- `kreis`: District (e.g., 'Emsland').
- `ort`: Place, the city, town, village or municipality from OpenStreetMap (e.g.,
  'Köln').
- `parameter`: Observation parameter, its whole short or long name (e.g., 'WT' for
  water temperature).
- `bbox`: Bounding box (minLon, minLat, maxLon, maxLat).
- `q`: General search query.
- `match`: How the text filters compare: `contains` (default) or `exact`.

The API combines multiple parameters with a logical AND, `q` included:
`q=Havel&land=Berlin` returns 2 of the 89 stations `q=Havel` finds. An optional
`limit` (default: 50) caps the number of returned stations; the response reports
`total_matches` and `truncated` so cut-off results are visible. With `q`, the
tool asks the Dict API for the best matches first (`sort=relevance`): whole names,
numbers or UUIDs, then water bodies, places and districts, then parts of names. A
cut-off result keeps them: `q='Dresden'` lists the station DRESDEN before SCHÖNA
and PIRNA, which only match through their agency `STANDORT DRESDEN`.

Text filters match case-insensitive substrings, also of alternative (e.g.,
English) names: `land='Sachsen'` also returns stations in Niedersachsen and
Sachsen-Anhalt, 221 in all. With `match='exact'`, `station`, `gewaesser`,
`agency`, `land`, `country`, `einzugsgebiet`, `kreis` and `ort` take only whole
names or whole alternative names: `land='Sachsen'` then finds the 6 stations in
Sachsen, `land='Saxony'` the same. `ort='Dresden'` finds the one station in
Dresden, while `q='Dresden'` also matches the agency `STANDORT DRESDEN` and finds
16. `gewaesser` takes a long name only as a whole:
`gewaesser='Nord-Ostsee-Kanal'` finds the 8 stations of `NOK`. `parameter` takes
only a whole short or long name, the long name also without the suffix
`ROHDATEN`: `parameter='Wassertemperatur'` finds the same 141 stations as
`parameter='WT'`. `list_search_values` lists the values of each filter.

Each station is returned in compact form: UUID, names, agency, water body,
coordinates, MQTT topic, observation parameters and its `country`, `land`,
`kreis`, `city` (the place `ort` matches) and `einzugsgebiet`, so exact matches
can be checked. Further details come from `get_station_info`.

### `list_search_values`

Lists the values of one `search_stations` filter (`field`: `land`, `agency`,
`einzugsgebiet`, `kreis`, `country`, `gewaesser` or `parameter`), sorted, each
with the number of stations that have it. It helps when a search finds nothing
or too much. Stations without the value are skipped.

For `gewaesser` and `parameter` the value is the short name (e.g., `NOK`, `WT`),
with the long names behind it in `longnames`; the filter takes both. For
`parameter` the long names come as the filter compares them, with spaces instead
of underscores and without the suffix `ROHDATEN`: `Q` stands for `ABFLUSS`,
whether a timeseries is named `ABFLUSS` or `ABFLUSS_ROHDATEN`.

The tool reads the cached download of all stations that `states://list`,
`agencies://list` and `catchment-areas://list` share, so it sends no request of
its own while the cache is fresh. The largest list, `kreis` with 171 districts,
takes about 7 900 characters.

### `get_station_info`

Returns static metadata for a station by `uuid`: names, agency, coordinates,
river kilometer, water body and the available observation parameters
(shortname, longname, unit, measurement interval, gauge zero, comment). They
include the water level forecast `WV` where a station has one; its values come
from `get_water_level_forecast`.

### `get_latest_measurements`

Returns the latest measurement of every parameter (e.g., water level, flow,
temperature) for a station by `uuid`, each with the comment on its timeseries
(e.g., a disturbance or why discharge is currently not determined). Water levels
also report two states: `state_mnw_mhw` relative to mean low and mean high
water, and `state_nsw_hsw` relative to the highest navigable water level.

### `get_characteristic_values`

Returns the characteristic values (Kennwerte) of one parameter of a station by
`uuid` (`parameter` defaults to `W`) together with its current value and both
states, from a single request. Only water levels have characteristic values,
about three quarters of them; other parameters return an empty list. Each value
has `shortname`, `longname`, `value` and `unit`, plus `valid_from` for fixed
values (HSW, flood marks), `timespan_start`/`timespan_end` for statistics (MNW,
MW, MHW) or `occurrences` for extremes (NNW, HHW; dates or only years). They
come in the API's order, since not all are water levels: TuGLW is a fairway
depth, and on canals OBW and UBW are heights in `m` while W is in `m+NN`.

### `compare_stations`

Returns the current value of one parameter (`parameter` defaults to `W`) at up to
30 stations by `uuids`, from a single request to the official API, which accepts
no more ids at once. Each UUID is an item of its own: empty items and
comma-separated UUIDs are rejected, since the API would return every station for
an empty id and split the others. Each station comes with its name, water body, river
kilometer, unit, gauge zero, timeseries comment, the current value with both
states, and its characteristic values as short name and value (e.g.,
`{"MNW": 114.0, "MW": 297.0, "MHW": 725.0}`); `get_characteristic_values` has
their long names, periods and dates.

Water levels refer to each station's own gauge zero, so the W values of
different stations are not comparable directly; the states, the characteristic
values and the absolute height (gauge zero + W / 100) are. The stations come in
the requested order. The API leaves out unknown stations and stations without
the parameter without an error; `not_found` lists their UUIDs. 30 stations on
the Elbe take about 13 000 characters.

### `get_water_level_overview`

Returns the current water levels along whole water bodies or across Germany, for
questions such as "how is the Rhine?" or "where is low water now?". These took
three calls and about 32 000 characters before: `search_stations` (without river
kilometers) and `compare_stations` twice, at most 30 stations each.

One request to the official API returns all 737 stations with a water level: W
with its current value, both states and characteristic values, and the forecast
`WV` where there is one. It takes 1.4 MB, about 100 KB gzipped, and half a second.
The tool caches it for 5 minutes, so an overview of Germany and one of a water body
share a download; the values change every 15 minutes.

- With `water` (German short or long names, several separated by commas, in any
  case), `stations` lists every station on those water bodies, by water body and
  river kilometer: about 9 700 characters for the 36 stations on the Rhine, 17 000
  for the 67 on the Elbe. An unknown name fails with similar ones, e.g. `RHEIN`
  for `Rhine`.
- Without `water`, `stations` lists only the notable stations in Germany, most
  severe first: record lows and highs, then above HSW, then `state_mnw_mhw` `high`.
  On 2026-11-05, that was 8 stations below NNW in about 5 600 characters.

`state` keeps only the stations in that `state_mnw_mhw`. `counts` and `waters`
count all stations in scope per state, before that filter. At most 100 stations
are listed; `total_matches` and `truncated` tell if there were more.

Each station has its `uuid`, water body, river kilometer, value and unit, both
states, and those of NNW, MNW, MW, MHW, HSW and HHW it has in the unit of W. `notes`
mark a value below NNW or above HHW (not for disturbed or stale values), above HSW,
and tidal gauges: they have MTnw and MThw instead of MNW and MHW, so the API rates
them `unknown`; rating each value against them would call every low tide low.
`forecast` marks the stations `get_water_level_forecast` has a forecast for.
`latest` is the newest measurement in scope.

### `get_recent_measurements`

Returns the most recent `count` measurements (default: 2, at most 100) for one
parameter (`W`, `Q`, ...) of a station by `uuid`, most recent first. Time spans
are left to `get_measurement_history`, as the measurement interval differs
between timeseries (1, 5, 10, 15 or 60 minutes). The response also carries the
timeseries' `unit`, which differs between stations (e.g., W in `cm` or `m+NN`,
conductivity in `µS/cm` or `mS/cm`), and its `comment`, if any.

### `get_measurement_history`

Returns the measurements of one parameter of a station over a time span, oldest
first: the last `hours` (default: 24) or a window from `start` to `end` (ISO 8601
with UTC offset, both included; `end` defaults to now). A window spans at most
840 hours and starts at most 35 days back; the official API keeps a little over
31 days.

The values come in rows. Each key is the start of an hour in German local time
(CET/CEST) with its UTC offset, and `columns` gives each slot's offset from it in
minutes; 1-minute series use rows of 10 minutes. `null` marks a missing value,
rows without any value are left out, and the hour repeated when daylight saving
time ends appears twice, once with `+02:00` and once with `+01:00`:

```json
{
  "columns": ["+0", "+15", "+30", "+45"],
  "rows": {
    "2026-10-06T12:00+02:00": [48, 48, null, 49],
    "2026-10-06T13:00+02:00": [49, 49, 50, 50]
  }
}
```

`resolution` selects the rows, and the response reports which ones it holds:
- `auto` (default): raw values while the rows hold at most 3360 slots (35 days of
  a 15-minute series), otherwise as `hour`. The whole history of 15- and
  60-minute series always comes raw.
- `raw`: raw values; beyond 3360 slots only the newest rows, with `truncated`.
- `hour`, `day`: `min`, `mean` and `max` per hour or calendar day, and `n`, the
  number of values behind them. Fewer than the interval allows mean gaps; the
  first and last row may also be cut off by the window.

Raw rows need the values on the series' grid. Without a known interval, or with
values off the grid, `auto` and `raw` summarize per hour.

`summary` covers all values of the span in any case: `count`, `missing` grid
slots between the first and last value, `first`, `last`, `min` and `max` with
their timestamps, and `mean`. The response also carries the timeseries' `unit`,
`comment` and `interval_minutes`.

The largest responses reach about 48 000 characters. The tool sets
`_meta["anthropic/maxResultSizeChars"]` to 60 000, so Claude Code keeps them in
context instead of moving them to a file.

### `get_water_level_forecast`

Returns the latest water level forecast (Wasserstandsvorhersage, `WV`) of a station
by `uuid`. 43 stations have one, from four sources: the BfG for the Rhine and the
Danube, the WSA Elbe for the Elbe and the Saale, the LfU Brandenburg for the Oder,
and the BfG for Havelberg. A run covers one to eight days in steps of 60 or 120
minutes.

`values` maps each time in German local time to the expected W. Up to
`forecast_until` the values are forecasts (Vorhersage), later ones estimates
(Abschätzung). On the Oder, each value is `[percentile10, value, percentile90]`.
`initialized` and `source` (the timeseries comment) say when and by whom the run was
computed. The official API keeps only the latest run, which can be a day old, so
its first values may lie in the past. `current`, the latest measured W with both
states, shows how well the run matches, and W's `characteristic_values` (short
name and value, as in `compare_stations`) how low or high the expected levels are.
`summary` is that of `get_measurement_history`. The tool sends two requests: the
station with its forecast series, current W and characteristic values, then the
values of the run. A response takes about 1 600 to 2 400 characters, on the Oder
about 6 100.

For a station without a forecast, the error names the three stations on its water
body nearest by river kilometer that have one, e.g. Oestrich, Kaub and Koblenz for
Bingen. `search_stations` with `parameter='WV'` finds all 43 stations with a
forecast, those on the Rhine with `gewaesser='Rhein'` as well (7), but not
ordered by distance.

`get_station_info` lists `WV`, since `fetch_station` asks for forecast series. The
tools for measured values (`get_recent_measurements`, `get_measurement_history`,
`get_measurements_chart`, `show_measurements_chart` and `compare_stations`) reject
it and point to this tool: the official chart draws no `WV`, the most recent
values would be the furthest estimates, and the history would lose the type and
the range of each value.

### `get_measurements_chart`

Returns the official API's line chart of one parameter of a station as a PNG image
(900 × 400 pixels), for the same time spans as `get_measurement_history`: the last
`hours` (default: 24) or a window from `start` to `end`. The model sees the course
at a glance, with gaps and labeled reference lines such as NNW or MThw, for about
480 image tokens whatever the span; the PNG itself grows to about 190 KB for 35 days
of a 1-minute series. Exact values come from `get_measurement_history`.

The chart has no title, unit or legend: the y-axis shows the values in the
timeseries' unit with a decimal comma, the x-axis German local time. A span without
values gives an empty grid, not an error. Some gauges add a dashed line, e.g. a
forecast; the measured values are the solid line.

The tool sends a single request; only an unknown station or parameter costs a
second one, to say which. A response that is not `image/png` becomes an error.

### `show_measurements_chart`

Shows the user an **interactive chart** (MCP App) of one parameter of a station, for
the same time spans as `get_measurement_history`: the last `hours` (default: 24) or a
window from `start` to `end`. The model receives only the summary: station, water
body, unit, timeseries comment, `interval_minutes`, the window as `start` and `end` in
UTC, and the `summary` of `get_measurement_history`, but no rows; for 31 days of a
1-minute series that is about 520 characters. Clients without MCP Apps show nothing.
A `note` tells the model which case applies, depending on whether the client declared
the `io.modelcontextprotocol/ui` extension. If it did, the note asks the model not to
call `get_measurements_chart` for the same span as well. If not, it points the model
to that tool. A note cannot stop a call made in parallel, though. So the
docstrings and server instructions also tell the model not to call both tools at
once, which in claude.ai would put a second chart in the chat.

The UI ([`pegelonline_mcp/static/measurements_chart.html`](pegelonline_mcp/static/measurements_chart.html))
fetches the values of exactly this window through `get_chart_values`, so the curve
matches the summary, and the characteristic values through
`get_characteristic_values`. It draws them with uPlot, loaded from unpkg pinned by
subresource integrity hashes: zoom by dragging, a crosshair with the values in the
legend, the time axis in German local time, gaps as breaks in the line.
Characteristic values in the series' unit are dashed lines that the legend switches
on and off; at first only those within the curve's range are shown, so a far-off
record level does not flatten the curve. Texts are German for a German host locale
and English otherwise; numbers and dates follow the locale. The UI only accepts
messages from its host frame.

`get_chart_values` (`uuid`, `parameter`, `start`, `end`) serves only this UI: its
`_meta.ui.visibility` is `["app"]`, so Claude Desktop, claude.ai and Claude Code do
not offer it to the model. It returns the values in `structuredContent` only, with a
one-sentence text: `start`, `interval_minutes` and a flat list of `values` with `null`
for gaps, or `timestamps` instead for values off the series' grid. 31 days of a
1-minute series take about 179 000 characters. It does not limit how far back `start`
lies, so a chart reopened later shows what the API still keeps.

Claude Desktop and claude.ai let the UI call tools, pass it these 179 000 characters
and keep `get_chart_values` from the model (checked on 2026-10-16).

### `find_nearest_stations`

Returns gauge stations around a coordinate (`latitude`, `longitude`),
filtered by `radius_km` (default: 25) and sorted nearest-first with a
`distance_km` per station. `limit` defaults to 10.

### `show_stations_map`

Shows an **interactive map** (MCP App) of all stations within a search radius
around a coordinate. In clients that support MCP Apps (e.g., Claude Desktop,
claude.ai) the map is rendered inline: OpenStreetMap tiles, a dashed circle for
the search radius and a marker per station, colored by its current water level.
Clients without MCP Apps support receive the structured station list instead.
Parameters: `latitude`, `longitude`, `radius_km` (default: 25), `limit` (default:
50).

Each station carries `water_level`: value, unit, `state_mnw_mhw` and `notes`, rated
as in `get_water_level_overview` and taken from its cache, or `null` for stations
without a water level. If that download fails, the map still shows the stations,
without water levels. The markers show the states as a polarity: red below MNW,
gray in between, blue above MHW. Unrated stations are hollow rings, tidal gauges
dashed ones, and a strong ring marks a record level or a level above HSW. A legend
counts the stations per kind; a tooltip names a station and its value, and its
popup adds the water body, distance, state, notes, parameters and UUID.

Opening the popup of a station with more parameters than W loads their current
values through `get_latest_measurements`, in hosts that let apps call tools
(`serverTools`): each with its name in the viewer's language, unit, time (with the
date if not today) and timeseries comment. 505 of the 691 stations measure only W,
which the popup already shows, so they need no call. The map keeps loaded values
for 5 minutes.

The map follows the host's theme (OpenStreetMap tiles inverted in dark mode) and
language (German for `de-*`, else English), speaks MCP Apps protocol `2026-01-26`,
shows the error of a failed tool call, loads Leaflet from unpkg pinned by
subresource integrity hashes and only accepts messages from its host frame.

### `show_water_level_map`

Shows the user a map of the current water levels along whole water bodies or across
Germany, the graphic counterpart of `get_water_level_overview`, with the same
arguments: `water` (German short or long names, several separated by commas) and
`state`, which keeps only the stations in that state. It renders in the UI of
`show_stations_map`, with the same markers, legend and popups, but without a search
radius; the legend names the water bodies (or Germany) and the time of the newest
value, and popups give the river kilometer.

Like `show_measurements_chart`, it splits the data between model and map:

- The model receives only the summary: the counts per state, in total and per water
  body, and the notable stations, as `get_water_level_overview` lists them for
  Germany, plus a `note` whether the client shows the map. On 2026-11-05 that was
  about 5 500 characters for Germany and 2 100 for the Rhine.
- The map loads its stations through `get_water_level_map_stations`, a tool only
  for the UI (`visibility: ["app"]`): every station in scope with its coordinates,
  river kilometer and water level, in `structuredContent` only. All 738 stations take
  about 196 000 characters, which reach the UI but not the model. Hosts that let apps
  call no tools show a note instead of the stations.

Both read the cached download of `get_water_level_overview`. The markers shrink when
zoomed out (to 60 % up to zoom level 6, 80 % up to 8), so Germany stays readable.
Since these stations come without their parameters, a popup always asks
`get_latest_measurements` for the other values.

## Resources

- `water-bodies://list`: Returns a list of all available water bodies (Gewässer).
- `states://list`: Returns a list of all federal states (Bundesländer) that have gauge stations. It shares one cached download of all stations with `agencies://list`, `catchment-areas://list` and the `list_search_values` tool.
- `states://{state}/stations`: Returns a list of all stations within a specific federal state (e.g., `states://Nordrhein-Westfalen/stations`).
- `agencies://list`: Returns a list of all agencies (WSV locations and other operators) that run gauge stations, the values of the `agency` search filter.
- `catchment-areas://list`: Returns a list of all catchment areas (Einzugsgebiete) that have gauge stations, the values of the `einzugsgebiet` search filter.
- `ui://pegelonline-dict/stations-map`: Leaflet map UI (`pegelonline_mcp/static/stations_map.html`) rendered inline by MCP-Apps-capable clients for the `show_stations_map` tool.
- `ui://pegelonline-dict/measurements-chart`: uPlot chart UI (`pegelonline_mcp/static/measurements_chart.html`) rendered inline by MCP-Apps-capable clients for the `show_measurements_chart` tool.

## Environment variables

- `PEGELONLINE_DICT_API_URL`: Override the Dict API base URL.
- `PEGELONLINE_API_URL`: Override the official Pegelonline REST API base URL.
- `LOG_LEVEL`: Logging level for the **stdio** runtime (`uv run mcp-server-pegelonline`),
  written to stderr (default: `INFO`).
- `FASTMCP_LOG_ENABLED`: Defaults to `false`, so FastMCP's own messages go through the
  logging setup below and share its format; `true` brings back FastMCP's Rich console
  output.
- `HTTPS_PROXY`, `HTTP_PROXY`, `NO_PROXY`: The standard proxy variables are honored for
  requests to the upstream APIs.

## Logging

Logs always go to **stderr** in the format `<time> <LEVEL> <logger> <message>`, so
they never interfere with the stdio JSON-RPC channel and are captured by journald
in production. The two runtimes are configured differently but share this format:

- **stdio (dev)** — `uv run mcp-server-pegelonline` configures logging in-process; tune it
  with `LOG_LEVEL`.
- **HTTP / uvicorn (prod)** — logging is driven by a
  [`--log-config`](https://www.uvicorn.org/settings/#logging) file
  ([`packaging/log-config.yaml`](packaging/log-config.yaml)), which unifies the app,
  `uvicorn`, and access logs under one format. Edit that file (format string or
  levels) and restart to change production logging. Note the
  effective level in this mode comes from the file, not `LOG_LEVEL`.

  ```bash
  uv run uvicorn pegelonline_mcp.asgi:app --port 8000 --log-config packaging/log-config.yaml
  ```

Both runtimes silence the per-request INFO logs of `httpx2`, since the application
logs each upstream request itself.

Requests the caller has to correct (an unknown station or parameter, an invalid
time window) are logged as `WARNING` with the reason; failures of the upstream APIs
(server errors, timeouts, unreachable hosts, unexpected content) as `ERROR`.
