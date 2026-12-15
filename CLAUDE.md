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
| `build_detailed_pdf` | Summary Report | Raised/closed share donuts; the summary tables with a **Quality %** column at the end (category table, Total row = overall; each category's zone table); then resolved QC, **L2 only** (Dec 2026): monthly trend (bars + % Correct line) and the category split |
| `build_qc_pdf` | Quality Check Status | **L2 only, unlabelled as L2** (L1 dropped Dec 2026): resolved monthly trend (bars + % Correct line, by Resolved At, all months) first, completion status, Raised/Resolved donut + category breakdown, then zone-wise resolved tables (all categories, then one per category; zones × Col T results) |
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

Shared helpers: `_qc_chart_png(kind, data, title)` renders `'donut'`, `'bar'`
(bars are always % of category, y-axis fixed 0–100) or `'trend'` (Month/MonthIdx/
Status/Count; % of month + % Correct line). Each status has a fixed colour
(`QC_STATUS_COLORS`: Correct green, Incorrect red, WIP amber…) in every chart;
before that, colours were assigned by order and Correct changed colour between
charts in the same report; `_add_total_row`;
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
- Quality % in the detailed report = % Correct of `load_qc_resolved_l2()` rows (`_quality_pct`),
  matched to the dump's categories/zones through `norm_key`. Its base (Resolved At in
  the QC sheet) differs from the table's 'Closed' (status in the dump), so a zone
  can show Closed 0 but a Quality %.
- `_correct_status_col()` matches `'correct'` **exactly** — a substring match
  would swallow `'Incorrect'`.

## Quality Check view specifics

- Quality and reason columns are found **by header** via `find_qc_columns()`
  (before/after/reason + L1/L2): Before image L1/L2 = Raised, After image L1/L2 =
  Resolved. They used to be fixed positions 17–22; the sheet lost a column and
  every read was silently shifted one to the right (Dec 2026). Missing headers
  produce an error naming them. `load_qc_resolved_l2()` uses the same helper.
- **Monthly Quality Check Trend** (between the category tables and the reasons):
  filters Raised/Resolved, L1/L2, Category, Zone (zone column found by header
  `zone`). Months are by creation date (Raised) or `Resolved At` (Resolved). It ignores the Year/Month filters
  but follows "Show as".
  A black **% Correct** line (Correct ÷ all checked that month) is layered over
  the bars: shared 0–100 axis in % mode, its own right-hand axis in count mode.
  The line carries an explicit `order` (month index): month labels sort
  alphabetically otherwise. Both PDFs carry a resolved-only version of it
  (`_qc_chart_png('trend', …)`).
- The QC sheet has thousands of **padding rows** below the data (no issue number,
  no date). `drop_empty_qc_rows()` removes them (keyed on the `Issue Number`
  header) in both the view and `load_qc_resolved_l2()`; counted as tickets
  they inflated Raised pending by ~5,000 (Dec 2026).
- **Pending QC is counted directly, never as universe − completed.** Raised
  pending = blank before-image cell. Resolved pending = `Resolved At` filled
  **and** blank after-image cell. Subtraction was wrong because tickets can
  carry a result while outside the resolved set, and because `Not evaluated` is
  neither completed nor pending. Whitespace-only QC cells count as blank.
- Section labels show the real column letter (`_qc_lbl` / `_sheet_col_letter`),
  derived from where the column was found: Q/R before L1/L2, S/T after L1/L2,
  U/V reasons.
- Filters sit on one row: display mode (% default), Year, Month (both "All" by
  default).
- **Resolved = `Status Name` (Col K) is in `RESOLVED_STATUSES`** (Resolved /
  Closed-Complied), via `qc_resolved_mask()` (Vishnu's call, 15 Dec 2026; it was
  `Resolved At` filled before, which counted ~1,200 tickets incl. Re-Open and SFA,
  vs ~815 by status). `Resolved At` (Col AQ, `find_resolved_at_col()`) still
  dates resolved tickets, and is the fallback basis if Col K is missing; then the
  after-image link. Results come from S/T for those tickets (`Not evaluated`
  excluded); pending = resolved and S/T blank. Applies to the donuts, category tables,
  reasons, trend, QC PDF and `load_qc_resolved_l2()`.
  - The "Resolved ticket status" filter (Closed / SFA / both) was removed: the team
    doesn't always update the status column. Don't reintroduce it.
  - Period filters date **raised** tickets by `Created At` and **resolved** ones
    by `Resolved At`, matching Monthly Trend Analysis.
  - Sheet dates mix `30-10-2026 07:16` and `06-11-26 03:32`; parse with
    `parse_sheet_dates()` (`format='mixed'`), or the 2-digit-year rows are lost.
- Those filters apply to the category breakdowns, **not** to the four
  donuts or the completion counts above them. The PDF prints a note saying so.
- **Zone-wise Resolved Quality Check (Col T)**, between the category tables and
  the trend: Zone filter first, then Category (options narrow to that zone),
  both "All" by default. Donut + status table + % Correct for after-image L2 on
  resolved tickets (Resolved At filled, Year/Month by resolved date), then a
  breakdown by zone (Zone = All) or by subcategory (one zone picked).
- **No reasons section (removed Dec 2026).** Reason columns U/V are free text, so
  per-reason counts were almost all 1; Vishnu will standardise them in the sheet
  first. When it comes back, remember: a reason can explain the *before*-image
  check (e.g. "Raised in wrong category" → the right category), so don't limit it
  to resolved tickets (that dropped 55 of 67 reasons, incl. all of Pothole's); use
  Col V (L2) only; group case/whitespace-insensitively.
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

- `load_qc_resolved_l2()` (detailed report) re-reads and re-derives the QC sheet independently of
  the Quality Check view, so the two could drift if detection logic changes in
  one place only.
- No tests. Verification so far has been manual: run the app, download each PDF,
  look at it.
