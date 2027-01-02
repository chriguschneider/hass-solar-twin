# AGENTS.md

Conventions for AI-assisted contributions to this repo (Claude Code,
Cursor, Codex, Aider, or any other assistant). Read this first if you are
an AI assistant working on a branch, or a human driving one.

---

## Shared Skeleton

These conventions apply across all of chriguschneider's repos and come from
[`repo-standard`](https://github.com/chriguschneider/repo-standard). Repo-specific sections follow below.

### Commit attribution

Commits made with AI assistance carry a `Co-Authored-By:` trailer that
names the tool and model honestly, e.g.:

```
Co-Authored-By: Claude <noreply@anthropic.com>
Co-Authored-By: Codex <noreply@openai.com>
```

The exact string is not load-bearing; what matters is that git history
reflects what did the typing.

### Language

English only in code, comments, commit messages, and these repo docs.
Non-English is fine in chat, but never gets persisted to a file or a
commit.

### Comment discipline

Inline comments earn their place by explaining the *why* (a hidden
constraint, a subtle invariant, a workaround), not by restating the
code. The PR description is the place for context that does not survive
the diff.

### Model selection

Route the model to the difficulty, not the other way round:

- **Haiku** — trivial mechanical: typos, docs, a config default, a bumped
  constant, value validation.
- **Sonnet** — the default: normal bug fixes, tests, CI, well-scoped
  features.
- **Opus** — architectural surface: lifecycle/teardown, concurrency,
  hardening, ambiguous root-cause hunting, anything ADR-worthy.

### Parallel work

- **Branch naming**: `<tool-or-initials>/<issue>-<slug>`, e.g.
  `claude/4-config-flow`.
- **Issue claiming**: `gh issue edit <N> --add-assignee @me` before
  starting, so parallel contributors (and the autopilot) see it is taken.
- **Worktrees**: parallelize along module boundaries, one worktree each:
  `git worktree add ../hass-bright-side-<issue> <branch>`. One file, one lane.

### Draft PRs

CI runs on every push. If you iterate with several pushes, open the PR as
a **draft** until you expect CI to pass, then mark ready. Direct push to
`master` is not the flow; open a PR.

### Changelog entries

Every PR that changes user-visible behavior adds an entry to
`CHANGELOG.md` under `## [Unreleased]` in the right subsection
(Added/Changed/Deprecated/Removed/Fixed/Security, per
[Keep a Changelog](https://keepachangelog.com/en/1.0.0/)).

**Exemption:** a fix for a feature that never appeared in a released
version needs no entry — it has no user-visible before-state.

Write entries for users: would they click *Update* because of this line?
HACS and release pages show the section as is. Internal work (refactors,
CI, tests) goes in a short *Under the hood* list at the end of the section,
or nowhere.

The release commit (`chore(release): vX.Y.Z`) renames `## [Unreleased]`
to `## [vX.Y.Z] — YYYY-MM-DD`; the release workflow extracts that section
verbatim as the GitHub release notes.

### Generated files and data

- A committed build output (bundle, generated table, PDF) has a CI check
  that it matches its sources, and is regenerated in the same commit as
  the source change. On a rebase conflict, regenerate; never hand-merge it.
- Test fixtures are trimmed real files (keep the real header, encoding and
  a handful of rows), never hand-written. `tests/README.md` says where each
  one was cut from.
- Domain data (lookup tables, codes, thresholds) cites its source:
  `docs/upstream.md`, a URL or a fixture. Nothing is invented.

### Architectural decisions

If a change adds an upstream endpoint or dependency, adds a platform or a
public option, adds a quality gate, or deviates from an existing ADR, it
needs an ADR. Triggers and the template are in
[`docs/adr/README.md`](docs/adr/README.md). Land the ADR with the code.

Claude Code users get automatic prompts via the repo-local skills in
`.claude/skills/`:

- **`commit-guardian`** — before any `git commit`, checks the staged diff
  against accepted ADRs and these conventions. Non-blocking.
- **`documentation-guardian`** — proposes an ADR when an architectural
  change happens and flags changes that contradict an existing decision.

### Automation

Opt-in, draft-PR-only (see [`docs/agent-automation.md`](docs/agent-automation.md)):
add the **`agent:go`** label to hand an issue to Claude, or write
**@claude** in a comment (owner/collaborators only). The model comes from
the issue's labels via `.github/scripts/pick-model.sh`. Unattended runs
use a tool allowlist, cannot write to `.github/` or `.claude/` (path guard
hook), and only act on issue text from people with write access.

---

## Repo-Specific: Bright Side

### What this is

Knows which side of the house the sun is on. Bright Side turns every solar panel into a light sensor for Home Assistant and derives direct and diffuse sunlight, radiation per facade, shading demand and a PV forecast.

The panels are the sensor: surfaces with different orientations see the same
sun and sky under different angles, which separates direct from diffuse light.
From that follow the sun on every facade, the shading of every single panel
and, later, a forecast that is corrected by what the plant measures.

It is growing into the energy centre of the house, in stages (ADR-0013): first
the sun with its history, then weather and setup, then consumption, grid,
battery and money, and last a suggestion for the battery. Until an ADR for
controlling the battery is accepted, Bright Side **controls nothing**. Blinds,
heating, wallboxes and appliances stay out for good: automations read its
values. Sibling repo:
[hass-meteoswiss-weather](https://github.com/chriguschneider/hass-meteoswiss-weather)
delivers weather data, Bright Side consumes it.

### Repo structure

```
custom_components/bright_side/
├── engine/              # the calculation, pure Python (ADR-0002)
│   ├── sun.py           # sun position
│   ├── horizon.py       # skyline of a surface
│   ├── geometry.py      # angles between sun and plane
│   ├── clearsky.py      # what a cloudless sky delivers
│   ├── light.py         # direct and diffuse light from surfaces (ADR-0003)
│   ├── shading.py       # learned shading per panel (ADR-0004)
│   ├── demand.py        # shading demand with dead band
│   ├── monitor.py       # finds a weak panel, tells it from shade (ADR-0004)
│   ├── calibration.py   # suggests an efficiency from clear hours
│   ├── forecast.py      # expected power of every panel under a forecast sky
│   ├── history.py       # the days kept: forecast of the evening before, energy per panel (ADR-0014)
│   ├── shade_history.py # learns the shade from the hourly statistics (ADR-0004)
│   ├── shade_year.py    # one number for the shade of a panel over the year
│   ├── attention.py     # decides over several days which panel needs somebody
│   ├── nowcast.py       # moves the next hours towards what the plant measures
│   ├── score.py         # hit rate and error of the forecast (ADR-0009)
│   ├── caution.py       # cautious yield from days with a similar forecast
│   ├── station.py       # light against a weather station (ADR-0010)
│   ├── balance.py       # where the power of the house comes from (ADR-0015)
│   ├── consumption.py   # what the house usually uses, by the hour
│   ├── reserve.py       # what the next hours do to the battery, what is left over
│   ├── money.py         # cost, earned, saved, and when the plant is paid off
│   ├── suggest.py       # when keeping, selling or charging the battery is worth more (ADR-0016)
│   ├── tariff.py        # the coming prices a price sensor carries (ADR-0016)
│   ├── compare.py       # what the suggestion of a day would have brought (ADR-0016)
│   ├── energy_days.py   # house, grid, battery and money of every day, as kept
│   └── plant.py         # puts it all together: Plant.evaluate()
├── sources/             # weather sources (ADR-0005)
│   ├── open_meteo.py    # forecasts, only after opt-in (ADR-0006)
│   ├── open_meteo_past.py  # old forecasts, only after a yes to that run (ADR-0014)
│   └── meteoswiss.py    # read through its integration (ADR-0007)
├── __init__.py          # entry setup/unload, platforms, update listener
├── coordinator.py       # reads the sensors, runs the engine, stores what is learned
├── config_flow.py       # plant, options, subentries for surfaces and facades
├── panels.py            # stable identity and label of every panel
├── entity.py            # base entity, one device per surface and facade
├── sensor.py / binary_sensor.py / number.py
├── card.py              # serves the card, tells it what the plant is, corrects shading (ADR-0011)
├── page.py              # the optional page in the sidebar and its commands (ADR-0012)
├── arrangement.py       # the arrangement of the house, checked and stored once (ADR-0012)
├── history.py           # stores the history, fills and fetches it (ADR-0014)
├── energy.py            # forecast for the Energy dashboard (ADR-0008)
├── energy_dashboard.py  # what that dashboard already knows, to fill in a form (ADR-0015)
├── battery_advice.py    # prices to come, and what is missing for a suggestion (ADR-0016)
├── readings.py          # what a sensor says right now, in W
├── flows.py             # house, grid, battery and prices, now and from statistics (ADR-0015)
├── house_energy.py      # reads and remembers them, and answers bright_side/energy
├── diagnostics.py       # redacted diagnostics download
├── const.py             # DOMAIN, VERSION, constants
├── frontend/            # the card and the page: plain ES modules, no build step
│   ├── bright-side-card.js         # the card
│   ├── bright-side-card-editor.js  # its visual editor
│   ├── popup.js         # its pop-ups
│   ├── bright-side-tile-card.js / bright-side-tile-card-editor.js  # one box of Today as a card, and its editor
│   ├── tile-config.js / tile-feed.js / tile-view.js  # its configuration (pure), the shared questions, the drawing
│   ├── box-style.js     # the looks of the boxes of Today, for page and tile cards
│   ├── areas.js         # the areas of the card editors
│   ├── layout.js        # where every panel goes, pure
│   ├── edge.js          # sun, times and compass on the edge of the tile, pure
│   ├── values.js        # shade, best panels, sun on a facade and the headline, pure
│   ├── outlook.js       # the rest of today as the forecast expects it, pure
│   ├── config.js        # checks and changes the configuration, pure
│   ├── facades.js       # adds, changes and removes a facade or a surface through Home Assistant
│   ├── flow.js          # sends what the dialogs of Home Assistant send
│   ├── changes.js       # hears about changes made elsewhere, says what went wrong
│   ├── fresh.js         # loads an open window anew after an update
│   ├── picture.js       # draws the layout
│   ├── surfaces.js      # the same with one field per surface, for the page
│   ├── colors.js        # the colours, light and dark
│   ├── look.js          # buttons, questions, loading, errors
│   ├── chart.js         # measured, expected and unknown over the day
│   ├── icons.js         # the symbols
│   ├── day.js           # today from the recorder, position of the sun
│   ├── format.js        # numbers and times of the person who looks
│   ├── text.js          # English and German
│   ├── bright-side-page.js         # the page: tabs, addresses, the card on it
│   ├── page-today.js / page-solar.js / page-energy.js / page-weather.js / page-setup.js  # one tab each
│   ├── page-panels.js / page-shade.js / page-forecast.js  # the views of page-solar.js: Yield, Shade, Forecast
│   ├── page-paged.js    # what the views with periods share: paging, reading, the box of bars
│   ├── page-arrange.js  # the area of the setup that arranges the house
│   ├── page-history.js  # the area of the setup that fetches older days
│   ├── page-surfaces.js # the area of the setup for roofs, panels and facades
│   ├── page-inputs.js   # weather source, station, and whether the inputs deliver
│   ├── page-bars.js / page-calendar.js  # the bars, and day to year with paging
│   ├── page-advice.js   # what is suggested for the battery, in words
│   ├── page-house.js    # the house with one value per panel
│   ├── page-panel-box.js  # everything about one panel, under Shade and Yield
│   ├── page-review.js / page-periods.js / page-course.js / page-sky.js  # what the tabs show, pure
│   ├── page-energy-model.js / page-energy-setup.js  # what Energy and its area of the setup say, pure
│   └── page-parts.js / page-day.js / page-form.js / page-style.js / page-text.js  # boxes, the chart of a day, form, looks, texts
├── brand/               # icon.png, icon@2x.png
├── strings.json / translations/
└── manifest.json
tests/                   # pytest (+ HA harness) and vitest (*.test.js)
├── synthetic.py         # the invented plant every test uses
├── card_plants.js       # invented plants for the card
├── fake_dom.js          # as much of a page as the card, the editor and the tabs touch
└── README.md
package.json             # card tests only (vitest), nothing is shipped
docs/adr/                # decisions
docs/validation.md       # how good the method is, measured
```

### Looks of the card and the page

Card, pop-ups, editor and page follow the
[design of the Home Assistant extensions](https://github.com/chriguschneider/repo-standard/blob/master/docs/home-assistant-design/README.md),
shared with the sister integrations: colours, sizes, buttons, questions, states,
the order of the areas. Read it before changing anything in `frontend/`. Where
Bright Side differs, ADR-0011 and ADR-0012 say so and why. The values are in
`colors.js`, `look.js` and `chart.js`; there is no stylesheet to copy.

### Non-negotiables from the ADRs

- **Nothing about a real house**: no coordinates, addresses, entity lists,
  horizon files or recorded readings, anywhere, including issues and commit
  messages (ADR-0002). Tests use `tests/synthetic.py`.
- **Read only**: no calls to actions of other integrations, no actuators
  (ADR-0002, ADR-0013). The one exception is `weather.get_forecasts` for the
  source in ADR-0007. Controlling the battery needs an ADR of its own first,
  and there is never more than one controller.
- **`engine/` imports the standard library and itself, nothing else**; the
  manifest has no `requirements` (ADR-0002).
- **No GPL code** copied or translated (Helios, Swiss Solar Forecast)
  (ADR-0002).
- **Efficiency is never fitted together with the light**, and facades get the
  direct beam only (ADR-0003).
- **Every panel is calculated on its own**, surfaces and the plant are sums of
  panels; a surface without panel readings is calculated as one panel
  (ADR-0004).
- **Learned shading never feeds back into the light** (ADR-0004).
- **No network access without an opt-in**: the only hosts are the one in
  ADR-0006, after the user chose that source, and the one in ADR-0014, after an
  administrator agreed to that single run. A further source or host needs its
  own ADR first (ADR-0005).
- **Consumption, charge, prices and money are private** like the location: not
  in diagnostics, logs, tests or issues (ADR-0013).
- **Recalculated forecasts are marked and never count** for the hit rate or the
  cautious value (ADR-0014).
- **The card works without being arranged**, and its configuration holds only
  what differs from the automatic layout. `bright_side/layout` returns no
  location and no readings (ADR-0011).
- **A constant in the engine is measured or cited.** Changing one means
  checking it against recorded data and updating `docs/validation.md`; ask for
  a run if you have no recordings.

### Release procedure

Releases are automated via tag push (`.github/workflows/release.yml`, ADR-0001):

1. **Update version and changelog**: write the new version into every
   version-synced file; `tests/test_metadata.py` fails if one differs:

   | File | Field |
   |---|---|
   | `custom_components/bright_side/manifest.json` | `version` |
   | `custom_components/bright_side/const.py` | `VERSION` |
   | `custom_components/bright_side/frontend/bright-side-card.js` | `CARD_VERSION` |
   | `package.json` and `package-lock.json` | `version` |

   For the last row use `npm version X.Y.Z --no-git-tag-version`, which
   writes both files.
   Then rename `## [Unreleased]` to `## [vX.Y.Z] — YYYY-MM-DD`, add a
   fresh empty `## [Unreleased]` and the link definition. Commit as
   `chore(release): vX.Y.Z`.
2. **Verify**: `pytest -q tests/test_metadata.py tests/test_changelog.py`
   and `npm test`.
3. **Wait for CI on the merge commit**: the release workflow refuses a
   tag whose commit has no *finished* green CI run, and a run that is
   still in progress does not count. `gh run list --workflow ci.yml
   --commit <sha>` must show `completed` / `success` before you tag.
4. **Tag** with an **annotated** tag whose message is the release title:
   `git tag -a vX.Y.Z -m "what changed"`.
5. **Push**: `git push origin vX.Y.Z`. The workflow verifies the tag
   against the manifest, extracts the notes, packages `bright_side.zip`
   and creates the release. HACS reads it.

### Testing

- `pip install -r requirements_test.txt` once.
- **Lint**: `ruff check custom_components tests`.
- **Tests**: `pytest -q`. Metadata/changelog tests are stdlib-only;
  integration tests use `pytest-homeassistant-custom-component`
  (`hass` fixture, `enable_custom_integrations`). There is no upstream to
  mock: `tests/conftest.py` sets the states of invented sensors, computed for
  a given light by `tests/synthetic.py`.
- **Card**: `npm ci` once, then `npm test` (vitest, Node, no browser) and
  `npm run check` (syntax). What can be tested without a DOM lives in
  `layout.js`, `edge.js`, `values.js`, `outlook.js`, `config.js` and `day.js`.
  Look at the card in a browser as well, at phone width, in a light and a dark
  theme, and drag with a finger.
- **New behavior gets a test**: a config-flow field gets a flow test, a
  stored field that identifies the user gets a diagnostics assertion.

### Home Assistant pitfalls

Lessons from real integrations; several shipped with every test green.

- **`vol.Required` with an empty-string default blocks the form.** The UI
  treats `""` as "not filled in" and refuses to submit, while a test that
  calls `async_configure` with a value passes. Use `vol.Optional` for
  fields that may stay empty, or a real default; give a required field no
  default at all.
- **Open cards only see what the coordinator announces.** A dashboard card
  re-renders when the entity it watches writes a new state, and coordinator
  entities only write state when the coordinator calls its listeners. Data
  that changes outside `_async_update_data` (a forecast, a service call, a
  push message) must go through `coordinator.async_update_listeners()`
  (after setting `coordinator.data`) or `coordinator.async_set_updated_data(...)`;
  changing an attribute and waiting does nothing for an open card.
  `async_set_updated_data` also cancels the pending refresh and restarts the
  update timer, so a source that pushes more often than the interval starves
  the regular update. For frequent pushes set `data` and call
  `async_update_listeners()` instead.
- **Availability follows the data, not the last poll.** An entity is
  available when the coordinator has data it can show
  (`coordinator.data is not None`), not only when the last update
  succeeded. One failed poll must not blank every card; data that is too
  old to trust is the entity's call, made explicitly.
- **Never block the event loop.** No synchronous I/O, and no parsing of big
  CSV/JSON payloads on the loop: `await hass.async_add_executor_job(parse,
  payload)`. HA logs "Detected blocking call" and the whole UI stalls.
- **Diagnostics redact secrets and location.** Users attach the diagnostics
  file to public issues. Everything in `diagnostics.py` goes through
  `async_redact_data`; API keys, tokens, passwords, coordinates, postal
  codes, hosts and serial numbers are in `TO_REDACT`, and
  `tests/test_diagnostics.py` proves it. A new stored field that identifies
  the user is added to `TO_REDACT` in the same PR.
