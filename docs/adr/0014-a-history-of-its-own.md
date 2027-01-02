# ADR-0014: Bright Side keeps a history, and can fetch the past

- **Status:** Accepted
- **Date:** 2027-01-01

## Context

Three things on the page need the past. The chart of the day shows what was
forecast *the evening before*, hour by hour; of that only the sum per surface is
kept (ADR-0009), and the curve of the forecast sensors is overwritten by every
refresh. Week, month and year with a comparison to last year need the energy of
every panel per day. Reading that from the hourly statistics takes one row per
panel and hour: 175 000 rows a year for 20 panels. And whoever installs Bright
Side today should not wait a year for it.

Measured on 2027-01-01 (`docs/upstream.md`): Open-Meteo keeps what it forecast
a day ahead, on a host of its own.

## Decision

**A store of its own,** `.storage/bright_side.<entry>.history`, beside the
learned data and the arrangement. The format of the other two stays the same.

**What is kept,** one short string per local day:

- the forecast of the evening before, in Wh per hour, for the plant as a whole,
- the measured energy of every panel in Wh; a surface with one sensor counts as
  one panel (ADR-0004),
- whether the forecast was recalculated later.

Kept are the running calendar year and the two before, at most 1096 days: the
page opens the year with the last 12 months and compares them with the 12 before,
and in January those reach back into the year before last. That is about 210 KB
with 20 panels and 400 KB with 60; the budget is **500 KB with 60 panels**,
checked by a test. It is written at most once an hour, when Home Assistant stops
and when the entry is unloaded. The forecast is not kept per surface or panel by
the hour: that would multiply the size, and the sum per surface is in the store
of ADR-0009.

**The evening before** is the last forecast before local midnight, not corrected
by the measurement, as in ADR-0009. Once the day has begun nothing changes it.

**The measured energy comes from the hourly statistics** of Home Assistant, as
the sum of the hourly means. Not from the daily ones: their mean leaves out the
hours without a value, and panels are silent at night. Every night, and once
after a start, the days of the last 35 that are missing are read, so a pause
leaves no hole. This is local and needs no question. Sensors without
`state_class` have no statistics; then the page says so.

**Older days only when an administrator asks for them,** month by month, in the
background, never while Home Assistant starts. A day that is already there is
not overwritten. The run can be stopped and started again at any time.

**Old weather forecasts only after a question of their own.** A second host is
allowed for this and for nothing else:
`GET https://previous-runs-api.open-meteo.com/v1/forecast` with

| Parameter | Value |
|---|---|
| `latitude`, `longitude` | the location of Home Assistant, rounded to 2 decimals |
| `hourly` | `shortwave_radiation_previous_day1,diffuse_radiation_previous_day1` |
| `models` | `meteoswiss_icon_ch2` with the source MeteoSwiss, otherwise `best_match` |
| `start_date`, `end_date` | one month |
| `timezone`, `timeformat` | `UTC`, `unixtime` |

- The rounded location leaves Home Assistant, also for owners who chose
  MeteoSwiss so that it does not. So every run asks, in a dialog that names the
  host and what is sent. The answer is not remembered as a setting.
- Only months are asked for that have measured days without a forecast: at most
  36 requests. The rules of ADR-0006 hold for errors, logs, timeout and
  attribution.
- The yield is calculated from it with the present surfaces and the shade
  learned by now. That is not what Bright Side would have said at that time, and
  the lead is always 24 hours. So these days are marked as recalculated wherever
  they are shown.
- **They never count for the hit rate** (ADR-0009) or the cautious value
  (ADR-0008). Those judge what was really said.

**Not in the diagnostics:** energies per day give away the length of the day and
with it the location. Only the number of days is in there.

## Consequences

- The note in ADR-0012 that recording the curves is not worth it no longer
  holds. The first evening after the update is the first with a curve.
- Going back to an earlier version is safe: it does not know the file and leaves
  it alone. Removing the entry with such a version leaves the file behind.
- When a panel is removed its energy of past days stays in the sum of the plant,
  but no longer has a name.
- The same hourly statistics can teach the shade of a panel. The rule for that
  is measured and stands in an amendment to ADR-0004.
- `recorder` becomes an `after_dependency`. Without it everything else works.

## Amendment 2027-01-02 (#150)

The file also holds house, grid, battery and money of every day, under a key of
its own, and the budget with 60 panels is 600 KB. The format of the days stays as
it was. Decided by: ADR-0015.

## Amendment 2027-01-02 (#181)

The file also holds, under the key `compare`, what the suggestion for the battery
would have brought on every day. The budget stays 600 KB. Decided by: ADR-0016,
which describes the format.
