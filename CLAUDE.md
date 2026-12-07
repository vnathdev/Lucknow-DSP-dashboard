# Lucknow DSP Dashboard — working notes

Streamlit dashboard for Lucknow Nagar Nigam's Dispersed Sources Programme (DSP)
grievance tickets, under NCAP. Single file: `Lucknow.py`. Deployed on Streamlit
Community Cloud from this repo.

The user (Vishnu, A-PAG) runs equivalent dashboards for several other UP Nagar
Nigams, so changes here often get ported. Prefer fixes that generalise over ones
hard-coded to Lucknow's data.

## Run it

```bash
pip install -r requirements.txt
streamlit run Lucknow.py
```

`requirements.txt` must include **`reportlab`**, **`matplotlib`** and **`staticmap`** — all
are used only inside the PDF builders, so a missing one fails at download time, not
at import.

## Data sources

Three Google Sheets, read as CSV, plus one user-uploaded file.

| What | How it arrives | Constant |
|---|---|---|
| Ticket dump | User uploads .xlsx/.csv in the sidebar | — |
| Subcategory → Category map | Published CSV | `SUBCAT_MAPPING_URL` |
| Surveyor login → display name | Published CSV | `SURVEYOR_LIST_URL` |
| Quality check sheet | Published CSV (`/d/e/…/pub?…output=csv`) | `QC_SHEET_URL` |

`get_google_sheet_url()` normalises these. It passes through anything already
containing `output=csv` or `/spreadsheets/d/e/`, and converts `/edit?gid=…` links
to `/export?format=csv`. **Don't simplify it** — a publish-to-web link has the
form `/spreadsheets/d/e/2PACX…/pub`, and naive `/d/` splitting reads the sheet ID
as literally `"e"`.

### Mapping sheet gotchas (each of these cost a debugging round)

- **The subcategory sheet is Category-first.** Column A is Category, column B is
  Subcategory. The lookup must be keyed on **column B**. Keying on A silently
  sends every ticket to "Others".
- **All lookups go through `norm_key()`** — NBSP → space, collapse whitespace,
  strip, lowercase. Sheet values and export values differ in casing and spacing
  often enough that exact matching fails.
- **Surveyor logins carry a number that may not match the sheet.** Entries look
  like `Surveyor 2 Ayush Shukla`, but one reads `Surveyor Rishabh Tiwari` with no
  number. `surveyor_name_key()` strips a leading `Surveyor <n>` and a trailing
  `SURVEYOR`, reducing a login to the person. Each sheet row is indexed under
  four keys (exact login, stripped login, display name, stripped display name)
  and lookup tries exact first, then the person-name fallback. This is why a
  surveyor can be added to the sheet without a number and still map.
- **The QC sheet's subcategory column is found by content, not by header.** Every
  column is scored by what fraction of its values appear in the mapping sheet;
  the best scorer wins. Header names in that sheet aren't reliable.

## Caching — the trap worth knowing

`process_data(df, cat_map, surv_map)` takes the mappings **as arguments**. They
are loaded at the call site, not inside the function.

This is deliberate. When the function fetched the sheets internally and was
cached on `df` alone, editing a Google Sheet could never invalidate the cache —
a new surveyor added to the sheet stayed invisible indefinitely, since the
uploaded file hadn't changed. If you ever refactor the fetch back inside, you
reintroduce that bug.

All loaders carry `ttl=600`. The sidebar has a **🔄 Refresh mapping sheets**
button that clears `load_dynamic_mappings` and `process_data` and reruns.

## Dtype trap

`ClosureTimeDays` must stay float64. It's built with
`.where(df['ClosureTimeDays'] >= 0)` and the no-resolved-column branch assigns
`np.nan`. Using `.apply(lambda x: … else None)` or assigning `None` makes the
column **object** dtype, and then `Series.mean()` returns a plain Python float,
which has no `.round()` — `AttributeError: 'float' object has no attribute
'round'`. Scalar means use `round(x, 1)`; `.round(1)` is only safe on a Series.

## Views

Sidebar list in `main()`: Main Category Summary, Subcategory Drill-Down,
Zone-wise Drill-Down, Officer Leaderboard, Age-wise Pendency, Monthly Trend
Analysis, Custom Date Range Analysis, Quarterly Performance (FY), Surveyor
Performance, Summary Report, Quality Check Status, CAAQM Focus Survey.

**CAAQM Focus Survey** tags tickets within `CAAQM_RADIUS_KM` (2 km) of each
station in the CAAQM tab of the mapping sheet (`CAAQM_POINTS_URL`; columns found
by header `CAAQM` / `Lat` / `Long`). Ticket coordinates come from `Latitude` /
`Longitude` in the dump; blank, 0/0 and out-of-range values are counted as
"no usable coordinates". At 2 km only Aliganj/Kukrail overlap (3.7 km apart;
Kukrail/Gomti Nagar and Lalbagh/Talkatora overlapped at 3 km), so `tag_caaqm_tickets()` returns one row per
ticket–station pair with a `Nearest` flag; the view's toggle picks nearest-only
(default) or every station.

**Live AQI panel** (top of that view): one card per station from the aqicn.org
(WAQI) API. Each station's aqicn page link is in the CAAQM tab, column found by
content (`aqicn.org`); `waqi_target_from_link()` turns it into a feed target, and
a blank link falls back to WAQI's nearest station to the row's Lat/Long. Token is
the secret `WAQI_TOKEN` (Streamlit Cloud Secrets; locally `.streamlit/secrets.toml`,
git-ignored). Readings cache 15 min. The scale is **US EPA AQI, not India's NAQI**,
and PM values are US sub-indices, not µg/m³; the caption says so. Readings older than
3 h are flagged, older than 48 h shown as offline, and a WAQI station more than 1 km
from the sheet's coordinates is flagged. As of Dec 2026, WAQI has no live feed for
KV Aliganj: its "Central School" feed (3.2 km away) stopped on 23 Jun 2026.

Status semantics: `RESOLVED_STATUSES = ["Resolved", "Closed / Complied"]` defines
"closed" everywhere. `Submit for Approval` is **pending**, reported as its own
column but still counted inside Pending (Pending = Raised − Closed).

## The four PDF builders

All use reportlab platypus; charts are matplotlib PNGs (not Altair exports —
avoids needing a browser renderer on Streamlit Cloud).

| Function | Button lives in | Contents |
|---|---|---|
| `build_summary_pdf` | Summary Report | Category table + per-category zone tables |
| `build_detailed_pdf` | Summary Report | Raised/closed share donuts, the summary tables, resolved QC split by category |
| `build_qc_pdf` | Quality Check Status | Completion status, four distribution donuts, category breakdowns |
| `build_caaqm_pdf` | CAAQM Focus Survey | Overall + station-wise + zone-wise status, then per station a street map, a category-wise table and zone-by-zone subcategory tables (no AQI) |

The Focus Survey PDF follows the view's date range and overlap toggle but not the
drill-down filters. It's built only on **Prepare** (it downloads map tiles) and
held in `st.session_state["caaqm_pdf"]` against a filter signature; changing a
filter hides the stale download. Maps come from `render_station_map_png()`:
OSM tiles via **`staticmap`** (cached 1 h per station + ticket set, 3 stations in
parallel), falling back to a plain matplotlib plot that the caption labels if the
tiles can't be fetched. Draw the circle as a `Line`, not a filled `Polygon`:
staticmap paints polygon fills over the markers and hides them. First build takes
about 20–30 s; a cached rebuild takes about 6 s.

Shared helpers: `_qc_chart_png(kind, data, title)` renders `'donut'` or `'bar'`
(bars are always % of category, y-axis fixed 0–100); `_add_total_row`;
`_correct_status_col`; `_short_term_slice`; `_status_summary(frame, group_col, label)`
(Raised/Closed/SFA/Pending/% Closure, also used by `build_summary_tables`).

### Layout rules learned the hard way

- **Never pass both `width` and `height` to `Image()`** — reportlab stretches to
  fill, turning donuts into ovals. Both builders define a local `sized_image()`
  that reads natural dimensions and scales to fit. Use it.
- **`KeepTogether` over-reserves height.** Wrapping a whole chart+table block
  pushes the next block onto its own page even when it fits. Current pattern:
  keep label+chart together, keep the table together, as two units. For tables
  that can be long (Focus Survey zone tables), don't keep them together at all:
  put `CondPageBreak(42*mm)` before the heading and let the table split, with
  its header row repeated.
- QC bar charts cap at `151mm × 64mm`; a `CondPageBreak(125*mm)` precedes the QC
  section so its heading is never stranded at a page foot.
- Header cells are wrapped in `Paragraph` so long labels break onto two lines
  instead of spilling into the neighbouring column.
- `_correct_status_col()` matches `'correct'` **exactly** — a substring match
  would swallow `'Incorrect'`.

## Quality Check view specifics

- Column positions are fixed: 17/18 = Before image L1/L2 (Raised), 19/20 = After
  image L1/L2 (Resolved), 21/22 = Reason L1/L2.
- Resolved QC eligibility is driven by the **after-image** column (found by
  header: "after" + image/photo/img/pic), counting rows whose cell holds an
  `http` link. Pending for resolved is measured against that universe, not all
  rows.
- Filters sit on one row: display mode (% default), Year, Month (both "All" by
  default), and **Resolved ticket status** — Closed (default) / Submit for
  Approval / both. The last one exists because lumping the two together was wrong;
  don't quietly restore the combined default.
- Those filters apply to the category breakdowns and reasons, **not** to the four
  donuts or the completion counts above them. The PDF prints a note saying so.
- Resolved tables carry a `Short-term (Sanitation + Malba)` row: pooled counts
  with % Correct recomputed from the pooled totals, not an average of the two
  rates.

## Conventions

- The file uses **CRLF** line endings. Preserve them.
- CSV downloads are encoded `utf-8-sig` so Hindi ward names open correctly in
  Excel.
- Zones sort via `_natural_zone_key()` so Zone 10 follows Zone 9.
- When a lookup or a sheet read can fail, fail **loudly** — `st.warning` /
  `st.error` naming what was expected. Several bugs here were invisible because a
  silent `if len(columns) >= 2` check left an empty dict behind.

## Known rough edges

- The Quality Check view's own section labels still read `L1 (Col T)` /
  `L2 (Col U)`; the detailed report has dropped the column letters.
- `load_qc_resolved_split()` re-reads and re-derives the QC sheet independently of
  the Quality Check view, so the two could drift if detection logic changes in
  one place only.
- No tests. Verification so far has been manual: run the app, download each PDF,
  look at it.
