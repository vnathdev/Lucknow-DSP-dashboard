import streamlit as st
import pandas as pd
import numpy as np
import io
import re
from datetime import datetime
import calendar
import altair as alt

# --- MUST BE THE FIRST STREAMLIT COMMAND ---
st.set_page_config(page_title="Lucknow DSP Dashboard", layout="wide", initial_sidebar_state="collapsed")

# ==========================================
# 1. EXCEL COLUMN HEADERS & URLS
# ==========================================
COL_TICKET_ID   = "Issue Number"
COL_SUBCATEGORY = "Subcategory"
COL_STATUS      = "Status Name"
COL_CREATED     = "Created At"
COL_RESOLVED    = "Resolved At"
COL_ZONE        = "Zone Name"
COL_WARD        = "Ward Name"
COL_BEFORE_IMG  = "Before Photo Link"
COL_AFTER_IMG   = "After Photo Link"
COL_SURVEYOR    = "User Name"
COL_ASSIGNED    = "Assigned User Name"
COL_LAT         = "Latitude"
COL_LON         = "Longitude"

# --- Google Sheet URLs (Converted to CSV export links) ---
SUBCAT_MAPPING_URL = "https://docs.google.com/spreadsheets/d/1R7NnhOQNibQtAI6OnUjvg8BtZ-SZGRKcIHi0f_qRM68/export?format=csv&gid=2005007155"
SURVEYOR_LIST_URL = "https://docs.google.com/spreadsheets/d/1R7NnhOQNibQtAI6OnUjvg8BtZ-SZGRKcIHi0f_qRM68/export?format=csv&gid=1801847585"
QC_SHEET_URL = (
    "https://docs.google.com/spreadsheets/d/e/2PACX-1vRuBQ0mhHm-JkKIymtE7gRHARPGRS3B6evvAq88Qv1"
    "xRJGtBAtztWJ0EjIpSs75mW5kKattUbaHwNfV/pub?gid=940031451&single=true&output=csv"
)
# CAAQM stations: name (header 'CAAQM'), 'Lat', 'Long' - found by header, not position.
CAAQM_POINTS_URL = "https://docs.google.com/spreadsheets/d/1R7NnhOQNibQtAI6OnUjvg8BtZ-SZGRKcIHi0f_qRM68/export?format=csv&gid=1921137784"
CAAQM_RADIUS_KM = 2.0
# Live AQI per station comes from the aqicn.org (WAQI) API. Token: Streamlit secret WAQI_TOKEN.
# Each station's aqicn page link sits in the CAAQM tab (column found by content: 'aqicn.org').
# Street-map tiles for the Focus Survey PDF (OSM tile policy: identify the app, keep volume low -
# maps are cached per station + ticket set so a repeat download fetches nothing).
OSM_TILE_URL = "https://tile.openstreetmap.org/{z}/{x}/{y}.png"
OSM_TILE_HEADERS = {"User-Agent": "DSP-Dashboard-PDF/1.0 (python-staticmap)"}
WAQI_API_BASE = "https://api.waqi.info/feed/"
WAQI_CACHE_SECONDS = 900
WAQI_STALE_HOURS = 3        # older than this: shown with a warning
WAQI_OFFLINE_HOURS = 48     # older than this: treated as offline, no AQI shown
WAQI_MAX_OFFSET_KM = 1.0    # WAQI station further than this from the sheet's Lat/Long gets flagged
# US EPA AQI bands (the scale aqicn.org publishes): upper bound, label, background, text colour
US_AQI_BANDS = [
    (50, "Good", "#00E400", "#16202A"),
    (100, "Moderate", "#FFFF00", "#16202A"),
    (150, "Unhealthy for Sensitive Groups", "#FF7E00", "#16202A"),
    (200, "Unhealthy", "#FF0000", "#FFFFFF"),
    (300, "Very Unhealthy", "#8F3F97", "#FFFFFF"),
    (float('inf'), "Hazardous", "#7E0023", "#FFFFFF"),
]
WAQI_POLLUTANT_LABELS = {"pm25": "PM2.5", "pm10": "PM10", "no2": "NO₂", "so2": "SO₂",
                         "o3": "O₃", "co": "CO", "nh3": "NH₃"}

# --- Status Buckets for Lucknow ---
STATUS_COLUMNS = ["Open", "Submit for Approval", "Resolved", "Closed / Complied"]
UNRESOLVED_STATUSES = ["Open", "Submit for Approval"]
RESOLVED_STATUSES = ["Resolved", "Closed / Complied"]

# ==========================================
# HELPER FUNCTIONS & DATA LOADING
# ==========================================

def get_google_sheet_url(url):
    try:
        if "docs.google.com/spreadsheets" not in url: return None
        # Already a CSV link - either an /export link or a File > Share > Publish
        # to web link (/d/e/2PACX.../pub?...output=csv). Use it as given.
        if "/export?format=csv" in url or "output=csv" in url: return url
        if "/spreadsheets/d/e/" in url: return url
        parts = url.split('/')
        if 'd' in parts:
            d_index = parts.index('d')
            sheet_id = parts[d_index + 1]
            return f"https://docs.google.com/spreadsheets/d/{sheet_id}/export?format=csv"
        return None
    except:
        return None

@st.cache_data(ttl=600)
def load_dynamic_mappings():
    """Fetches Google Sheets for Categories and Surveyors."""
    cat_map = {}
    surv_map = {}
    
    # 1. Subcategories
    try:
        cat_df = pd.read_csv(SUBCAT_MAPPING_URL)
        if not cat_df.empty and len(cat_df.columns) >= 2:
            # Swapped iloc[:, 1] (Subcategory) as the key and iloc[:, 0] (Main Category) as the value
            cat_map = dict(zip(cat_df.iloc[:, 1].map(norm_key), cat_df.iloc[:, 0].astype(str).str.strip()))
    except Exception as e:
        st.error(f"⚠️ Could not load Subcategory Mapping Sheet. Error: {e}")

    # 2. Surveyors
    try:
        surv_df = pd.read_csv(SURVEYOR_LIST_URL)
        if not surv_df.empty and len(surv_df.columns) >= 2:
            surv_map = {}
            for raw_name, nice_name in zip(surv_df.iloc[:, 0], surv_df.iloc[:, 1]):
                nice = str(nice_name).strip()
                if not nice or nice.lower() in ('nan', 'none'):
                    continue
                # Index each row under several keys: the exact login name, the login name
                # with the 'Surveyor N' decoration stripped, and the rationalised name
                # itself - so a login that differs only in its surveyor number still maps.
                for key in (norm_key(raw_name), surveyor_name_key(raw_name),
                            norm_key(nice), surveyor_name_key(nice)):
                    if key and key not in ('nan', 'none'):
                        surv_map.setdefault(key, nice)
    except Exception as e:
        st.error(f"⚠️ Could not load Surveyor Mapping Sheet. Error: {e}")
        
    return cat_map, surv_map

def display_with_fixed_footer(df, show_closure=True):
    if df.empty:
        st.warning("⚠️ No data available to display.")
        return
    body = df.iloc[:-1]
    total = df.iloc[[-1]]
    
    config = {}
    if show_closure and '% Closure' in df.columns:
        config['% Closure'] = st.column_config.NumberColumn(format="%.1f%%")
    if 'Avg Closure Time (Days)' in df.columns:
        config['Avg Closure Time (Days)'] = st.column_config.NumberColumn(format="%.1f")
        
    st.dataframe(body, width="stretch", column_config=config)
    st.markdown("⬇️ **Grand Total**") 
    st.dataframe(total, width="stretch", column_config=config)

def norm_key(value):
    """Normalise a lookup key: NBSP -> space, collapse whitespace, strip, lowercase.
    Keeps sheet-vs-export differences in casing/spacing from breaking a mapping."""
    s = str(value).replace('\u00a0', ' ').replace('\u200b', '')
    s = re.sub(r'\s+', ' ', s).strip()
    return s.lower()


def surveyor_name_key(value):
    """Reduce a surveyor name to the person, dropping the app's login decorations:
    'Surveyor 1 Prem Prakash SURVEYOR' and 'Surveyor1 Prem Prakash' both -> 'prem prakash'.
    Used as a fallback so a login whose Surveyor NUMBER differs from the sheet still matches."""
    s = norm_key(value)
    s = re.sub(r'^surveyor\s*\d*\s*', '', s)
    s = re.sub(r'\s*surveyor$', '', s)
    return s.strip()


def _natural_zone_key(label):
    """Sort 'Zone 2' before 'Zone 10' instead of alphabetically."""
    digits = re.findall(r'\d+', str(label))
    return (int(digits[0]) if digits else 10**9, str(label))


def _format_report_date(d):
    """11 Sept 2026 - matches the printed report convention."""
    abbr = d.strftime("%b")
    if abbr == "Sep":
        abbr = "Sept"
    return f"{d.day} {abbr} {d.year}"


def _status_summary(frame, group_col, label):
    """Raised / Closed / Submit for Approval / Pending / % Closure per group_col value.
    'Closed' = StatusBucket in RESOLVED_STATUSES; Pending = Raised - Closed (includes SFA)."""
    data = frame.assign(_IsClosed=frame['StatusBucket'].isin(RESOLVED_STATUSES),
                        _IsSFA=frame['StatusBucket'] == 'Submit for Approval')
    grouped = data.groupby(group_col).agg(
        Raised=('_IsClosed', 'size'),
        Closed=('_IsClosed', 'sum'),
        SFA=('_IsSFA', 'sum')
    ).reset_index()
    grouped = grouped.rename(columns={'SFA': 'Submit for Approval'})
    grouped['Pending'] = grouped['Raised'] - grouped['Closed']
    grouped['% Closure'] = (grouped['Closed'] / grouped['Raised'] * 100).where(grouped['Raised'] > 0, 0).round(2)
    grouped = grouped.rename(columns={group_col: label})
    return grouped[[label, 'Raised', 'Closed', 'Submit for Approval', 'Pending', '% Closure']]


def build_summary_tables(df, as_of_date=None):
    """Returns (category_table, {category: zone_table}) in the printed report's shape.

    'Closed' counts tickets whose status bucket is in RESOLVED_STATUSES.
    """
    data = df.copy()
    if as_of_date is not None:
        data = data[data[COL_CREATED].dt.date <= as_of_date]

    # Pending still means everything not closed; 'Submit for Approval' is the
    # subset of that pending pile which is awaiting sign-off.
    summarise = _status_summary

    cat_table = summarise(data, 'MainCategory', 'Category')
    cat_table = cat_table.sort_values('Raised', ascending=False).reset_index(drop=True)

    zone_tables = {}
    if COL_ZONE in data.columns:
        for category in cat_table['Category']:
            # No zone table for 'Others' (stray tickets; it stays in the category table)
            if str(category).strip().lower() == 'others':
                continue
            cat_rows = data[data['MainCategory'] == category]
            zt = summarise(cat_rows, COL_ZONE, 'Zone')
            zt = zt.sort_values('Zone', key=lambda s: s.map(_natural_zone_key)).reset_index(drop=True)
            zone_tables[category] = zt

    return cat_table, zone_tables


def _add_total_row(table_df, first_col, label="Total"):
    raised = int(table_df['Raised'].sum())
    closed = int(table_df['Closed'].sum())
    sfa = int(table_df['Submit for Approval'].sum()) if 'Submit for Approval' in table_df.columns else 0
    total = {
        first_col: label,
        'Raised': raised,
        'Closed': closed,
        'Submit for Approval': sfa,
        'Pending': raised - closed,
        '% Closure': round(closed / raised * 100, 2) if raised else 0.0
    }
    return pd.concat([table_df, pd.DataFrame([total])], ignore_index=True)


def build_summary_pdf(cat_table, zone_tables, report_date, city_name="Lucknow Nagar Nigam"):
    """Renders the DSP status report to PDF bytes in the standard printed layout."""
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle

    buffer = io.BytesIO()
    doc = SimpleDocTemplate(
        buffer, pagesize=A4,
        leftMargin=18 * mm, rightMargin=18 * mm, topMargin=16 * mm, bottomMargin=16 * mm,
        title=f"{city_name} DSP Program Status"
    )
    styles = getSampleStyleSheet()
    h_city = ParagraphStyle('City', parent=styles['Title'], fontSize=18, spaceAfter=2)
    h_sub = ParagraphStyle('Sub', parent=styles['Title'], fontSize=13, spaceAfter=2)
    h_date = ParagraphStyle('DateLine', parent=styles['Normal'], fontSize=10, alignment=1, spaceAfter=10)
    h_sec = ParagraphStyle('Sec', parent=styles['Heading2'], fontSize=12, spaceBefore=10, spaceAfter=6)

    h_cell = ParagraphStyle('HCell', parent=styles['Normal'], fontName='Helvetica-Bold',
                            fontSize=8.5, leading=10, alignment=1, textColor=colors.white)

    def make_table(df_table, headers):
        # Header labels are wrapped in Paragraphs so long ones break onto a
        # second line instead of spilling over the neighbouring column.
        rows = [[Paragraph(h, h_cell) for h in headers]]
        for _, r in df_table.iterrows():
            rows.append([
                str(r.iloc[0]),
                f"{int(r['Raised']):,}",
                f"{int(r['Closed']):,}",
                f"{int(r['Submit for Approval']):,}",
                f"{int(r['Pending']):,}",
                f"{r['% Closure']:.2f}%"
            ])
        tbl = Table(rows, colWidths=[42 * mm] + [26 * mm] * 5, repeatRows=1, hAlign='LEFT')
        tbl.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#1F4E79')),
            ('TEXTCOLOR', (0, 0), (-1, 0), colors.white),
            ('VALIGN', (0, 0), (-1, 0), 'MIDDLE'),
            ('FONTNAME', (0, -1), (-1, -1), 'Helvetica-Bold'),
            ('BACKGROUND', (0, -1), (-1, -1), colors.HexColor('#DCE6F1')),
            ('FONTSIZE', (0, 0), (-1, -1), 9),
            ('ALIGN', (1, 0), (-1, -1), 'CENTER'),
            ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
            ('GRID', (0, 0), (-1, -1), 0.4, colors.HexColor('#9BA7B4')),
            ('ROWBACKGROUNDS', (0, 1), (-1, -2), [colors.white, colors.HexColor('#F4F6F8')]),
            ('TOPPADDING', (0, 0), (-1, -1), 4),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 4),
        ]))
        return tbl

    story = [
        Paragraph(city_name, h_city),
        Paragraph("DSP Program Status", h_sub),
        Paragraph(f"Date: {_format_report_date(report_date)}", h_date),
        Paragraph("Dispersed sources ticket resolution status", h_sec),
        make_table(_add_total_row(cat_table, 'Category'),
                   ['Category', 'Tickets raised', 'Tickets closed', 'Submit for approval',
                    'Tickets pending', '% closure']),
        Spacer(1, 6),
    ]

    from reportlab.platypus import KeepTogether
    for category, zt in zone_tables.items():
        block = [
            Paragraph(f"{category} Ticket status", h_sec),
            make_table(_add_total_row(zt, 'Zone'),
                       ['Zone', 'Raised', 'Closed', 'Submit for Approval', 'Pending', '% Closure']),
            Spacer(1, 6),
        ]
        story.append(KeepTogether(block))

    doc.build(story)
    buffer.seek(0)
    return buffer.getvalue()


SHORT_TERM_CATEGORIES = ['sanitation', 'malba']
SHORT_TERM_LABEL = 'Short-term (Sanitation + Malba)'


def _short_term_slice(pivot):
    """Rows of a category pivot that count as short-term tickets."""
    idx = [i for i in pivot.index if str(i).strip().lower() in SHORT_TERM_CATEGORIES]
    return pivot.loc[idx] if idx else None


QC_COLUMN_ROLES = {
    'before_l1': "Quality of Before image (L1)",
    'before_l2': "Quality of Before image (L2)",
    'after_l1':  "Quality of After image (L1)",
    'after_l2':  "Quality of After image (L2)",
    'reason_l1': "Reason (L1)",
    'reason_l2': "Reason (L2)",
}


def find_qc_columns(columns):
    """Locate the QC sheet's quality and reason columns by header, not position.

    Positions drifted once (a column was removed and every fixed index read the
    neighbouring column), so match on words: before/after + L1/L2, reason + L1/L2.
    Returns (found, missing): found maps role -> column name; missing lists the
    expected headers of roles that could not be matched.
    """
    def has_level(h, lvl):
        return re.search(rf'(^|[^a-z0-9]){lvl}([^a-z0-9]|$)', h) is not None

    found = {}
    for c in columns:
        h = str(c).strip().lower()
        for lvl in ('l1', 'l2'):
            if not has_level(h, lvl):
                continue
            if 'reason' in h:
                role = f'reason_{lvl}'
            elif 'before' in h:
                role = f'before_{lvl}'
            elif 'after' in h:
                role = f'after_{lvl}'
            else:
                continue
            found.setdefault(role, c)
    missing = [QC_COLUMN_ROLES[r] for r in QC_COLUMN_ROLES if r not in found]
    return found, missing


def drop_empty_qc_rows(qc):
    """Drop QC-sheet rows that hold no ticket.

    The sheet carries thousands of padding rows (no issue number, no date) below
    the data; counted as tickets they inflate every 'Pending QC' figure. A row is
    kept only if its issue-number column (header 'issue' + number/no/id) is
    filled; with no such column, only fully blank rows are dropped.
    Returns (frame, dropped_count).
    """
    id_col = None
    for c in qc.columns:
        h = str(c).strip().lower()
        if 'issue' in h and re.search(r'number|\bno\b|\bid\b', h):
            id_col = c
            break
    if id_col is not None:
        keep = qc[id_col].astype(str).str.strip().str.lower().ne('') & qc[id_col].notna()
    else:
        keep = ~qc.isna().all(axis=1)
    return qc[keep].reset_index(drop=True), int((~keep).sum())


def _sheet_col_letter(idx):
    """0 -> A, 25 -> Z, 26 -> AA (spreadsheet column letter)."""
    letters = ''
    idx += 1
    while idx:
        idx, rem = divmod(idx - 1, 26)
        letters = chr(65 + rem) + letters
    return letters


def parse_sheet_dates(series):
    """Day-first sheet dates in either '30-10-2026 07:16' or '06-11-26 03:32' form."""
    return pd.to_datetime(series, dayfirst=True, errors='coerce', format='mixed')


def find_status_name_col(columns):
    """The QC sheet's ticket status column (header 'Status Name', Col K)."""
    for c in columns:
        if norm_key(c) in ('status name', 'status'):
            return c
    return None


def qc_resolved_mask(qc):
    """Resolved = Status Name (Col K) in RESOLVED_STATUSES; None if no status column."""
    col = find_status_name_col(qc.columns)
    if col is None:
        return None
    resolved = {norm_key(x) for x in RESOLVED_STATUSES}
    return qc[col].astype(str).map(norm_key).isin(resolved)


def find_resolved_at_col(columns):
    """The QC sheet's 'Resolved At' column (header 'resolved' + at/date/on/time)."""
    for c in columns:
        h = str(c).strip().lower()
        if 'resolved' in h and re.search(r'\bat\b|date|\bon\b|time', h):
            return c
    return None


def _blank_cell(series):
    """True where a cell is empty or whitespace only."""
    return series.isna() | series.astype(str).str.strip().eq('')


def _correct_status_col(columns):
    """Return the status column that means a good-quality check.
    Matched exactly so 'Incorrect' is never mistaken for 'Correct'."""
    for c in columns:
        if str(c).strip().lower() == 'correct':
            return c
    return None


QC_STATUS_COLORS = {
    'correct': '#2E8B57', 'incorrect': '#D9534F', 'wip': '#F0AD4E',
    'parked for discussion': '#5B9BD5', 'raised in wrong category': '#8E6BB8',
    'not feasible': '#9E9E9E', 'ai generated': '#E377C2', 'repeat': '#8C564B',
    'not evaluated': '#BDBDBD',
}


def _qc_status_color(status, i, palette):
    """Same status, same colour in every QC chart; unknown statuses fall back to the palette."""
    return QC_STATUS_COLORS.get(str(status).strip().lower(), palette[i % len(palette)])


def _qc_chart_png(kind, data, title=""):
    """Render a QC chart to PNG bytes for embedding in the PDF.
    kind 'donut' expects a DataFrame with Status/Count; kind 'bar' expects
    Category/Status/Count and draws a stacked bar per category."""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    buf = io.BytesIO()
    palette = plt.get_cmap('tab20').colors

    if kind == 'trend':
        # data: Month (label), MonthIdx (calendar order), Status, Count.
        # Stacked bars = each status as % of the month; line = % Correct.
        pivot = data.pivot_table(index=['MonthIdx', 'Month'], columns='Status',
                                 values='Count', aggfunc='sum', fill_value=0).sort_index()
        months = [m for _, m in pivot.index]
        totals = pivot.sum(axis=1).replace(0, 1)
        pct = pivot.div(totals, axis=0) * 100
        fig, ax = plt.subplots(figsize=(7.2, 3.6), dpi=150)
        x = list(range(len(months)))
        bottom = [0] * len(months)
        for i, status in enumerate(pct.columns):
            vals = pct[status].tolist()
            ax.bar(x, vals, bottom=bottom, width=0.6, label=str(status),
                   color=_qc_status_color(status, i, palette))
            bottom = [b + v for b, v in zip(bottom, vals)]
        correct = _correct_status_col(pct.columns)
        if correct is not None:
            line = pct[correct].tolist()
            ax.plot(x, line, color='#16202A', linewidth=2, marker='o', markersize=4,
                    label='% Correct', zorder=5)
            for xi, v in zip(x, line):
                ax.annotate(f"{v:.0f}%", (xi, v), textcoords='offset points', xytext=(0, 6),
                            ha='center', fontsize=8, fontweight='bold', color='#16202A',
                            bbox=dict(boxstyle='round,pad=0.15', fc='white', ec='none', alpha=0.8))
        ax.set_xticks(x)
        ax.set_xticklabels(months)
        ax.set_ylabel('% of month', fontsize=9)
        ax.set_ylim(0, 105)
        ax.tick_params(axis='both', labelsize=8)
        ax.spines[['top', 'right']].set_visible(False)
        ax.legend(fontsize=7, frameon=False, ncol=4,
                  loc='upper center', bbox_to_anchor=(0.5, -0.1))
        if title:
            ax.set_title(title, fontsize=10, fontweight='bold')
    elif kind == 'donut':
        fig, ax = plt.subplots(figsize=(4.2, 3.4), dpi=150)
        counts = data['Count'].tolist()
        labels = [str(s) for s in data['Status'].tolist()]
        total = sum(counts)
        wedges, _ = ax.pie(counts, startangle=90, counterclock=False,
                           colors=[_qc_status_color(l, i, palette) for i, l in enumerate(labels)],
                           wedgeprops=dict(width=0.42))
        ax.set_aspect('equal')
        legend_labels = [f"{l} - {c} ({c / total * 100:.1f}%)" if total else l
                         for l, c in zip(labels, counts)]
        ax.legend(wedges, legend_labels, loc='upper center', bbox_to_anchor=(0.5, 0.02),
                  fontsize=7, frameon=False, ncol=1)
        if title:
            ax.set_title(title, fontsize=10, fontweight='bold')
    else:
        pivot = data.pivot_table(index='Category', columns='Status',
                                 values='Count', aggfunc='sum', fill_value=0)
        # Plot each category as 100%, so categories of very different sizes
        # stay comparable; the table underneath carries the absolute counts.
        totals = pivot.sum(axis=1).replace(0, 1)
        pct = pivot.div(totals, axis=0) * 100
        fig, ax = plt.subplots(figsize=(7.2, 3.6), dpi=150)
        bottom = [0] * len(pct.index)
        for i, status in enumerate(pct.columns):
            vals = pct[status].tolist()
            ax.bar(pct.index.astype(str), vals, bottom=bottom,
                   label=str(status), color=_qc_status_color(status, i, palette))
            bottom = [b + v for b, v in zip(bottom, vals)]
        ax.set_ylabel('% of category', fontsize=9)
        ax.set_ylim(0, 100)
        ax.tick_params(axis='both', labelsize=8)
        ax.spines[['top', 'right']].set_visible(False)
        ax.legend(fontsize=7, frameon=False, ncol=3,
                  loc='upper center', bbox_to_anchor=(0.5, -0.12))
        if title:
            ax.set_title(title, fontsize=10, fontweight='bold')

    fig.tight_layout()
    fig.savefig(buf, format='png', bbox_inches='tight')
    plt.close(fig)
    buf.seek(0)
    return buf


def build_qc_pdf(qc_scopes_data, report_date, city_name="Lucknow Nagar Nigam", period_label=None,
                 resolved_status_label=None, trend=None, zone_tables=None):
    """Renders the Quality Check module to PDF bytes.

    qc_scopes_data: list of dicts, each with
        title, completed, pending, counts (Status/Count df), tidy (Category/Status/Count df or None)
    trend: resolved-ticket monthly results (Month, MonthIdx, Status, Count), drawn first.
    zone_tables: {heading: DataFrame indexed by zone, one column per status}, drawn last.
    """
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.platypus import (SimpleDocTemplate, Paragraph, Spacer, Table,
                                    TableStyle, Image, KeepTogether, CondPageBreak)
    from reportlab.lib.utils import ImageReader

    def sized_image(buf, max_w, max_h):
        """Place a PNG at its natural aspect ratio inside the given box.
        Passing fixed width AND height to Image() stretches the picture, which
        turns the donuts into ovals."""
        buf.seek(0)
        img_w, img_h = ImageReader(buf).getSize()
        scale = min(max_w / img_w, max_h / img_h)
        buf.seek(0)
        return Image(buf, width=img_w * scale, height=img_h * scale)

    buffer = io.BytesIO()
    doc = SimpleDocTemplate(
        buffer, pagesize=A4,
        leftMargin=16 * mm, rightMargin=16 * mm, topMargin=15 * mm, bottomMargin=15 * mm,
        title=f"{city_name} DSP Quality Check Status"
             + (f" - {period_label}" if period_label else "")
    )
    styles = getSampleStyleSheet()
    h_city = ParagraphStyle('City', parent=styles['Title'], fontSize=18, spaceAfter=2)
    h_sub = ParagraphStyle('Sub', parent=styles['Title'], fontSize=13, spaceAfter=2)
    h_date = ParagraphStyle('DateLine', parent=styles['Normal'], fontSize=10, alignment=1, spaceAfter=10)
    h_sec = ParagraphStyle('Sec', parent=styles['Heading2'], fontSize=12, spaceBefore=8, spaceAfter=5)
    h_sub2 = ParagraphStyle('Sub2', parent=styles['Heading3'], fontSize=10, spaceBefore=6, spaceAfter=4)
    h_cell = ParagraphStyle('HCell', parent=styles['Normal'], fontName='Helvetica-Bold',
                            fontSize=8.5, leading=10, alignment=1, textColor=colors.white)

    def styled_table(rows, col_widths, total_row=False, bold_last_n=1):
        tbl = Table(rows, colWidths=col_widths, repeatRows=1, hAlign='LEFT')
        style = [
            ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#1F4E79')),
            ('TEXTCOLOR', (0, 0), (-1, 0), colors.white),
            ('FONTSIZE', (0, 0), (-1, -1), 8.5),
            ('ALIGN', (1, 0), (-1, -1), 'CENTER'),
            ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
            ('GRID', (0, 0), (-1, -1), 0.4, colors.HexColor('#9BA7B4')),
            ('ROWBACKGROUNDS', (0, 1), (-1, -1), [colors.white, colors.HexColor('#F4F6F8')]),
            ('TOPPADDING', (0, 0), (-1, -1), 3),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 3),
        ]
        if total_row:
            first_bold = len(rows) - bold_last_n
            style += [('FONTNAME', (0, first_bold), (-1, -1), 'Helvetica-Bold'),
                      ('BACKGROUND', (0, first_bold), (-1, -1), colors.HexColor('#DCE6F1'))]
        tbl.setStyle(TableStyle(style))
        return tbl

    h_period = ParagraphStyle('PeriodLine', parent=styles['Normal'], fontSize=10,
                              alignment=1, spaceAfter=2, fontName='Helvetica-Bold')
    h_note = ParagraphStyle('NoteLine', parent=styles['Normal'], fontSize=8,
                            alignment=1, spaceAfter=10, textColor=colors.HexColor('#555555'))

    story = [
        Paragraph(city_name, h_city),
        Paragraph("DSP Quality Check Status", h_sub),
        Paragraph(f"Date: {_format_report_date(report_date)}",
                  h_date if not period_label else h_period),
    ]
    if period_label:
        # A month/year filter was active in the dashboard - say so on the report.
        story.append(Paragraph(f"Period: {period_label}", h_period))
    if resolved_status_label:
        story.append(Paragraph(f"Resolved tickets counted: {resolved_status_label}", h_period))
    if period_label:
        story.append(Paragraph(
            "Category-wise and zone-wise figures reflect the period above; the monthly trend, "
            "completion status and distribution charts cover all months.", h_note))

    # Status tables have many narrow columns: a smaller header font keeps words
    # like 'Discussion' and 'Generated' whole instead of breaking mid-word.
    h_cell_sm = ParagraphStyle('HCellSm', parent=h_cell, fontSize=7.5, leading=9)

    def status_count_table(pivot, first_label, total_label="Total"):
        """pivot: index = row labels, columns = statuses. Adds Total, % Correct and a total row."""
        pivot = pivot.copy()
        pivot['Total'] = pivot.sum(axis=1)
        correct_col = _correct_status_col(pivot.columns)
        headers = [first_label] + [str(c) for c in pivot.columns]
        if correct_col is not None:
            headers.append('% Correct')
        rows = [[Paragraph(h, h_cell_sm) for h in headers]]
        def pct_cell(cor, tot):
            return f"{cor / tot * 100:.1f}%" if tot else "-"
        for idx, r in pivot.iterrows():
            row = [str(idx)] + [f"{int(v):,}" for v in r.tolist()]
            if correct_col is not None:
                row.append(pct_cell(int(r[correct_col]), int(r['Total'])))
            rows.append(row)
        tot_row = [total_label] + [f"{int(pivot[c].sum()):,}" for c in pivot.columns]
        if correct_col is not None:
            tot_row.append(pct_cell(int(pivot[correct_col].sum()), int(pivot['Total'].sum())))
        rows.append(tot_row)
        n_val = len(headers) - 1
        first_w = 26
        val_w = min(24, (178 - first_w) / max(n_val, 1))
        return styled_table(rows, [first_w * mm] + [val_w * mm] * n_val, total_row=True)

    # --- Monthly trend of resolved-ticket quality, first thing in the report ---
    if trend is not None and not trend.empty:
        story.append(Paragraph("Monthly quality check trend - resolved tickets", h_sec))
        story.append(Paragraph("Each bar is one month's checked resolved tickets, by resolved date; "
                               "the line is % Correct.", h_note))
        story.append(sized_image(_qc_chart_png('trend', trend), 168 * mm, 82 * mm))
        tr_pivot = trend.pivot_table(index=['MonthIdx', 'Month'], columns='Status',
                                     values='Count', aggfunc='sum', fill_value=0).sort_index()
        tr_pivot.index = [m for _, m in tr_pivot.index]
        tr_pivot.columns.name = None
        story.append(status_count_table(tr_pivot, 'Month', 'All months'))
        story.append(Spacer(1, 8))

    # --- Completion summary across all four scopes ---
    story.append(Paragraph("Quality check completion status", h_sec))
    rows = [[Paragraph(h, h_cell) for h in
             ['Scope', 'Completed', 'Pending', 'Total', '% Completed']]]
    for sc in qc_scopes_data:
        done, pend = int(sc['completed']), int(sc['pending'])
        tot = done + pend
        rows.append([sc['title'], f"{done:,}", f"{pend:,}", f"{tot:,}",
                     f"{(done / tot * 100) if tot else 0:.2f}%"])
    story.append(styled_table(rows, [58 * mm] + [30 * mm] * 4))
    story.append(Spacer(1, 8))

    # --- One block per scope: donut + status table, then category chart + table ---
    for sc_idx, sc in enumerate(qc_scopes_data):
        block = [Paragraph(sc['title'], h_sec)]

        counts = sc['counts']
        if counts is not None and not counts.empty and counts['Count'].sum() > 0:
            total = int(counts['Count'].sum())
            img = sized_image(_qc_chart_png('donut', counts), 78 * mm, 68 * mm)
            st_rows = [[Paragraph(h, h_cell) for h in ['Status', 'Count', '% of completed']]]
            for _, r in counts.iterrows():
                st_rows.append([str(r['Status']), f"{int(r['Count']):,}",
                                f"{r['Count'] / total * 100:.2f}%"])
            st_rows.append(['Completed', f"{total:,}", '100.00%'])
            st_rows.append(['Pending QC', f"{int(sc['pending']):,}", '-'])
            side = styled_table(st_rows, [40 * mm, 22 * mm, 26 * mm], total_row=False)
            pair = Table([[img, side]], colWidths=[82 * mm, 92 * mm], hAlign='LEFT')
            pair.setStyle(TableStyle([('VALIGN', (0, 0), (-1, -1), 'TOP'),
                                      ('LEFTPADDING', (0, 0), (-1, -1), 0)]))
            block.append(pair)
        else:
            block.append(Paragraph("No quality check data recorded for this scope.", styles['Normal']))

        story.append(KeepTogether(block))
        story.append(Spacer(1, 4))

        tidy = sc.get('tidy')
        if tidy is not None and not tidy.empty:
            cat_block = [Paragraph("By category", h_sub2),
                         sized_image(_qc_chart_png('bar', tidy), 168 * mm, 82 * mm)]
            pivot = tidy.pivot_table(index='Category', columns='Status',
                                     values='Count', aggfunc='sum', fill_value=0)
            pivot['Total'] = pivot.sum(axis=1)
            correct_col = _correct_status_col(pivot.columns)
            headers = ['Category'] + [str(c) for c in pivot.columns]
            if correct_col is not None:
                headers.append('% Correct')
            cat_rows = [[Paragraph(h, h_cell_sm) for h in headers]]
            for cat, r in pivot.iterrows():
                row = [str(cat)] + [f"{int(v):,}" for v in r.tolist()]
                if correct_col is not None:
                    tot = int(r['Total'])
                    row.append(f"{int(r[correct_col]) / tot * 100:.1f}%" if tot else "-")
                cat_rows.append(row)
            totals = ['Total'] + [f"{int(pivot[c].sum()):,}" for c in pivot.columns]
            if correct_col is not None:
                grand = int(pivot['Total'].sum())
                totals.append(f"{int(pivot[correct_col].sum()) / grand * 100:.1f}%" if grand else "-")
            cat_rows.append(totals)

            bold_rows = 1
            if str(sc['title']).lower().startswith('resolved'):
                st_slice = _short_term_slice(pivot)
                if st_slice is not None:
                    st_label = ParagraphStyle('STCell', parent=styles['Normal'], fontSize=8,
                                              leading=9.5, fontName='Helvetica-Bold')
                    st_row = [Paragraph(SHORT_TERM_LABEL, st_label)] + \
                             [f"{int(st_slice[c].sum()):,}" for c in pivot.columns]
                    if correct_col is not None:
                        st_tot = int(st_slice['Total'].sum())
                        st_row.append(
                            f"{int(st_slice[correct_col].sum()) / st_tot * 100:.1f}%" if st_tot else "-")
                    cat_rows.append(st_row)
                    bold_rows = 2

            n_val_cols = len(headers) - 1
            cat_block.append(styled_table(
                cat_rows, [28 * mm] + [min(26, 150 / max(n_val_cols, 1)) * mm] * n_val_cols,
                total_row=True, bold_last_n=bold_rows))
            story.append(KeepTogether(cat_block))

        story.append(Spacer(1, 8))

    # --- Zone-wise resolved quality, overall and per category ---
    if zone_tables:
        story.append(CondPageBreak(60 * mm))
        story.append(Paragraph("Zone-wise quality check - resolved tickets", h_sec))
        for heading, z_pivot in zone_tables.items():
            if z_pivot is None or z_pivot.empty:
                continue
            # Room for the heading and a few rows; the table itself may split
            # across pages with its header row repeated.
            story.append(CondPageBreak(42 * mm))
            story.append(Paragraph(heading, h_sub2))
            story.append(status_count_table(z_pivot, 'Zone'))
            story.append(Spacer(1, 6))

    doc.build(story)
    buffer.seek(0)
    return buffer.getvalue()

@st.cache_data(ttl=600)
def load_qc_resolved_l2(cat_map):
    """Checked resolved tickets from the QC sheet, one row each:
    Category, Zone, Status (after-image L2 result), ResDate.

    Resolved = Status Name (Col K) in RESOLVED_STATUSES, else 'Resolved At' filled;
    'Not evaluated' and blank results are left out; ticket status is not used.
    Reads the sheet directly so the detailed report doesn't depend on the
    Quality Check view having been opened. Returns None if it can't be built.
    """
    qc_url = get_google_sheet_url(QC_SHEET_URL)
    if not qc_url or not cat_map:
        return None
    qc, _ = drop_empty_qc_rows(pd.read_csv(qc_url))
    qc_cols, _ = find_qc_columns(qc.columns)
    col = qc_cols.get('after_l2')
    if col is None:
        return None

    # Subcategory column = the one whose values best match the mapping sheet
    mapping_keys = set(cat_map.keys())
    scores = [float(qc.iloc[:, i].astype(str).map(norm_key).isin(mapping_keys).mean())
              for i in range(len(qc.columns))]
    best_idx = int(max(range(len(scores)), key=lambda i: scores[i]))
    if scores[best_idx] == 0:
        return None
    categories = qc.iloc[:, best_idx].astype(str).map(norm_key).map(cat_map).fillna("Others")

    resolved_col = find_resolved_at_col(qc.columns)
    resolved = qc_resolved_mask(qc)
    if resolved is None:
        resolved = (~_blank_cell(qc[resolved_col]) if resolved_col is not None
                    else pd.Series(True, index=qc.index))
    zone_col = next((c for c in qc.columns if 'zone' in str(c).strip().lower()), None)

    evaluated = ~qc[col].astype(str).str.lower().str.contains('not evaluated', na=False)
    keep = resolved & evaluated & ~_blank_cell(qc[col])
    out = pd.DataFrame({
        'Category': categories[keep],
        'Zone': qc.loc[keep, zone_col].astype(str).str.strip() if zone_col is not None else "",
        'Status': qc.loc[keep, col].astype(str).str.strip(),
        'ResDate': (parse_sheet_dates(qc.loc[keep, resolved_col]) if resolved_col is not None
                    else pd.NaT),
    })
    return out if not out.empty else None


def _quality_pct(frame, by=None):
    """% Correct of checked resolved tickets: {group: pct} if by is given, else a scalar."""
    correct = frame['Status'].str.strip().str.lower().eq('correct')
    if by is None:
        return round(correct.mean() * 100, 1) if len(frame) else None
    keys = frame[by].map(norm_key)
    return (correct.groupby(keys).mean() * 100).round(1).to_dict()


def build_detailed_pdf(cat_table, zone_tables, report_date, city_name="Lucknow Nagar Nigam",
                       qc_resolved=None):
    """Detailed report: category share pies, the standard status tables (with a
    Quality % column when QC data is available), and the resolved quality check:
    monthly trend, then split by category. qc_resolved is load_qc_resolved_l2()'s
    frame (after-image L2 results of resolved tickets) or None."""
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.platypus import (SimpleDocTemplate, Paragraph, Spacer, Table,
                                    TableStyle, Image, KeepTogether, CondPageBreak)
    from reportlab.lib.utils import ImageReader

    buffer = io.BytesIO()
    doc = SimpleDocTemplate(
        buffer, pagesize=A4,
        leftMargin=16 * mm, rightMargin=16 * mm, topMargin=15 * mm, bottomMargin=15 * mm,
        title=f"{city_name} DSP Detailed Status Report"
    )
    styles = getSampleStyleSheet()
    h_city = ParagraphStyle('City', parent=styles['Title'], fontSize=18, spaceAfter=2)
    h_sub = ParagraphStyle('Sub', parent=styles['Title'], fontSize=13, spaceAfter=2)
    h_date = ParagraphStyle('DateLine', parent=styles['Normal'], fontSize=10, alignment=1, spaceAfter=10)
    h_sec = ParagraphStyle('Sec', parent=styles['Heading2'], fontSize=12, spaceBefore=8, spaceAfter=5)
    h_sub2 = ParagraphStyle('Sub2', parent=styles['Heading3'], fontSize=10, spaceBefore=6, spaceAfter=4)
    h_cell = ParagraphStyle('HCell', parent=styles['Normal'], fontName='Helvetica-Bold',
                            fontSize=8.5, leading=10, alignment=1, textColor=colors.white)
    h_note = ParagraphStyle('NoteLine', parent=styles['Normal'], fontSize=8, alignment=1,
                            spaceAfter=8, textColor=colors.HexColor('#555555'))

    def sized_image(buf, max_w, max_h):
        buf.seek(0)
        iw, ih = ImageReader(buf).getSize()
        scale = min(max_w / iw, max_h / ih)
        buf.seek(0)
        return Image(buf, width=iw * scale, height=ih * scale)

    def styled_table(rows, col_widths, total_row=False, bold_last_n=1):
        tbl = Table(rows, colWidths=col_widths, repeatRows=1, hAlign='LEFT')
        style = [
            ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#1F4E79')),
            ('TEXTCOLOR', (0, 0), (-1, 0), colors.white),
            ('FONTSIZE', (0, 0), (-1, -1), 8.5),
            ('ALIGN', (1, 0), (-1, -1), 'CENTER'),
            ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
            ('GRID', (0, 0), (-1, -1), 0.4, colors.HexColor('#9BA7B4')),
            ('ROWBACKGROUNDS', (0, 1), (-1, -1), [colors.white, colors.HexColor('#F4F6F8')]),
            ('TOPPADDING', (0, 0), (-1, -1), 3),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 3),
        ]
        if total_row:
            first_bold = len(rows) - bold_last_n
            style += [('FONTNAME', (0, first_bold), (-1, -1), 'Helvetica-Bold'),
                      ('BACKGROUND', (0, first_bold), (-1, -1), colors.HexColor('#DCE6F1'))]
        tbl.setStyle(TableStyle(style))
        return tbl

    def status_table(df_table, headers, quality=None, quality_total=None):
        """quality: {norm_key(row label): % Correct}; quality_total for the Total row.
        With quality given, a 'Quality %' column is added at the end."""
        if quality is not None:
            headers = headers + ['Quality %']
        rows = [[Paragraph(h, h_cell) for h in headers]]
        last = len(df_table) - 1
        for n, (_, r) in enumerate(df_table.iterrows()):
            row = [
                str(r.iloc[0]),
                f"{int(r['Raised']):,}",
                f"{int(r['Closed']):,}",
                f"{int(r['Submit for Approval']):,}",
                f"{int(r['Pending']):,}",
                f"{r['% Closure']:.2f}%"
            ]
            if quality is not None:
                q = quality_total if n == last else quality.get(norm_key(r.iloc[0]))
                row.append(f"{q:.1f}%" if q is not None else "-")
            rows.append(row)
        if quality is not None:
            return styled_table(rows, [36 * mm] + [23.6 * mm] * 6, total_row=True)
        return styled_table(rows, [42 * mm] + [26 * mm] * 5, total_row=True)

    has_qc = qc_resolved is not None and not qc_resolved.empty
    q_by_cat = _quality_pct(qc_resolved, 'Category') if has_qc else None
    q_overall = _quality_pct(qc_resolved) if has_qc else None
    quality_note = "Quality % = share of quality-checked resolved tickets whose after-image check is Correct"

    story = [
        Paragraph(city_name, h_city),
        Paragraph("DSP Program Status - Detailed Report", h_sub),
        Paragraph(f"Date: {_format_report_date(report_date)}", h_date),
    ]

    # --- 1. Category share of raised vs closed ---
    story.append(Paragraph("Category share of tickets", h_sec))
    pie_cells = []
    for value_col, caption in [('Raised', 'Share of tickets raised'),
                               ('Closed', 'Share of tickets closed')]:
        slice_df = cat_table[cat_table[value_col] > 0]
        if slice_df.empty:
            continue
        donut_src = pd.DataFrame({'Status': slice_df['Category'].tolist(),
                                  'Count': slice_df[value_col].tolist()})
        pie_cells.append(sized_image(_qc_chart_png('donut', donut_src, caption), 84 * mm, 70 * mm))
    if pie_cells:
        if len(pie_cells) == 1:
            pie_cells[0].hAlign = 'CENTER'
            story.append(pie_cells[0])
        else:
            # Centre the pair on the page, and each donut within its own half
            pair = Table([pie_cells], colWidths=[86 * mm, 86 * mm], hAlign='CENTER')
            pair.setStyle(TableStyle([
                ('VALIGN', (0, 0), (-1, -1), 'TOP'),
                ('ALIGN', (0, 0), (-1, -1), 'CENTER'),
                ('LEFTPADDING', (0, 0), (-1, -1), 0),
                ('RIGHTPADDING', (0, 0), (-1, -1), 0),
            ]))
            story.append(pair)
    story.append(Spacer(1, 6))

    # --- 2. Standard status tables ---
    story.append(Paragraph("Dispersed sources ticket resolution status", h_sec))
    if has_qc:
        story.append(Paragraph(quality_note, h_note))
    story.append(status_table(
        _add_total_row(cat_table, 'Category'),
        ['Category', 'Tickets raised', 'Tickets closed', 'Submit for approval',
         'Tickets pending', '% closure'],
        quality=q_by_cat, quality_total=q_overall))
    story.append(Spacer(1, 6))

    for category, zt in zone_tables.items():
        if has_qc:
            cat_qc = qc_resolved[qc_resolved['Category'] == category]
            q_zone = _quality_pct(cat_qc, 'Zone')
            q_zone_total = _quality_pct(cat_qc)
        else:
            q_zone, q_zone_total = None, None
        block = [Paragraph(f"{category} Ticket status", h_sec),
                 status_table(_add_total_row(zt, 'Zone'),
                              ['Zone', 'Raised', 'Closed', 'Submit for Approval',
                               'Pending', '% Closure'],
                              quality=q_zone, quality_total=q_zone_total),
                 Spacer(1, 6)]
        story.append(KeepTogether(block))

    # --- 3. Quality check of resolved tickets (after-image check) ---
    if has_qc:
        # Break first unless there is room for the heading AND the chart, so the
        # heading is never stranded at the foot of a page.
        story.append(CondPageBreak(125 * mm))
        story.append(Paragraph("Resolved ticket quality check", h_sec))
        story.append(Paragraph(quality_note, h_note))

        # Monthly trend (by resolved date), bars of results + % Correct line
        dated = qc_resolved.dropna(subset=['ResDate'])
        if not dated.empty:
            dated = dated.assign(_M=dated['ResDate'].dt.to_period('M'))
            trend = dated.groupby(['_M', 'Status']).size().reset_index(name='Count')
            months = sorted(trend['_M'].unique())
            trend['MonthIdx'] = trend['_M'].map({m: i for i, m in enumerate(months)})
            trend['Month'] = trend['_M'].dt.strftime('%b %Y')
            trend = trend.drop(columns=['_M'])
            story.append(KeepTogether([
                Paragraph("Monthly trend", h_sub2),
                sized_image(_qc_chart_png('trend', trend), 151 * mm, 70 * mm)]))
            story.append(Spacer(1, 4))

        tidy = qc_resolved.groupby(['Category', 'Status']).size().reset_index(name='Count')
        pivot = tidy.pivot_table(index='Category', columns='Status',
                                 values='Count', aggfunc='sum', fill_value=0)
        pivot['Total'] = pivot.sum(axis=1)
        correct_col = _correct_status_col(pivot.columns)
        headers = ['Category'] + [str(c) for c in pivot.columns]
        if correct_col is not None:
            headers.append('% Correct')
        h_cell_sm = ParagraphStyle('HCellSm2', parent=h_cell, fontSize=7.5, leading=9)
        rows = [[Paragraph(h, h_cell_sm) for h in headers]]
        for cat, r in pivot.iterrows():
            row = [str(cat)] + [f"{int(v):,}" for v in r.tolist()]
            if correct_col is not None:
                tot = int(r['Total'])
                row.append(f"{int(r[correct_col]) / tot * 100:.1f}%" if tot else "-")
            rows.append(row)
        totals = ['Total'] + [f"{int(pivot[c].sum()):,}" for c in pivot.columns]
        if correct_col is not None:
            grand = int(pivot['Total'].sum())
            totals.append(f"{int(pivot[correct_col].sum()) / grand * 100:.1f}%" if grand else "-")
        rows.append(totals)

        bold_rows = 1
        st_slice = _short_term_slice(pivot)
        if st_slice is not None:
            st_label = ParagraphStyle('STCell2', parent=styles['Normal'], fontSize=8,
                                      leading=9.5, fontName='Helvetica-Bold')
            st_row = [Paragraph(SHORT_TERM_LABEL, st_label)] + \
                     [f"{int(st_slice[c].sum()):,}" for c in pivot.columns]
            if correct_col is not None:
                st_tot = int(st_slice['Total'].sum())
                st_row.append(f"{int(st_slice[correct_col].sum()) / st_tot * 100:.1f}%"
                              if st_tot else "-")
            rows.append(st_row)
            bold_rows = 2

        n_val = len(headers) - 1
        # Keep the label with its chart, then let the table follow on its own -
        # wrapping the whole block reserves more height than it needs.
        story.append(KeepTogether([
            Paragraph("By category", h_sub2),
            sized_image(_qc_chart_png('bar', tidy), 151 * mm, 64 * mm)]))
        story.append(KeepTogether([
            styled_table(rows, [28 * mm] + [min(26, 150 / max(n_val, 1)) * mm] * n_val,
                         total_row=True, bold_last_n=bold_rows),
            Spacer(1, 6)]))

    doc.build(story)
    buffer.seek(0)
    return buffer.getvalue()

@st.cache_data(ttl=600)
def load_caaqm_points():
    """Read the CAAQM station sheet. Returns (points_df[Station, Lat, Lon], problem_message).
    Columns are found by header: name = 'CAAQM' (else first column), 'Lat...', 'Lon/Long/Lng...'."""
    try:
        raw = pd.read_csv(CAAQM_POINTS_URL)
    except Exception as e:
        return pd.DataFrame(columns=['Station', 'Lat', 'Lon']), f"Could not read the CAAQM station sheet: {e}"

    heads = {c: norm_key(c) for c in raw.columns}
    name_col = next((c for c, h in heads.items() if 'caaqm' in h), raw.columns[0] if len(raw.columns) else None)
    lat_col = next((c for c, h in heads.items() if h.startswith('lat')), None)
    lon_col = next((c for c, h in heads.items() if h.startswith(('lon', 'lng'))), None)
    if name_col is None or lat_col is None or lon_col is None:
        return (pd.DataFrame(columns=['Station', 'Lat', 'Lon']),
                f"CAAQM station sheet needs a name column ('CAAQM'), a 'Lat' column and a 'Long' column; "
                f"found headers: {', '.join(map(str, raw.columns))}")

    # aqicn.org link column: found by content, not header (headers in these sheets drift)
    link_hits = {c: raw[c].astype(str).str.contains('aqicn.org', case=False, regex=False).sum()
                 for c in raw.columns}
    link_col = max(link_hits, key=link_hits.get) if link_hits and max(link_hits.values()) > 0 else None

    pts = pd.DataFrame({
        'Station': raw[name_col].astype(str).str.replace(' ', ' ').str.strip(),
        'Lat': pd.to_numeric(raw[lat_col], errors='coerce'),
        'Lon': pd.to_numeric(raw[lon_col], errors='coerce'),
        'AQI_Link': (raw[link_col].fillna("").astype(str).str.strip()
                     if link_col is not None else ""),
    })
    pts = pts[~pts['Station'].str.lower().isin(['', 'nan', 'none'])]
    bad = pts[pts['Lat'].isna() | pts['Lon'].isna()]
    pts = pts.dropna(subset=['Lat', 'Lon']).reset_index(drop=True)
    msg = None
    if not bad.empty:
        msg = "Skipped CAAQM station(s) with missing/invalid coordinates: " + ", ".join(bad['Station'])
    if pts.empty:
        msg = (msg + ". " if msg else "") + "No usable CAAQM stations found in the sheet."
    return pts, msg


def embed_html(html, height):
    """Render a standalone HTML document (folium map, print script) in an iframe.
    st.iframe replaces the deprecated st.components.v1.html; older Streamlit falls back."""
    if hasattr(st, "iframe"):
        st.iframe(html, height=height)
    else:
        import streamlit.components.v1 as components
        components.html(html, height=height)


def get_waqi_token():
    """WAQI token from Streamlit secrets (WAQI_TOKEN), else the environment. None if absent."""
    import os
    try:
        tok = st.secrets.get("WAQI_TOKEN")
    except Exception:          # no secrets.toml at all
        tok = None
    tok = tok or os.environ.get("WAQI_TOKEN")
    return str(tok).strip() if tok else None


def waqi_target_from_link(link):
    """aqicn.org page link -> WAQI feed target. Handles
    https://aqicn.org/city/india/lucknow/talkatora/hi/  -> 'india/lucknow/talkatora'
    https://aqicn.org/station/@13720/                   -> '@13720'
    Returns None if the link isn't a usable aqicn link."""
    m = re.search(r'aqicn\.org/(.+)', str(link or ""), flags=re.I)
    if not m:
        return None
    parts = [p for p in m.group(1).split('?')[0].split('#')[0].split('/') if p]
    if parts and parts[0].lower() in ('city', 'station'):
        parts = parts[1:]
    # trailing language segment, e.g. /hi/, /en/, /zh-cn/
    if len(parts) > 1 and re.fullmatch(r'[a-z]{2}(-[a-z]{2,4})?', parts[-1].lower()):
        parts = parts[:-1]
    at = next((p for p in parts if p.startswith('@')), None)
    if at:
        return at
    return '/'.join(parts) if parts else None


@st.cache_data(ttl=WAQI_CACHE_SECONDS, show_spinner=False)
def fetch_waqi_feed(target, token):
    """One WAQI feed call. Returns (data_dict, error_message)."""
    import json
    import urllib.request
    import urllib.parse
    url = f"{WAQI_API_BASE}{urllib.parse.quote(target, safe='/@:;.-_')}/?token={urllib.parse.quote(token)}"
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "dsp-dashboard"}),
                                    timeout=15) as r:
            payload = json.loads(r.read().decode('utf-8'))
    except Exception as e:
        return None, f"request failed ({e})"
    if payload.get('status') != 'ok' or not isinstance(payload.get('data'), dict):
        return None, f"WAQI returned: {payload.get('data') or payload.get('status')}"
    return payload['data'], None


def us_aqi_band(aqi):
    """(label, background, text colour) for a US EPA AQI value."""
    for upper, label, bg, fg in US_AQI_BANDS:
        if aqi <= upper:
            return label, bg, fg
    return US_AQI_BANDS[-1][1:]


def _haversine_km(lat1, lon1, lat2, lon2):
    p1, p2 = np.radians(lat1), np.radians(lat2)
    a = (np.sin((p2 - p1) / 2) ** 2
         + np.cos(p1) * np.cos(p2) * np.sin(np.radians(lon2 - lon1) / 2) ** 2)
    return float(2 * 6371.0088 * np.arcsin(np.sqrt(min(max(a, 0.0), 1.0))))


def load_caaqm_aqi(points, token):
    """Latest WAQI reading per CAAQM station, one dict per sheet row (sheet order).
    Uses the row's aqicn link; falls back to WAQI's nearest station to the row's Lat/Long."""
    now = pd.Timestamp.now(tz='Asia/Kolkata')
    out = []
    for p in points.itertuples():
        rec = {'Station': p.Station, 'Link': getattr(p, 'AQI_Link', '') or '', 'AQI': None,
               'Band': None, 'Bg': '#E4E4DE', 'Fg': '#16202A', 'Dominant': None, 'PM25': None,
               'PM10': None, 'Updated': None, 'AgeHours': None, 'State': 'error', 'Notes': [],
               'WAQI_Name': None}
        target = waqi_target_from_link(rec['Link'])
        if target is None:
            target = f"geo:{p.Lat};{p.Lon}"
            rec['Notes'].append("no aqicn link in the sheet - using WAQI's nearest station")
        data, err = fetch_waqi_feed(target, token)
        if err:
            rec['Notes'].append(err)
            out.append(rec)
            continue

        city = data.get('city') or {}
        rec['WAQI_Name'] = city.get('name')
        if not rec['Link'] and city.get('url'):
            rec['Link'] = city['url']
        geo = city.get('geo') or []
        if len(geo) == 2:
            try:
                off = _haversine_km(p.Lat, p.Lon, float(geo[0]), float(geo[1]))
                if off > WAQI_MAX_OFFSET_KM:
                    rec['Notes'].append(f"WAQI station '{rec['WAQI_Name']}' is {off:.1f} km from the "
                                        f"sheet's coordinates - check the link")
            except (TypeError, ValueError):
                pass

        iso = (data.get('time') or {}).get('iso')
        try:
            ts = pd.Timestamp(iso).tz_convert('Asia/Kolkata') if iso else None
        except (ValueError, TypeError):
            ts = None
        rec['Updated'] = ts
        rec['AgeHours'] = (now - ts).total_seconds() / 3600 if ts is not None else None

        aqi = pd.to_numeric(data.get('aqi'), errors='coerce')   # '-' when the station is down
        if pd.isna(aqi) or rec['AgeHours'] is None or rec['AgeHours'] > WAQI_OFFLINE_HOURS:
            rec['State'] = 'offline'
            out.append(rec)
            continue

        rec['AQI'] = int(round(float(aqi)))
        rec['Band'], rec['Bg'], rec['Fg'] = us_aqi_band(rec['AQI'])
        dom = data.get('dominentpol')     # sic - WAQI's spelling
        rec['Dominant'] = WAQI_POLLUTANT_LABELS.get(dom, dom.upper() if dom else None)
        iaqi = data.get('iaqi') or {}
        rec['PM25'] = (iaqi.get('pm25') or {}).get('v')
        rec['PM10'] = (iaqi.get('pm10') or {}).get('v')
        rec['State'] = 'stale' if rec['AgeHours'] > WAQI_STALE_HOURS else 'live'
        out.append(rec)
    return out


def _fmt_age(hours):
    if hours is None:
        return ""
    if hours < 1:
        return f"{max(int(hours * 60), 0)} min ago"
    if hours < 48:
        return f"{int(hours)} h ago"
    return f"{int(hours // 24)} days ago"


def render_caaqm_aqi_panel(points):
    """Card per CAAQM station with the latest aqicn.org reading."""
    from html import escape
    hc1, hc2 = st.columns([5, 1])
    hc1.markdown("##### 🌫️ Live AQI at CAAQM Stations")
    if hc2.button("🔄 Refresh AQI", key="caaqm_aqi_refresh", width="stretch"):
        fetch_waqi_feed.clear()
        st.rerun()

    token = get_waqi_token()
    if not token:
        st.warning("⚠️ Live AQI is off: no WAQI token found. Add `WAQI_TOKEN = \"...\"` to the app's "
                   "Secrets (Streamlit Cloud → Manage app → Settings → Secrets) or to "
                   "`.streamlit/secrets.toml` locally.")
        return {}

    with st.spinner("Fetching live AQI from aqicn.org..."):
        recs = load_caaqm_aqi(points, token)

    cards = []
    for r in recs:
        name = escape(r['Station'])
        link = (f'<a href="{escape(r["Link"])}" target="_blank" style="color:inherit;opacity:.8">'
                f'aqicn.org ↗</a>') if r['Link'] else ""
        when = (f"{r['Updated'].strftime('%d %b, %H:%M')} ({_fmt_age(r['AgeHours'])})"
                if r['Updated'] is not None else "no timestamp")
        one_line = "white-space:nowrap;overflow:hidden;text-overflow:ellipsis"
        if r['State'] in ('live', 'stale'):
            stale = ('<span style="font-size:12px;font-weight:600;margin-left:10px">⚠️ Reading is old</span>'
                     if r['State'] == 'stale' else "")
            headline = f'<span style="font-size:34px;font-weight:700">{r["AQI"]}</span>{stale}'
            band = escape(r["Band"])
            detail = " | ".join(x for x in [
                f"Main pollutant: {escape(r['Dominant'])}" if r['Dominant'] else "",
                f"PM2.5 {r['PM25']:g}" if isinstance(r['PM25'], (int, float)) else "",
                f"PM10 {r['PM10']:g}" if isinstance(r['PM10'], (int, float)) else ""] if x)
        elif r['State'] == 'offline':
            headline = '<span style="font-size:26px;font-weight:700">Offline</span>'
            band, detail = "No current reading on aqicn.org", ""
        else:
            headline = '<span style="font-size:26px;font-weight:700">Unavailable</span>'
            band, detail = "Could not fetch a reading", ""
        # Fixed height + fixed-height rows so every card is the same size whatever its state
        cards.append(
            f'<div style="background:{r["Bg"]};color:{r["Fg"]};border-radius:8px;padding:12px 14px;'
            f'height:168px;box-sizing:border-box;display:flex;flex-direction:column;'
            f'border:1px solid rgba(0,0,0,.12)">'
            f'<div style="font-size:13px;font-weight:600;line-height:17px;height:34px;overflow:hidden">{name}</div>'
            f'<div style="height:42px;display:flex;align-items:center;{one_line}">{headline}</div>'
            f'<div style="font-weight:600;height:20px;{one_line}">{band}</div>'
            f'<div style="font-size:12.5px;height:19px;{one_line}">{detail}</div>'
            f'<div style="font-size:11.5px;margin-top:auto;opacity:.85;{one_line}">{escape(when)} · {link}</div>'
            f'</div>')

    for i in range(0, len(cards), 3):
        cols = st.columns(3)
        for col, card in zip(cols, cards[i:i + 3]):
            col.markdown(card, unsafe_allow_html=True)
        st.markdown("<div style='height:8px'></div>", unsafe_allow_html=True)

    st.caption("AQI on the **US EPA scale** as published by aqicn.org (underlying data: CPCB). "
               "It reads higher than CPCB's National AQI for the same air, so don't compare it "
               "with CPCB/SAMEER bulletins. PM values are US-scale sub-indices, not µg/m³. "
               f"Cached for {WAQI_CACHE_SECONDS // 60} minutes.")
    for r in recs:
        for note in r['Notes']:
            st.warning(f"⚠️ {r['Station']}: {note}")
        if r['State'] == 'offline' and r['Updated'] is not None:
            st.warning(f"⚠️ {r['Station']}: aqicn.org has no current reading - last reported "
                       f"{r['Updated'].strftime('%d %b %Y, %H:%M')}.")
    return {r['Station']: r for r in recs}


def tag_caaqm_tickets(df, points, radius_km=CAAQM_RADIUS_KM):
    """Return one row per (ticket, station) pair where the ticket lies within radius_km of the
    station, with columns CAAQM_Station, Distance_km, Nearest (True for the closest station).
    Also returns the count of tickets that have no usable coordinates."""
    lat = pd.to_numeric(df[COL_LAT], errors='coerce')
    lon = pd.to_numeric(df[COL_LON], errors='coerce')
    # 0/0 or out-of-range values are app placeholders, not real locations
    valid = lat.between(-90, 90) & lon.between(-180, 180) & ~((lat == 0) & (lon == 0))
    no_coords = int((~valid).sum())

    base = df[valid]
    lat_r = np.radians(lat[valid].to_numpy(dtype=float))[:, None]
    lon_r = np.radians(lon[valid].to_numpy(dtype=float))[:, None]
    plat = np.radians(points['Lat'].to_numpy(dtype=float))[None, :]
    plon = np.radians(points['Lon'].to_numpy(dtype=float))[None, :]
    # Haversine great-circle distance, km
    a = (np.sin((plat - lat_r) / 2) ** 2
         + np.cos(lat_r) * np.cos(plat) * np.sin((plon - lon_r) / 2) ** 2)
    dist = 2 * 6371.0088 * np.arcsin(np.sqrt(np.clip(a, 0, 1)))

    rows, cols = np.nonzero(dist <= radius_km)
    if len(rows) == 0:
        empty = base.iloc[0:0].copy()
        empty['CAAQM_Station'] = pd.Series(dtype=object)
        empty['Distance_km'] = pd.Series(dtype=float)
        empty['Nearest'] = pd.Series(dtype=bool)
        return empty, no_coords

    out = base.iloc[rows].copy()
    out['CAAQM_Station'] = points['Station'].to_numpy()[cols]
    out['Distance_km'] = dist[rows, cols].round(2)
    out['Nearest'] = cols == dist[rows].argmin(axis=1)
    return out, no_coords


CAAQM_STATUS_COLOURS = {
    "Open": "#D7263D",
    "Submit for Approval": "#F29E00",
    "Resolved": "#2E9E5B",
    "Closed / Complied": "#1B6B3A",
}


def build_caaqm_map_html(tickets, points, selected_station="All Stations", radius_km=CAAQM_RADIUS_KM,
                         aqi_by_station=None):
    """OpenStreetMap (folium) map: station markers + radius circles, tickets as dots coloured
    by status, one toggleable layer per status. Returns standalone HTML."""
    import folium
    from html import escape

    show_pts = points if selected_station == "All Stations" else points[points['Station'] == selected_station]
    centre = [show_pts['Lat'].mean(), show_pts['Lon'].mean()]
    fmap = folium.Map(location=centre, zoom_start=14 if len(show_pts) == 1 else 12,
                      tiles="OpenStreetMap", control_scale=True)

    for p in show_pts.itertuples():
        folium.Circle([p.Lat, p.Lon], radius=radius_km * 1000, color="#1F4E79", weight=2,
                      fill=True, fill_opacity=0.05, tooltip=f"{p.Station} ({radius_km:g} km)").add_to(fmap)
        tip = escape(p.Station)
        rec = (aqi_by_station or {}).get(p.Station)
        if rec and rec.get('AQI') is not None:
            tip += f" - AQI {rec['AQI']} ({escape(rec['Band'])}, US scale)"
        elif rec and rec.get('State') == 'offline':
            tip += " - AQI offline"
        folium.Marker([p.Lat, p.Lon], tooltip=tip,
                      icon=folium.Icon(color="darkblue", icon="cloud")).add_to(fmap)

    lat = pd.to_numeric(tickets[COL_LAT], errors='coerce')
    lon = pd.to_numeric(tickets[COL_LON], errors='coerce')
    def cell(row, col):
        v = row.get(col, "")
        return "" if pd.isna(v) else escape(str(v))

    for status, colour in CAAQM_STATUS_COLOURS.items():
        sub = tickets[tickets['StatusBucket'] == status]
        if sub.empty:
            continue
        layer = folium.FeatureGroup(name=f"{status} ({len(sub):,})")
        for idx, row in sub.iterrows():
            created = row.get(COL_CREATED)
            created_s = created.strftime('%d %b %Y') if pd.notna(created) else ""
            popup = (f"<b>{cell(row, COL_TICKET_ID)}</b><br>{cell(row, 'Subcategory_Clean')}<br>"
                     f"Status: {escape(status)}<br>Raised: {created_s}<br>"
                     f"{cell(row, COL_WARD)} · {cell(row, COL_ZONE)}<br>"
                     f"{cell(row, 'CAAQM_Station')} - {cell(row, 'Distance_km')} km")
            folium.CircleMarker([lat[idx], lon[idx]], radius=5, color=colour, weight=1,
                                fill=True, fill_color=colour, fill_opacity=0.8,
                                popup=folium.Popup(popup, max_width=280)).add_to(layer)
        layer.add_to(fmap)
    folium.LayerControl(collapsed=False).add_to(fmap)
    return fmap.get_root().render()


def _circle_ring(lat, lon, radius_km, steps=96):
    """(lon, lat) points approximating a circle of radius_km around a point."""
    dlat = radius_km / 110.574
    dlon = radius_km / (111.320 * np.cos(np.radians(lat)))
    t = np.linspace(0, 2 * np.pi, steps + 1)
    return list(zip(lon + dlon * np.cos(t), lat + dlat * np.sin(t)))


@st.cache_data(ttl=3600, show_spinner=False)
def render_station_map_png(lat, lon, radius_km, ticket_pts):
    """Static map of one CAAQM circle with tickets as status-coloured dots.
    ticket_pts: tuple of (lat, lon, status). Returns (png_bytes, used_street_map).
    Street map (OSM tiles via staticmap) when reachable, else a plain matplotlib plot."""
    # Draw resolved first so open tickets sit on top
    order = {s: i for i, s in enumerate(["Closed / Complied", "Resolved", "Submit for Approval", "Open"])}
    pts = sorted(ticket_pts, key=lambda p: order.get(p[2], -1))
    ring = _circle_ring(lat, lon, radius_km)
    try:
        from staticmap import StaticMap, Line, CircleMarker
        # 600x560 keeps zoom 14 with the whole 2 km circle (~500 px across) and a small margin
        smap = StaticMap(600, 560, padding_x=12, padding_y=12, url_template=OSM_TILE_URL,
                         headers=OSM_TILE_HEADERS, tile_request_timeout=15)
        # Circle as a line, not a filled polygon: staticmap paints polygon fills over markers
        smap.add_line(Line(ring, "#1F4E79", 4))
        for plat, plon, status in pts:
            smap.add_marker(CircleMarker((plon, plat), "#FFFFFF", 11))
            smap.add_marker(CircleMarker((plon, plat), CAAQM_STATUS_COLOURS.get(status, "#555555"), 8))
        smap.add_marker(CircleMarker((lon, lat), "#FFFFFF", 22))
        smap.add_marker(CircleMarker((lon, lat), "#1F4E79", 16))
        img = smap.render()
        out = io.BytesIO()
        img.save(out, format="PNG")
        return out.getvalue(), True
    except Exception:
        pass

    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    fig, ax = plt.subplots(figsize=(5.4, 5.0), dpi=150)
    rx, ry = zip(*ring)
    ax.plot(rx, ry, color="#1F4E79", lw=2)
    for status in order:
        sel = [p for p in pts if p[2] == status]
        if sel:
            ax.scatter([p[1] for p in sel], [p[0] for p in sel], s=18,
                       color=CAAQM_STATUS_COLOURS.get(status, "#555555"), edgecolors="white", linewidths=0.6)
    ax.scatter([lon], [lat], s=120, color="#1F4E79", edgecolors="white", linewidths=1.5, zorder=5)
    ax.set_aspect(1 / np.cos(np.radians(lat)))
    ax.grid(True, color="#DDDDDD", lw=0.5)
    ax.tick_params(labelsize=7)
    fig.tight_layout()
    out = io.BytesIO()
    fig.savefig(out, format="png")
    plt.close(fig)
    return out.getvalue(), False


def build_caaqm_pdf(in_df, points, period_label, overlap_mode, no_coords, unique_tickets,
                    radius_km=CAAQM_RADIUS_KM, city_name="Lucknow Nagar Nigam", report_date=None):
    """CAAQM Focus Survey report: overall status, then per station a map and
    zone-by-zone subcategory status tables. in_df is the tagged ticket-station table
    as shown on screen (nearest-only or every-station)."""
    from concurrent.futures import ThreadPoolExecutor
    from html import escape
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.platypus import (SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle,
                                    Image, KeepTogether, PageBreak, CondPageBreak)
    from reportlab.lib.utils import ImageReader

    report_date = report_date or datetime.now().date()
    buffer = io.BytesIO()
    doc = SimpleDocTemplate(
        buffer, pagesize=A4,
        leftMargin=16 * mm, rightMargin=16 * mm, topMargin=15 * mm, bottomMargin=16 * mm,
        title=f"{city_name} CAAQM Focus Survey Report"
    )
    styles = getSampleStyleSheet()
    h_city = ParagraphStyle('City', parent=styles['Title'], fontSize=18, spaceAfter=2)
    h_sub = ParagraphStyle('Sub', parent=styles['Title'], fontSize=13, spaceAfter=2)
    h_date = ParagraphStyle('DateLine', parent=styles['Normal'], fontSize=10, alignment=1, spaceAfter=4)
    h_note = ParagraphStyle('NoteLine', parent=styles['Normal'], fontSize=8.5, alignment=1,
                            spaceAfter=8, textColor=colors.HexColor('#555555'), leading=11)
    h_sec = ParagraphStyle('Sec', parent=styles['Heading2'], fontSize=12, spaceBefore=8, spaceAfter=5)
    h_station = ParagraphStyle('Station', parent=styles['Heading1'], fontSize=15, spaceAfter=3,
                               textColor=colors.HexColor('#1F4E79'))
    h_zone = ParagraphStyle('Zone', parent=styles['Heading3'], fontSize=10.5, spaceBefore=8, spaceAfter=3)
    h_line = ParagraphStyle('Line', parent=styles['Normal'], fontSize=9.5, spaceAfter=6, leading=13)
    h_cap = ParagraphStyle('Cap', parent=styles['Normal'], fontSize=8, alignment=1, spaceBefore=3,
                           spaceAfter=6, textColor=colors.HexColor('#444444'))
    h_cell = ParagraphStyle('HCell', parent=styles['Normal'], fontName='Helvetica-Bold',
                            fontSize=8.5, leading=10, alignment=1, textColor=colors.white)
    b_cell = ParagraphStyle('BCell', parent=styles['Normal'], fontSize=8.5, leading=10)
    b_cell_bold = ParagraphStyle('BCellB', parent=b_cell, fontName='Helvetica-Bold')

    def sized_image(png, max_w, max_h):
        buf = io.BytesIO(png)
        iw, ih = ImageReader(buf).getSize()
        scale = min(max_w / iw, max_h / ih)
        buf.seek(0)
        img = Image(buf, width=iw * scale, height=ih * scale)
        img.hAlign = 'CENTER'
        return img

    def status_table(df_table, first_header, extra_avg=None):
        """df_table: _status_summary output with a total row last. extra_avg: list of
        avg-closure strings (same length as rows) to add as a final column."""
        headers = [first_header, 'Raised', 'Closed', 'Submit for Approval', 'Pending', '% Closure']
        if extra_avg is not None:
            headers.append('Avg closure (days)')
        rows = [[Paragraph(h, h_cell) for h in headers]]
        last = len(df_table) - 1
        for i, (_, r) in enumerate(df_table.iterrows()):
            row = [Paragraph(escape(str(r.iloc[0])), b_cell_bold if i == last else b_cell),
                   f"{int(r['Raised']):,}", f"{int(r['Closed']):,}",
                   f"{int(r['Submit for Approval']):,}", f"{int(r['Pending']):,}",
                   f"{r['% Closure']:.1f}%"]
            if extra_avg is not None:
                row.append(extra_avg[i])
            rows.append(row)
        n_val = len(headers) - 1
        first_w = 178 - 19 * n_val
        tbl = Table(rows, colWidths=[first_w * mm] + [19 * mm] * n_val, repeatRows=1, hAlign='LEFT')
        tbl.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#1F4E79')),
            ('FONTSIZE', (0, 0), (-1, -1), 8.5),
            ('ALIGN', (1, 1), (-1, -1), 'CENTER'),
            ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
            ('GRID', (0, 0), (-1, -1), 0.4, colors.HexColor('#9BA7B4')),
            ('ROWBACKGROUNDS', (0, 1), (-1, -2), [colors.white, colors.HexColor('#F4F6F8')]),
            ('FONTNAME', (0, -1), (-1, -1), 'Helvetica-Bold'),
            ('BACKGROUND', (0, -1), (-1, -1), colors.HexColor('#DCE6F1')),
            ('TOPPADDING', (0, 0), (-1, -1), 3),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 3),
        ]))
        return tbl

    def avg_days(frame):
        if 'ClosureTimeDays' not in frame.columns:
            return "-"
        v = frame['ClosureTimeDays'].mean()
        return f"{round(float(v), 1)}" if pd.notna(v) else "-"

    def totals_line(frame):
        t = _add_total_row(_status_summary(frame.assign(_all='x'), '_all', 'x'), 'x').iloc[-1]
        return (f"<b>Raised</b> {int(t['Raised']):,} &nbsp;·&nbsp; <b>Closed</b> {int(t['Closed']):,} "
                f"&nbsp;·&nbsp; <b>Submit for Approval</b> {int(t['Submit for Approval']):,} "
                f"&nbsp;·&nbsp; <b>Pending</b> {int(t['Pending']):,} "
                f"&nbsp;·&nbsp; <b>% Closure</b> {t['% Closure']:.1f}%")

    zone_col = COL_ZONE if COL_ZONE in in_df.columns else None
    data = in_df.copy()
    if zone_col:
        data[zone_col] = data[zone_col].fillna("").astype(str).str.strip().replace({"": "Zone not given",
                                                                                    "nan": "Zone not given"})
    stations = points['Station'].tolist()

    # --- Maps: fetch all stations in parallel (each is ~15 tiles; cached afterwards) ---
    def map_for(station):
        p = points[points['Station'] == station].iloc[0]
        sub_df = data[data['CAAQM_Station'] == station]
        tp = tuple(zip(pd.to_numeric(sub_df[COL_LAT], errors='coerce').round(6),
                       pd.to_numeric(sub_df[COL_LON], errors='coerce').round(6),
                       sub_df['StatusBucket'].astype(str)))
        return render_station_map_png(float(p['Lat']), float(p['Lon']), float(radius_km), tp)

    with ThreadPoolExecutor(max_workers=3) as pool:
        maps = dict(zip(stations, pool.map(map_for, stations)))

    # --- Cover: overall status ---
    overlap_note = ("Tickets inside two circles are counted once, at the nearest station."
                    if overlap_mode != "Every station" else
                    "Tickets inside two circles are counted under each station, so station rows "
                    "can add up to more than the unique-ticket total.")
    story = [
        Paragraph(city_name, h_city),
        Paragraph("CAAQM Focus Survey Report", h_sub),
        Paragraph(f"Tickets raised {escape(period_label)} &nbsp;·&nbsp; Report date: "
                  f"{_format_report_date(report_date)}", h_date),
        Paragraph(f"Covers DSP tickets located within {radius_km:g} km of each CAAQM station. "
                  f"{overlap_note}"
                  + (f" {no_coords:,} ticket(s) in the period had no usable coordinates and are not included."
                     if no_coords else ""), h_note),
        Paragraph("Overall status", h_sec),
    ]

    uniq = data[~data.index.duplicated()]
    story.append(Paragraph(totals_line(uniq) + f"<br/><b>Avg closure</b> {avg_days(uniq)} days"
                           + (f" &nbsp;·&nbsp; <font color='#555555'>Unique tickets inside any circle: "
                              f"{unique_tickets:,}</font>" if overlap_mode == "Every station" else ""),
                           h_line))

    st_tbl = _status_summary(data, 'CAAQM_Station', 'Station').set_index('Station').reindex(stations)
    st_tbl = st_tbl.fillna(0).reset_index().rename(columns={'index': 'Station'})
    st_tbl['% Closure'] = (st_tbl['Closed'] / st_tbl['Raised'] * 100).where(st_tbl['Raised'] > 0, 0)
    st_tbl = _add_total_row(st_tbl, 'Station', 'All stations')
    avgs = [avg_days(data[data['CAAQM_Station'] == s]) for s in stations] + [avg_days(data)]
    story.append(Paragraph("Station-wise status", h_sec))
    story.append(status_table(st_tbl, 'CAAQM Station', extra_avg=avgs))
    if overlap_mode == "Every station" and data.index.duplicated().any():
        story.append(Paragraph("The All stations row counts a ticket once per circle it falls in.", h_cap))

    if zone_col:
        story.append(Spacer(1, 6))
        story.append(Paragraph("Zone-wise status (all stations)", h_sec))
        zt = _status_summary(uniq, zone_col, 'Zone')
        zt = zt.sort_values('Zone', key=lambda s: s.map(_natural_zone_key)).reset_index(drop=True)
        story.append(status_table(_add_total_row(zt, 'Zone'), 'Zone'))

    legend = " &nbsp; ".join(f"<font color='{c}'>●</font> {escape(s)}" for s, c in CAAQM_STATUS_COLOURS.items())

    # --- One section per station ---
    for n, station in enumerate(stations, 1):
        sdf = data[data['CAAQM_Station'] == station]
        story.append(PageBreak())
        story.append(Paragraph(f"{n}. {escape(station)}", h_station))
        if sdf.empty:
            story.append(Paragraph(f"No tickets within {radius_km:g} km of this station in this period.", h_line))
        else:
            story.append(Paragraph(totals_line(sdf) + f" &nbsp;·&nbsp; <b>Avg closure</b> {avg_days(sdf)} days",
                                   h_line))

        png, street = maps[station]
        story.append(KeepTogether([
            sized_image(png, 84 * mm, 71 * mm),
            Paragraph(f"<font color='#1F4E79'>●</font> CAAQM station &nbsp; {legend}<br/>"
                      f"Circle: {radius_km:g} km radius. "
                      + ("Map data © OpenStreetMap contributors." if street else
                         "Street map unavailable when this report was generated - plain plot shown."),
                      h_cap)]))

        if sdf.empty:
            continue

        # Category-wise status for the station, ahead of the zone breakdown
        cat_tbl = _status_summary(sdf, 'MainCategory', 'Category')
        cat_tbl = cat_tbl.sort_values('Raised', ascending=False).reset_index(drop=True)
        story.append(CondPageBreak(45 * mm))
        story.append(Paragraph("Category-wise status", h_sec))
        story.append(status_table(_add_total_row(cat_tbl, 'Category', 'Station total'), 'Category'))
        story.append(CondPageBreak(60 * mm))
        story.append(Paragraph("Zone-wise status by subcategory", h_sec))

        if not zone_col:
            story.append(Paragraph("Zone column missing from the data - subcategory status for the whole station:",
                                   h_line))
            groups = [("All zones", sdf)]
        else:
            zones = sorted(sdf[zone_col].unique(), key=_natural_zone_key)
            groups = [(z, sdf[sdf[zone_col] == z]) for z in zones]
        for zone, zdf in groups:
            tbl = _status_summary(zdf, 'Subcategory_Clean', 'Subcategory')
            tbl = tbl.sort_values('Raised', ascending=False).reset_index(drop=True)
            closed = int(zdf['StatusBucket'].isin(RESOLVED_STATUSES).sum())
            heading = (f"{escape(str(zone))} &nbsp;<font size=9 color='#555555'>- {len(zdf):,} ticket(s), "
                       f"{closed / len(zdf) * 100:.1f}% closed</font>")
            # Start a zone only with room for its heading + a few rows; the table itself may
            # split across pages (header row repeats). KeepTogether here left half-empty pages.
            story.append(CondPageBreak(42 * mm))
            story.append(Paragraph(heading, h_zone))
            story.append(status_table(_add_total_row(tbl, 'Subcategory', f"{zone} total"), 'Subcategory'))

    def footer(canvas, doc_):
        canvas.saveState()
        canvas.setFont('Helvetica', 7.5)
        canvas.setFillColor(colors.HexColor('#777777'))
        canvas.drawString(16 * mm, 9 * mm, f"{city_name} - CAAQM Focus Survey - {period_label}")
        canvas.drawRightString(A4[0] - 16 * mm, 9 * mm, f"Page {doc_.page}")
        canvas.restoreState()

    doc.build(story, onFirstPage=footer, onLaterPages=footer)
    buffer.seek(0)
    return buffer.getvalue()


@st.cache_data(ttl=600)
def process_data(df, cat_map, surv_map):
    """The mappings are passed IN (not fetched inside) so that they form part of the
    cache key - otherwise editing a Google Sheet never invalidates the cached result
    for an already-uploaded file."""
    df = df.copy()
    df.columns = df.columns.str.strip()
    
    missing_cols = [col for col in [COL_SUBCATEGORY, COL_STATUS, COL_CREATED] if col not in df.columns]
    if missing_cols:
        st.error(f"❌ Missing critical columns in data: {', '.join(missing_cols)}")
        st.stop()
        
    # Clean and map categories (matched on normalised keys)
    df['Subcategory_Clean'] = df[COL_SUBCATEGORY].astype(str).str.strip()
    df['MainCategory'] = df[COL_SUBCATEGORY].map(norm_key).map(cat_map).fillna("Others")
    
    # Map Surveyors (Apply rationalized names, mark others as "IGNORED")
    if COL_SURVEYOR in df.columns:
        df['Raw_Surveyor'] = df[COL_SURVEYOR].astype(str).str.strip()
        exact_hit = df[COL_SURVEYOR].map(norm_key).map(surv_map)
        name_hit = df[COL_SURVEYOR].map(surveyor_name_key).map(surv_map)
        df['Rationalised_Surveyor'] = exact_hit.fillna(name_hit).fillna("IGNORED")
        
    # Status Buckets
    def get_bucket(status_name):
        s = str(status_name).strip()
        if "Closed / Complied" in s: return "Closed / Complied"
        elif "Submit for Approval" in s: return "Submit for Approval"
        elif "Resolved" in s: return "Resolved"
        elif "Open" in s: return "Open"
        return "Open"
    df['StatusBucket'] = df[COL_STATUS].apply(get_bucket)
    
    # Dates
    df[COL_CREATED] = pd.to_datetime(df[COL_CREATED], dayfirst=True, errors='coerce')
    if COL_RESOLVED in df.columns:
        df[COL_RESOLVED] = pd.to_datetime(df[COL_RESOLVED], dayfirst=True, errors='coerce')
        df['ClosureTimeDays'] = (df[COL_RESOLVED] - df[COL_CREATED]).dt.days
        df['ClosureTimeDays'] = df['ClosureTimeDays'].apply(lambda x: x if pd.notna(x) and x >= 0 else None)
    else:
        df['ClosureTimeDays'] = None
        
    now = datetime.now()
    df['AgeDays'] = (now - df[COL_CREATED]).dt.days
    
    def get_age_bucket(row):
        if row['StatusBucket'] in RESOLVED_STATUSES: return "Closed"
        days = row['AgeDays']
        if pd.isna(days): return "Unknown"
        if days < 30: return "< 1 Month"
        elif 30 <= days <= 180: return "1-6 Months"
        elif 180 < days <= 365: return "6-12 Months"
        else: return "> 1 Year"
    df['AgeBucket'] = df.apply(get_age_bucket, axis=1)
    
    return df

def generate_pivot_summary(df, group_col, label_suffix="Total", show_avg_time=False):
    if df.empty: return pd.DataFrame()
    summary = df.groupby([group_col, 'StatusBucket']).size().unstack(fill_value=0)
    
    for col in STATUS_COLUMNS:
        if col not in summary.columns: summary[col] = 0
            
    summary = summary[STATUS_COLUMNS] 
    summary['Unresolved Total'] = summary[UNRESOLVED_STATUSES].sum(axis=1)
    summary['Resolved Total'] = summary[RESOLVED_STATUSES].sum(axis=1)
    summary['Grand Total'] = summary['Unresolved Total'] + summary['Resolved Total']
    summary['% Closure'] = summary.apply(lambda r: (r['Resolved Total'] / r['Grand Total'] * 100) if r['Grand Total'] > 0 else 0, axis=1).round(1)
    
    if show_avg_time and 'ClosureTimeDays' in df.columns:
        avg_val = df['ClosureTimeDays'].mean()
        summary['Avg Closure Time (Days)'] = df.groupby(group_col)['ClosureTimeDays'].mean().round(1)

    total_row_data = {col: summary[col].sum() for col in STATUS_COLUMNS + ['Unresolved Total', 'Resolved Total', 'Grand Total']}
    total_row_data['% Closure'] = (total_row_data['Resolved Total'] / total_row_data['Grand Total'] * 100) if total_row_data['Grand Total'] > 0 else 0
    
    if show_avg_time and 'ClosureTimeDays' in df.columns:
        avg_overall = df['ClosureTimeDays'].mean()
        total_row_data['Avg Closure Time (Days)'] = round(avg_overall, 1) if pd.notna(avg_overall) else None
    
    total_row = pd.DataFrame([total_row_data], index=[f'**{label_suffix}**'])
    
    cols_order = STATUS_COLUMNS + ['Unresolved Total', 'Grand Total', '% Closure']
    if show_avg_time and 'ClosureTimeDays' in df.columns: cols_order.append('Avg Closure Time (Days)')
        
    return pd.concat([summary, total_row])[cols_order]

def generate_aging_summary(df, group_col):
    if 'AgeBucket' not in df.columns or df.empty: return pd.DataFrame()
    summary = df.groupby([group_col, 'AgeBucket']).size().unstack(fill_value=0)
    cols = ['< 1 Month', '1-6 Months', '6-12 Months', '> 1 Year']
    for c in cols:
        if c not in summary.columns: summary[c] = 0
    summary = summary[cols]
    summary['Total Unresolved'] = summary.sum(axis=1)
    return summary.sort_values('Total Unresolved', ascending=False)

# ==========================================
# MAIN APP
# ==========================================

def main():
    st.title("📊 Lucknow DSP Dashboard")
    
    # --- PDF EXPORT ---
    c_title, c_btn = st.columns([5, 1])
    with c_title:
        st.markdown("Select a view from the sidebar (👈) to explore the data.")
    with c_btn:
        if st.button("🖨️ Export PDF", width="stretch", type="primary"):
            embed_html("<script>window.parent.print();</script>", height=1)
            
    st.markdown("---")
    
    st.sidebar.header("📂 Data Source")
    uploaded_file = st.sidebar.file_uploader("Upload Data (XLSX)", type=['xlsx', 'xls', 'csv'])

    st.sidebar.markdown("---")
    st.sidebar.header("🧭 Navigation")
    
    if 'current_view' not in st.session_state:
        st.session_state.current_view = "Main Category Summary"
    
    views = [
        "Main Category Summary",
        "Subcategory Drill-Down",
        "Zone-wise Drill-Down",
        "Officer Leaderboard", 
        "Age-wise Pendency",
        "Monthly Trend Analysis",
        "Custom Date Range Analysis",
        "Quarterly Performance (FY)",
        "Surveyor Performance",
        "Summary Report",
        "Quality Check Status",
        "CAAQM Focus Survey"
    ]
    
    for view in views:
        btn_type = "primary" if st.session_state.current_view == view else "secondary"
        if st.sidebar.button(view, width="stretch", type=btn_type):
            st.session_state.current_view = view
            st.rerun()

    st.sidebar.markdown("---")
    if st.sidebar.button("🔄 Refresh mapping sheets", width="stretch",
                         help="Re-reads the Category and Surveyor sheets immediately instead of "
                              "waiting for the 10-minute cache to expire."):
        load_dynamic_mappings.clear()
        load_caaqm_points.clear()
        process_data.clear()
        st.rerun()

    # ==========================================
    # VIEWS THAT DO NOT REQUIRE DATA DUMP
    # ==========================================
    if st.session_state.current_view == "Quality Check Status":
        st.subheader("✅ Quality Check Status")
        st.caption("Overview of L1 and L2 quality checks for Raised and Resolved tickets directly from the QC Sheet.")
        
        qc_url = get_google_sheet_url(QC_SHEET_URL)
        
        if not qc_url or "PASTE_YOUR" in qc_url:
            st.warning("⚠️ Please paste a valid Quality Check Google Sheet URL into the `QC_SHEET_URL` variable at the top of the code.")
        else:
            try:
                # Load the QC data, without the sheet's padding rows (no issue number)
                qc_df, qc_padding_rows = drop_empty_qc_rows(pd.read_csv(qc_url))
                if qc_padding_rows:
                    st.caption(f"{len(qc_df):,} tickets in the QC sheet "
                               f"({qc_padding_rows:,} rows with no issue number ignored).")

                # Find the quality / reason columns by header (positions have drifted before)
                qc_cols, qc_missing = find_qc_columns(qc_df.columns)
                if not qc_missing:
                    r_l1_col = qc_cols['before_l1']
                    r_l2_col = qc_cols['before_l2']
                    res_l1_col = qc_cols['after_l1']
                    res_l2_col = qc_cols['after_l2']
                    res_l1_rsn = qc_cols['reason_l1']
                    res_l2_rsn = qc_cols['reason_l2']

                    def _qc_lbl(text, col):
                        """'L1 (Col Q)' - letter taken from where the column really is."""
                        return f"{text} (Col {_sheet_col_letter(list(qc_df.columns).index(col))})"

                    # A whitespace-only QC cell means "not checked yet", not a status
                    for _qc_col in (r_l1_col, r_l2_col, res_l1_col, res_l2_col):
                        qc_df[_qc_col] = qc_df[_qc_col].mask(_blank_cell(qc_df[_qc_col]))

                    # --- PRE-COMPUTE ALL COUNTS ---
                    r_l1_counts = qc_df[r_l1_col].value_counts().reset_index()
                    r_l1_counts.columns = ['Status', 'Count']
                    r_l1_counts['Level'] = _qc_lbl('L1', r_l1_col)
                    
                    r_l2_counts = qc_df[r_l2_col].value_counts().reset_index()
                    r_l2_counts.columns = ['Status', 'Count']
                    r_l2_counts['Level'] = _qc_lbl('L2', r_l2_col)
                    
                    # --- WHICH TICKETS ARE RESOLVED ---
                    # Resolved = Status Name (Col K) is Resolved / Closed-Complied (Vishnu's
                    # call, Dec 2026). 'Resolved At' still dates them, and is the fallback
                    # basis if the status column is missing.
                    qc_resolved_col = find_resolved_at_col(qc_df.columns)
                    resolved_mask = qc_resolved_mask(qc_df)
                    if qc_resolved_col is not None:
                        if resolved_mask is None:
                            resolved_mask = ~_blank_cell(qc_df[qc_resolved_col])
                            st.warning("⚠️ No 'Status Name' column found in the QC sheet, so "
                                       "resolved tickets are those with 'Resolved At' filled.")
                        qc_df['_ResDate'] = parse_sheet_dates(qc_df[qc_resolved_col])
                    else:
                        qc_df['_ResDate'] = pd.NaT

                    # Fallback only: no 'Resolved At' column -> tickets with an after-image link.
                    # The quality-check columns themselves mention "after image", so skip them.
                    qc_role_cols = set(qc_cols.values())
                    after_img_idx = None
                    for i, c in enumerate(qc_df.columns):
                        h = str(c).strip().lower()
                        if c in qc_role_cols or 'quality' in h:
                            continue
                        if 'after' in h and ('image' in h or 'photo' in h or 'img' in h or 'pic' in h):
                            after_img_idx = i
                            break
                    if after_img_idx is None:
                        for i, c in enumerate(qc_df.columns):
                            if c not in qc_role_cols and 'after' in str(c).strip().lower():
                                after_img_idx = i
                                break

                    if resolved_mask is not None:
                        pass
                    elif after_img_idx is not None:
                        after_vals = qc_df.iloc[:, after_img_idx].astype(str).str.strip()
                        resolved_mask = after_vals.str.contains('http', case=False, na=False)
                        st.warning("⚠️ No 'Resolved At' column found in the QC sheet, so resolved "
                                   "tickets are taken to be those with an after-image link.")
                    else:
                        resolved_mask = pd.Series(True, index=qc_df.index)
                        st.warning("⚠️ No 'Resolved At' or 'after image' column found in the QC sheet, "
                                   "so every row is treated as resolved.")
                    qc_df['_IsResolved'] = resolved_mask

                    # Resolved results: resolved tickets only, 'Not evaluated' left out
                    def _resolved_counts(col, lvl):
                        keep = resolved_mask & ~qc_df[col].astype(str).str.lower().str.contains(
                            'not evaluated', na=False)
                        out = qc_df.loc[keep, col].value_counts().reset_index()
                        out.columns = ['Status', 'Count']
                        out['Level'] = _qc_lbl(lvl, col)
                        return out

                    res_l1_counts = _resolved_counts(res_l1_col, 'L1')
                    res_l2_counts = _resolved_counts(res_l2_col, 'L2')

                    # Pending = tickets that are due a check and have no result yet:
                    # raised -> every ticket with a blank before-image cell;
                    # resolved -> tickets with 'Resolved At' filled and a blank after-image cell.
                    pending_raised_l1 = int(qc_df[r_l1_col].isna().sum())
                    pending_raised_l2 = int(qc_df[r_l2_col].isna().sum())
                    pending_res_l1 = int((resolved_mask & qc_df[res_l1_col].isna()).sum())
                    pending_res_l2 = int((resolved_mask & qc_df[res_l2_col].isna()).sum())

                    # --- 1. INDIVIDUAL DISTRIBUTION PIE CHARTS ---
                    st.markdown("### 📊 Overall L1 vs L2 Distribution")
                    
                    chart_configs = [
                        ("Raised Tickets (L1)", r_l1_counts, pending_raised_l1),
                        ("Raised Tickets (L2)", r_l2_counts, pending_raised_l2),
                        ("Resolved Tickets (L1)", res_l1_counts, pending_res_l1),
                        ("Resolved Tickets (L2)", res_l2_counts, pending_res_l2)
                    ]
                    qc_scopes_data = []
                    
                    pie_cols = st.columns(4)
                    
                    for idx, (title, df_c, pending_val) in enumerate(chart_configs):
                        with pie_cols[idx]:
                            st.markdown(f"<p style='text-align: center; font-weight: bold;'>{title}</p>", unsafe_allow_html=True)
                            if not df_c.empty and df_c['Count'].sum() > 0:
                                total_val = df_c['Count'].sum()
                                plot_df = df_c.copy()
                                plot_df['%'] = (plot_df['Count'] / total_val * 100).round(1)
                                
                                pie = alt.Chart(plot_df).mark_arc(innerRadius=40).encode(
                                    theta=alt.Theta(field="Count", type="quantitative"),
                                    color=alt.Color(
                                        field="Status", 
                                        type="nominal", 
                                        legend=alt.Legend(
                                            orient="bottom", 
                                            title=None,
                                            labelFontSize=10, 
                                            symbolSize=60,
                                            labelLimit=0
                                        )
                                    ),
                                    tooltip=['Status', 'Count', '%']
                                ).properties(height=320)
                                
                                st.altair_chart(pie, width="stretch")
                                st.markdown(
                                    f"<p style='text-align: center; font-weight: bold; margin-top: -15px;'>"
                                    f"Completed: {total_val:,}</p>"
                                    f"<p style='text-align: center; color: #d08700; margin-top: -12px;'>"
                                    f"Pending QC: {pending_val:,}</p>",
                                    unsafe_allow_html=True
                                )
                                qc_scopes_data.append({'title': title, 'counts': df_c[['Status', 'Count']].copy(),
                                                       'completed': int(total_val), 'pending': pending_val,
                                                       'tidy': None})
                            else:
                                st.info("No data available.")
                                qc_scopes_data.append({'title': title, 'counts': None,
                                                       'completed': 0, 'pending': int(pending_val),
                                                       'tidy': None})
                        
                    st.markdown("---")
                    
                    # --- 4. CATEGORY-WISE QC DISTRIBUTION ---
                    try:
                        st.markdown("### 📂 Category-wise Quality Check Distribution")

                        # The Subcategory -> Category mapping sheet is the source of truth.
                        # Instead of trusting the QC sheet's own headers, score EVERY column
                        # against the mapping sheet's subcategory list and take the best match.
                        qc_cat_map, _ = load_dynamic_mappings()
                        if not qc_cat_map:
                            st.warning("⚠️ The Subcategory mapping sheet is empty or could not be read, "
                                       "so categories cannot be derived.")
                            raise ValueError("Subcategory mapping sheet unavailable")

                        mapping_keys = set(qc_cat_map.keys())
                        col_scores = []
                        for i in range(len(qc_df.columns)):
                            vals = qc_df.iloc[:, i].astype(str).map(norm_key)
                            col_scores.append(float(vals.isin(mapping_keys).mean()) if len(vals) else 0.0)

                        qc_cat_idx = int(max(range(len(col_scores)), key=lambda i: col_scores[i]))
                        qc_cat_col = qc_df.columns[qc_cat_idx]
                        if col_scores[qc_cat_idx] == 0:
                            st.warning("⚠️ No column in the QC sheet matches the subcategory list in the "
                                       "mapping sheet. Check that the QC sheet spells subcategories the same "
                                       "way the mapping sheet does.")

                        qc_cat = qc_df.copy()
                        raw_cat = qc_cat.iloc[:, qc_cat_idx].astype(str).str.strip()
                        rolled_up = raw_cat.map(norm_key).map(qc_cat_map)
                        match_rate = float(rolled_up.notna().mean()) if len(rolled_up) else 0.0

                        # Always roll up through the mapping sheet; anything it doesn't cover is 'Others'.
                        qc_cat['QC Category'] = rolled_up.fillna("Others")
                        st.caption(f"Categories derived from '{qc_cat_col}' via the Subcategory mapping sheet "
                                   f"({match_rate:.0%} of rows matched; the rest are counted as Others).")

                        def _not_evaluated_mask(frame, col):
                            return ~frame[col].astype(str).str.lower().str.contains('not evaluated', na=False)

                        # --- Display mode + month/year filter ---
                        qc_ticket_date = None
                        for c in qc_df.columns:
                            if 'created' in str(c).strip().lower():
                                qc_ticket_date = c
                                break
                        if qc_ticket_date is None:
                            for c in qc_df.columns:
                                if 'date' in str(c).strip().lower():
                                    qc_ticket_date = c
                                    break

                        if qc_ticket_date is not None:
                            qc_cat['_QCDate'] = parse_sheet_dates(qc_cat[qc_ticket_date])
                        else:
                            qc_cat['_QCDate'] = pd.NaT

                        fc1, fc2, fc3 = st.columns([2, 1, 1])
                        with fc1:
                            qc_display_mode = st.radio(
                                "Show as", ["% within category", "Ticket counts"],
                                horizontal=True, key="qc_cat_mode"
                            )
                        # Raised tickets are dated by creation, resolved ones by 'Resolved At'
                        qc_all_dates = pd.concat([qc_cat['_QCDate'],
                                                  qc_cat.loc[qc_cat['_IsResolved'], '_ResDate']]).dropna()
                        qc_years = sorted(qc_all_dates.dt.year.unique().tolist(), reverse=True)
                        with fc2:
                            qc_year_pick = st.selectbox("Year", ["All"] + [int(y) for y in qc_years],
                                                        key="qc_filter_year")
                        with fc3:
                            if qc_year_pick == "All":
                                month_pool = sorted(qc_all_dates.dt.month.unique().tolist())
                            else:
                                month_pool = sorted(qc_all_dates[qc_all_dates.dt.year == qc_year_pick]
                                                    .dt.month.unique().tolist())
                            qc_month_pick = st.selectbox(
                                "Month", ["All"] + [int(m) for m in month_pool],
                                format_func=lambda m: "All" if m == "All" else calendar.month_name[int(m)],
                                key="qc_filter_month"
                            )

                        # Resolved QC scope = Status Name (Col K) Resolved / Closed-Complied;
                        # results come from the after-image QC columns.
                        status_name_col = find_status_name_col(qc_df.columns)
                        if status_name_col is not None:
                            date_note = (f"dated by '{qc_resolved_col}'" if qc_resolved_col is not None
                                         else "undated")
                            st.caption(f"Resolved = '{status_name_col}' (Col "
                                       f"{_sheet_col_letter(list(qc_df.columns).index(status_name_col))}) is "
                                       f"{' or '.join(RESOLVED_STATUSES)}: "
                                       f"{int(resolved_mask.sum()):,} tickets, {date_note}. "
                                       f"Results from {_qc_lbl('L1', res_l1_col)} and "
                                       f"{_qc_lbl('L2', res_l2_col)}; 'Not evaluated' is left out. "
                                       "Raised tickets are dated by creation.")

                        normalise = qc_display_mode.startswith("%")

                        # The monthly trend spans every month, so keep a copy before the
                        # Year/Month filter narrows qc_cat.
                        qc_cat_all = qc_cat.copy()

                        def _in_period(frame, date_col):
                            if qc_year_pick != "All":
                                frame = frame[frame[date_col].dt.year == qc_year_pick]
                            if qc_month_pick != "All":
                                frame = frame[frame[date_col].dt.month == qc_month_pick]
                            return frame

                        qc_cat = _in_period(qc_cat_all, '_QCDate')                       # raised
                        qc_cat_res = _in_period(qc_cat_all[qc_cat_all['_IsResolved']], '_ResDate').copy()

                        if qc_year_pick == "All" and qc_month_pick == "All":
                            st.caption(f"Showing all {len(qc_cat):,} raised and "
                                       f"{len(qc_cat_res):,} resolved tickets.")
                        else:
                            period_label = " ".join(
                                ([calendar.month_name[int(qc_month_pick)]] if qc_month_pick != "All" else [])
                                + ([str(qc_year_pick)] if qc_year_pick != "All" else [])
                            )
                            st.caption(f"Filtered to {period_label} - {len(qc_cat):,} ticket(s) raised, "
                                       f"{len(qc_cat_res):,} resolved. "
                                       "The distribution charts above cover all months.")

                        if qc_cat.empty and qc_cat_res.empty:
                            st.info("No tickets in the selected period.")

                        qc_scopes = {
                            "Raised": [(_qc_lbl('L1', r_l1_col), qc_cat, r_l1_col), (_qc_lbl('L2', r_l2_col), qc_cat, r_l2_col)],
                            "Resolved": [
                                (_qc_lbl('L1', res_l1_col),
                                 qc_cat_res[_not_evaluated_mask(qc_cat_res, res_l1_col)], res_l1_col),
                                (_qc_lbl('L2', res_l2_col),
                                 qc_cat_res[_not_evaluated_mask(qc_cat_res, res_l2_col)], res_l2_col),
                            ],
                        }

                        for scope_name, levels in qc_scopes.items():
                            heading = f"#### {'🚨' if scope_name == 'Raised' else '🏁'} {scope_name} Tickets by Category"
                            st.markdown(heading)
                            lvl_cols = st.columns(2)
                            for lvl_idx, (lvl_label, frame, status_col) in enumerate(levels):
                                with lvl_cols[lvl_idx]:
                                    st.markdown(f"**{lvl_label}**")
                                    tidy = (
                                        frame.dropna(subset=[status_col])
                                             .groupby(['QC Category', status_col])
                                             .size().reset_index(name='Count')
                                             .rename(columns={status_col: 'Status', 'QC Category': 'Category'})
                                    )
                                    tidy = tidy[tidy['Count'] > 0]
                                    # Hand the same frame to the PDF builder; the loop runs in the
                                    # same order as qc_scopes_data (Raised L1, L2, Resolved L1, L2).
                                    pdf_slot = (0 if scope_name == 'Raised' else 2) + lvl_idx
                                    if pdf_slot < len(qc_scopes_data):
                                        qc_scopes_data[pdf_slot]['tidy'] = tidy.copy()
                                    if tidy.empty:
                                        st.info("No data available.")
                                        continue

                                    tidy['Share %'] = (
                                        tidy['Count'] / tidy.groupby('Category')['Count'].transform('sum') * 100
                                    ).round(1)

                                    y_field = alt.Y('Share %:Q', title='% of category', stack='zero') if normalise \
                                        else alt.Y('Count:Q', title='Tickets', stack='zero')

                                    bar = alt.Chart(tidy).mark_bar().encode(
                                        x=alt.X('Category:N', title=None, axis=alt.Axis(labelAngle=0, labelLimit=0)),
                                        y=y_field,
                                        color=alt.Color('Status:N', legend=alt.Legend(
                                            orient='bottom', title=None, labelFontSize=10, labelLimit=0)),
                                        tooltip=['Category', 'Status', 'Count', 'Share %']
                                    ).properties(
                                        height=340,
                                        # leave room for y-axis numbers on the left and the
                                        # wrapped legend underneath, so neither gets clipped
                                        padding={'left': 28, 'right': 16, 'top': 10, 'bottom': 16},
                                        autosize=alt.AutoSizeParams(type='fit', contains='padding')
                                    ).configure_legend(
                                        labelLimit=0, columns=3, symbolSize=70, labelFontSize=11,
                                        orient='bottom', direction='horizontal'
                                    ).configure_axis(labelLimit=0)
                                    st.altair_chart(bar, width="stretch")

                                    pivot = tidy.pivot_table(index='Category', columns='Status',
                                                             values='Count', aggfunc='sum', fill_value=0)
                                    pivot['Total'] = pivot.sum(axis=1)
                                    correct_col = _correct_status_col(pivot.columns)
                                    if correct_col is not None:
                                        pivot['% Correct'] = (
                                            pivot[correct_col] / pivot['Total'].replace(0, pd.NA) * 100
                                        ).astype(float).round(1)

                                    # Sanitation + Malba are the short-term tickets; show their
                                    # combined quality under the resolved tables.
                                    if scope_name == 'Resolved':
                                        st_slice = _short_term_slice(pivot)
                                        if st_slice is not None:
                                            st_total = int(st_slice['Total'].sum())
                                            combined = {c: int(st_slice[c].sum())
                                                        for c in pivot.columns if c != '% Correct'}
                                            if correct_col is not None:
                                                combined['% Correct'] = round(
                                                    int(st_slice[correct_col].sum()) / st_total * 100, 1
                                                ) if st_total else None
                                            pivot = pd.concat(
                                                [pivot, pd.DataFrame([combined], index=[SHORT_TERM_LABEL])]
                                            )
                                    st.dataframe(
                                        pivot, width="stretch",
                                        column_config={"% Correct": st.column_config.NumberColumn(format="%.1f%%")}
                                    )


                        qc_zone_col = next((c for c in qc_df.columns
                                            if 'zone' in str(c).strip().lower()), None)

                        # --- Zone-wise resolved L2 quality (after-image L2 column) ---
                        st.markdown("---")
                        st.markdown(f"### 🗺️ Zone-wise Resolved Quality Check - "
                                    f"{_qc_lbl('L2', res_l2_col)}")
                        if qc_zone_col is None:
                            st.warning("⚠️ No zone column found in the QC sheet (a header containing "
                                       "'Zone'), so the zone-wise view is unavailable.")
                        else:
                            zw_base = qc_cat_res.copy()          # Resolved At filled, selected period
                            zw_base['_Zone'] = zw_base[qc_zone_col].astype(str).str.strip() \
                                .replace({'': 'Zone not given', 'nan': 'Zone not given'})
                            zw_zones = sorted(zw_base['_Zone'].unique(), key=_natural_zone_key)
                            zc1, zc2 = st.columns(2)
                            with zc1:
                                zw_zone = st.selectbox("Zone", ["All"] + zw_zones, key="qc_zw_zone")
                            zw_scope = zw_base if zw_zone == "All" else zw_base[zw_base['_Zone'] == zw_zone]
                            with zc2:
                                zw_cat = st.selectbox("Category",
                                                      ["All"] + sorted(zw_scope['QC Category'].unique()),
                                                      key="qc_zw_cat")
                            if zw_cat != "All":
                                zw_scope = zw_scope[zw_scope['QC Category'] == zw_cat]

                            zw_pending = int(zw_scope[res_l2_col].isna().sum())
                            zw_checked = zw_scope[zw_scope[res_l2_col].notna()
                                                  & _not_evaluated_mask(zw_scope, res_l2_col)]
                            st.caption(f"{'All zones' if zw_zone == 'All' else zw_zone}, "
                                       f"{'all categories' if zw_cat == 'All' else zw_cat}: "
                                       f"{len(zw_scope):,} resolved ticket(s), {len(zw_checked):,} checked, "
                                       f"{zw_pending:,} pending QC. Resolved = '{qc_resolved_col}' filled; "
                                       "follows the Year/Month filters (by resolved date). "
                                       "'Not evaluated' is left out.")

                            if zw_checked.empty:
                                st.info("No checked resolved tickets for this zone and category.")
                            else:
                                zw_counts = zw_checked[res_l2_col].astype(str).str.strip() \
                                    .value_counts().rename_axis('Status').reset_index(name='Count')
                                zw_counts['%'] = (zw_counts['Count'] / zw_counts['Count'].sum() * 100).round(1)

                                zp1, zp2 = st.columns([3, 2])
                                with zp1:
                                    zw_pie = alt.Chart(zw_counts).mark_arc(innerRadius=55).encode(
                                        theta=alt.Theta('Count:Q'),
                                        color=alt.Color('Status:N', legend=alt.Legend(
                                            orient='bottom', title=None, labelFontSize=11,
                                            labelLimit=0, columns=3)),
                                        tooltip=['Status', 'Count', alt.Tooltip('%:Q', format='.1f')]
                                    ).properties(height=330)
                                    st.altair_chart(zw_pie, width="stretch")
                                with zp2:
                                    st.dataframe(zw_counts, width="stretch", hide_index=True,
                                                 column_config={"%": st.column_config.NumberColumn(format="%.1f%%")})
                                    zw_correct = _correct_status_col(zw_counts['Status'])
                                    if zw_correct is not None:
                                        n_cor = int(zw_counts.loc[zw_counts['Status'] == zw_correct, 'Count'].sum())
                                        st.metric("% Correct", f"{n_cor / int(zw_counts['Count'].sum()) * 100:.1f}%")

                                # Breakdown: every zone when Zone = All, else the zone's subcategories
                                zw_rows, zw_row_label = (('_Zone', 'Zone') if zw_zone == "All"
                                                         else ('QC Subcategory_', 'Subcategory'))
                                if zw_rows == 'QC Subcategory_':
                                    zw_checked = zw_checked.assign(
                                        **{'QC Subcategory_': raw_cat.reindex(zw_checked.index)})
                                zw_pivot = zw_checked.pivot_table(index=zw_rows, columns=res_l2_col,
                                                                  aggfunc='size', fill_value=0)
                                if zw_rows == '_Zone':
                                    zw_pivot = zw_pivot.loc[sorted(zw_pivot.index, key=_natural_zone_key)]
                                zw_pivot.index.name = zw_row_label
                                zw_pivot.columns.name = None
                                zw_pivot['Total'] = zw_pivot.sum(axis=1)
                                zw_pc = _correct_status_col(zw_pivot.columns)
                                if zw_pc is not None:
                                    zw_pivot['% Correct'] = (zw_pivot[zw_pc] / zw_pivot['Total'] * 100).round(1)
                                st.markdown(f"**{zw_row_label}-wise breakdown**")
                                st.dataframe(zw_pivot, width="stretch",
                                             column_config={"% Correct": st.column_config.NumberColumn(format="%.1f%%")})

                        # --- Monthly trend ---
                        st.markdown("---")
                        st.markdown("### 📈 Monthly Quality Check Trend")
                        tc1, tc2, tc3, tc4 = st.columns([1.3, 1, 1.4, 1.2])
                        with tc1:
                            trend_scope = st.radio("Tickets", ["Raised", "Resolved"],
                                                   horizontal=True, key="qc_trend_scope")
                        with tc2:
                            trend_level = st.radio("Level", ["L1", "L2"],
                                                   horizontal=True, key="qc_trend_level")
                        with tc3:
                            trend_cat = st.selectbox(
                                "Category", ["All"] + sorted(qc_cat_all['QC Category'].unique()),
                                key="qc_trend_cat")
                        with tc4:
                            zone_opts = []
                            if qc_zone_col is not None:
                                zone_vals = qc_cat_all[qc_zone_col].dropna().astype(str).str.strip()
                                zone_opts = sorted({z for z in zone_vals if z and z.lower() != 'nan'},
                                                   key=_natural_zone_key)
                            trend_zone = st.selectbox("Zone", ["All"] + zone_opts, key="qc_trend_zone",
                                                      disabled=qc_zone_col is None)
                        if qc_zone_col is None:
                            st.warning("⚠️ No zone column found in the QC sheet (a header containing "
                                       "'Zone'), so the trend cannot be filtered by zone.")

                        trend_col = {
                            ('Raised', 'L1'): r_l1_col, ('Raised', 'L2'): r_l2_col,
                            ('Resolved', 'L1'): res_l1_col, ('Resolved', 'L2'): res_l2_col,
                        }[(trend_scope, trend_level)]

                        tf = qc_cat_all
                        if trend_cat != "All":
                            tf = tf[tf['QC Category'] == trend_cat]
                        if trend_zone != "All" and qc_zone_col is not None:
                            tf = tf[tf[qc_zone_col].astype(str).str.strip() == trend_zone]
                        if trend_scope == 'Resolved':
                            tf = tf[tf['_IsResolved'] & _not_evaluated_mask(tf, trend_col)]
                        trend_date = '_ResDate' if trend_scope == 'Resolved' else '_QCDate'
                        t_status = tf[trend_col].astype(str).str.strip()
                        tf = tf.assign(_Status=t_status)[tf[trend_col].notna() & (t_status != '')]
                        tf = tf.assign(_Month=tf[trend_date].dt.to_period('M'))
                        undated = int(tf['_Month'].isna().sum())
                        tf = tf.dropna(subset=['_Month'])

                        scope_note = (f"Resolved = '{qc_resolved_col}' filled. "
                                      if trend_scope == 'Resolved' and qc_resolved_col else "")
                        trend_date_label = (f"resolved date ('{qc_resolved_col}')"
                                            if trend_scope == 'Resolved' and qc_resolved_col
                                            else f"ticket creation date ('{qc_ticket_date}')")
                        st.caption(
                            f"{trend_scope} tickets, {trend_level} check, "
                            f"{'all categories' if trend_cat == 'All' else trend_cat}, "
                            f"{'all zones' if trend_zone == 'All' else trend_zone}: "
                            f"{len(tf):,} checked ticket(s). {scope_note}"
                            f"Months are by {trend_date_label}. "
                            "The Year/Month filters above do not apply here; 'Show as' does."
                            + (f" {undated:,} ticket(s) without a readable date are left out."
                               if undated else "")
                        )

                        if qc_ticket_date is None:
                            st.warning("⚠️ No date column found in the QC sheet (a header containing "
                                       "'Created' or 'Date'), so a monthly trend cannot be drawn.")
                        elif tf.empty:
                            st.info("No quality-checked tickets match these filters.")
                        else:
                            ttidy = tf.groupby(['_Month', '_Status']).size().reset_index(name='Count')
                            ttidy = ttidy.rename(columns={'_Status': 'Status'})
                            ttidy['Month'] = ttidy['_Month'].dt.strftime('%b %Y')
                            month_order = [p.strftime('%b %Y') for p in sorted(ttidy['_Month'].unique())]
                            ttidy['Share %'] = (
                                ttidy['Count'] / ttidy.groupby('_Month')['Count'].transform('sum') * 100
                            ).round(1)

                            t_y = alt.Y('Share %:Q', title='% of month', stack='zero',
                                        scale=alt.Scale(domain=[0, 100])) if normalise \
                                else alt.Y('Count:Q', title='Tickets', stack='zero')
                            t_x = alt.X('Month:N', sort=month_order, title=None,
                                        axis=alt.Axis(labelAngle=0, labelLimit=0))
                            trend_chart = alt.Chart(ttidy.drop(columns=['_Month'])).mark_bar().encode(
                                x=t_x,
                                y=t_y,
                                color=alt.Color('Status:N', legend=alt.Legend(
                                    orient='bottom', title=None, labelFontSize=11, labelLimit=0)),
                                tooltip=['Month', 'Status', 'Count', 'Share %']
                            )

                            # Overall % Correct per month for the same filters, drawn over the bars.
                            # Denominator = every checked result in the month (same as the table).
                            t_correct_status = _correct_status_col(ttidy['Status'].unique())
                            if t_correct_status is not None:
                                m_tot = ttidy.groupby('Month')['Count'].sum()
                                m_cor = ttidy[ttidy['Status'] == t_correct_status].groupby('Month')['Count'].sum()
                                correct_df = pd.DataFrame({'Month': m_tot.index, 'Checked': m_tot.values})
                                correct_df['Correct'] = correct_df['Month'].map(m_cor).fillna(0).astype(int)
                                correct_df['% Correct'] = (correct_df['Correct'] / correct_df['Checked'] * 100).round(1)
                                correct_df['Label'] = correct_df['% Correct'].map(lambda v: f"{v:.0f}%")
                                # Join the points in calendar order, not alphabetical ('Nov' < 'Oct' < 'Sep')
                                correct_df['MonthIdx'] = correct_df['Month'].map(
                                    {m: i for i, m in enumerate(month_order)})
                                correct_df = correct_df.sort_values('MonthIdx').reset_index(drop=True)

                                # In % mode the bars already run 0-100, so share that axis;
                                # in count mode the line gets its own 0-100% axis on the right.
                                line_y = alt.Y('% Correct:Q', scale=alt.Scale(domain=[0, 100]),
                                               title=None if normalise else '% Correct',
                                               axis=None if normalise else alt.Axis(orient='right'))
                                line_base = alt.Chart(correct_df).encode(
                                    x=t_x, y=line_y,
                                    tooltip=['Month', 'Correct', 'Checked',
                                             alt.Tooltip('% Correct:Q', format='.1f')]
                                )
                                correct_line = (
                                    line_base.mark_line(color='#16202A', strokeWidth=2.5)
                                             .encode(order='MonthIdx:Q')
                                    + line_base.mark_point(color='#16202A', filled=True, size=70)
                                    + line_base.mark_text(dy=-12, fontSize=12, fontWeight='bold',
                                                          color='#16202A').encode(text='Label:N')
                                )
                                trend_chart = alt.layer(trend_chart, correct_line)
                                if not normalise:
                                    trend_chart = trend_chart.resolve_scale(y='independent')

                            st.altair_chart(trend_chart.properties(height=340), width="stretch")
                            if t_correct_status is not None:
                                st.caption("Black line: % Correct - tickets marked Correct as a share of "
                                           "all checked tickets that month, for the filters above.")
                            else:
                                st.caption("No 'Correct' results for these filters, so there is no "
                                           "% Correct line.")

                            t_pivot = ttidy.pivot_table(index='_Month', columns='Status', values='Count',
                                                        aggfunc='sum', fill_value=0).sort_index()
                            t_pivot.index = [p.strftime('%b %Y') for p in t_pivot.index]
                            t_pivot.loc['All months'] = t_pivot.sum()
                            t_pivot['Total'] = t_pivot.sum(axis=1)
                            t_correct = _correct_status_col(t_pivot.columns)
                            if t_correct is not None:
                                t_pivot['% Correct'] = (
                                    t_pivot[t_correct] / t_pivot['Total'].replace(0, pd.NA) * 100
                                ).astype(float).round(1)
                            st.dataframe(
                                t_pivot, width="stretch",
                                column_config={"% Correct": st.column_config.NumberColumn(format="%.1f%%")}
                            )

                        # (The reasons-by-subcategory section was removed in Dec 2026: the
                        # reason columns are free text and need standardising in the sheet first.)

                        # --- PDF export of the whole QC module ---
                        st.markdown("---")
                        st.markdown("##### 📄 Download Quality Check Report")
                        qr1, qr2 = st.columns(2)
                        with qr1:
                            qc_report_date = st.date_input(
                                "Report Date", value=datetime.now().date(), key="qc_report_date"
                            )
                        with qr2:
                            qc_city_name = st.text_input(
                                "Report Heading", value="Lucknow Nagar Nigam", key="qc_city_name"
                            )
                        if qc_year_pick == "All" and qc_month_pick == "All":
                            qc_pdf_period = None
                            qc_period_slug = ""
                        else:
                            qc_pdf_period = " ".join(
                                ([calendar.month_name[int(qc_month_pick)]] if qc_month_pick != "All" else [])
                                + ([str(qc_year_pick)] if qc_year_pick != "All" else [])
                            )
                            qc_period_slug = "_" + qc_pdf_period.replace(" ", "_")
                            st.caption(f"The report will be labelled: {qc_pdf_period}")

                        try:
                            # The report carries L2 only (before-image L2 / after-image L2),
                            # so the scopes drop their "(L2)" tag.
                            pdf_scopes = [dict(sc, title=sc['title'].replace(' (L2)', ''))
                                          for sc in qc_scopes_data if '(L2)' in sc['title']]

                            # Monthly trend: resolved tickets, every month, by resolved date
                            pdf_tr = qc_cat_all[qc_cat_all['_IsResolved']
                                                & qc_cat_all[res_l2_col].notna()
                                                & _not_evaluated_mask(qc_cat_all, res_l2_col)]
                            pdf_tr = pdf_tr.assign(_M=pdf_tr['_ResDate'].dt.to_period('M')) \
                                .dropna(subset=['_M'])
                            pdf_trend = (pdf_tr.groupby(['_M', res_l2_col]).size()
                                         .reset_index(name='Count')
                                         .rename(columns={res_l2_col: 'Status'}))
                            pdf_months = sorted(pdf_trend['_M'].unique())
                            pdf_trend['MonthIdx'] = pdf_trend['_M'].map(
                                {m: i for i, m in enumerate(pdf_months)})
                            pdf_trend['Month'] = pdf_trend['_M'].dt.strftime('%b %Y')
                            pdf_trend = pdf_trend.drop(columns=['_M'])

                            # Zone-wise tables: resolved tickets in the selected period
                            pdf_zone_tables = {}
                            if qc_zone_col is not None:
                                pz = qc_cat_res[qc_cat_res[res_l2_col].notna()
                                                & _not_evaluated_mask(qc_cat_res, res_l2_col)].copy()
                                pz['_Zone'] = pz[qc_zone_col].astype(str).str.strip() \
                                    .replace({'': 'Zone not given', 'nan': 'Zone not given'})
                                pz_status_order = pz[res_l2_col].value_counts().index.tolist()

                                pz_all_zones = sorted(pz['_Zone'].unique(), key=_natural_zone_key)

                                def _zone_pivot(frame):
                                    zp = frame.pivot_table(index='_Zone', columns=res_l2_col,
                                                           aggfunc='size', fill_value=0)
                                    zp = zp.reindex(columns=[c for c in pz_status_order if c in zp.columns])
                                    # every zone in every table (0s included), so tables line up
                                    zp = zp.reindex(index=pz_all_zones, fill_value=0)
                                    zp.index.name, zp.columns.name = None, None
                                    return zp

                                if not pz.empty:
                                    pdf_zone_tables["All categories"] = _zone_pivot(pz)
                                    cats = sorted(c for c in pz['QC Category'].unique() if c != 'Others')
                                    if 'Others' in pz['QC Category'].unique():
                                        cats.append('Others')
                                    for zc in cats:
                                        pdf_zone_tables[zc] = _zone_pivot(pz[pz['QC Category'] == zc])

                            qc_pdf_bytes = build_qc_pdf(pdf_scopes, qc_report_date, qc_city_name,
                                                        period_label=qc_pdf_period,
                                                        resolved_status_label=None,
                                                        trend=pdf_trend, zone_tables=pdf_zone_tables)
                            st.download_button(
                                "📄 Download QC Report (PDF)",
                                data=qc_pdf_bytes,
                                file_name=f"{qc_city_name.replace(' ', '_')}_QC_Report"
                                          f"{qc_period_slug}_{qc_report_date.strftime('%Y%m%d')}.pdf",
                                mime="application/pdf", type="primary"
                            )
                        except ImportError as imp_err:
                            st.error("⚠️ PDF export needs `reportlab` and `matplotlib`. "
                                     f"Add them to requirements.txt and redeploy. ({imp_err})")
                        except Exception as qc_pdf_err:
                            st.error(f"⚠️ Could not build the QC PDF: {qc_pdf_err}")

                    except Exception as cat_err:
                        st.error(f"⚠️ Could not build the category-wise QC breakdown: {cat_err}")

                else:
                    st.error("⚠️ The Quality Check sheet is missing these columns (matched by header): "
                             + ", ".join(f"'{m}'" for m in qc_missing)
                             + ". Headers need before/after or reason, plus L1 or L2.")
                    
            except Exception as e:
                st.error(f"❌ Could not load or parse the Quality Check sheet: {e}")

    # ==========================================
    # VIEWS THAT REQUIRE THE EXCEL DATA DUMP
    # ==========================================
    else:
        if uploaded_file is not None:
            try:
                file_name = uploaded_file.name.lower()
                if file_name.endswith('.csv'):
                    df_raw = pd.read_csv(uploaded_file, encoding='utf-8')
                else:
                    df_raw = pd.read_excel(uploaded_file)
                    
                cat_map, surv_map = load_dynamic_mappings()
                df_processed = process_data(df_raw, cat_map, surv_map)
                
                main_categories = sorted(df_processed[df_processed['MainCategory'] != 'Others']['MainCategory'].unique().tolist())
                if 'Others' in df_processed['MainCategory'].unique():
                    main_categories.append('Others')
                
                valid_created_years = df_processed[COL_CREATED].dt.year.dropna().unique().tolist()
                valid_resolved_years = []
                if COL_RESOLVED in df_processed.columns:
                    valid_resolved_years = df_processed[COL_RESOLVED].dt.year.dropna().unique().tolist()
                all_years = sorted(list(set(valid_created_years + valid_resolved_years)), reverse=True)

                # ==========================================
                # VIEWS
                # ==========================================
                
                if st.session_state.current_view == "Main Category Summary":
                    st.subheader("📈 Main Category Summary")
                    summary_table = generate_pivot_summary(df_processed, 'MainCategory', "TOTAL")
                    
                    if not summary_table.empty:
                        body_df = summary_table.iloc[:-1]
                        total_series = summary_table.iloc[-1]
                        
                        st.markdown("##### 🎯 Individual Status Breakdown")
                        c1, c2, c3, c4 = st.columns(4)
                        c1.metric("🔴 Open", int(total_series['Open']))
                        c2.metric("🟠 Submit for Approval", int(total_series['Submit for Approval']))
                        c3.metric("🟡 Resolved", int(total_series['Resolved']))
                        c4.metric("🟢 Closed / Complied", int(total_series['Closed / Complied']))
                        
                        st.markdown("<br>", unsafe_allow_html=True)
                        st.markdown("##### 🚜 Citywide Aggregates")
                        m1, m2, m3 = st.columns(3)
                        m1.metric("🚧 Total Unresolved", int(total_series['Unresolved Total']))
                        m2.metric("📋 Grand Total", int(total_series['Grand Total']))
                        m3.metric("✅ % Closure", f"{int(round(total_series['% Closure']))}%")
                        
                        st.markdown("<br>", unsafe_allow_html=True)
                        st.markdown("##### 📂 Category-wise Breakdown")
                        st.dataframe(body_df, width="stretch", column_config={"% Closure": st.column_config.NumberColumn(format="%.1f%%")})

                        st.markdown("<br>", unsafe_allow_html=True)
                        st.markdown("##### 🥧 Share of Tickets Raised by Category")
                        cat_dist = df_processed['MainCategory'].value_counts().reset_index()
                        cat_dist.columns = ['Category', 'Tickets Raised']
                        total_raised = int(cat_dist['Tickets Raised'].sum())
                        if total_raised > 0:
                            cat_dist['Share %'] = (cat_dist['Tickets Raised'] / total_raised * 100).round(1)
                            cat_dist['Label'] = cat_dist['Share %'].map(lambda v: f"{v:.1f}%")

                            pie_base = alt.Chart(cat_dist).encode(
                                theta=alt.Theta("Tickets Raised:Q", stack=True),
                                color=alt.Color("Category:N",
                                                scale=alt.Scale(scheme='tableau10'),
                                                legend=alt.Legend(title="Category")),
                                tooltip=['Category', 'Tickets Raised', 'Share %']
                            )
                            cat_pie = (
                                pie_base.mark_arc(innerRadius=55, outerRadius=115)
                                + pie_base.mark_text(radius=138, size=12).encode(text="Label:N")
                            ).properties(height=320)

                            pc1, pc2 = st.columns([3, 2])
                            with pc1:
                                st.altair_chart(cat_pie, width="stretch")
                            with pc2:
                                st.dataframe(
                                    cat_dist[['Category', 'Tickets Raised', 'Share %']],
                                    width="stretch", hide_index=True,
                                    column_config={"Share %": st.column_config.NumberColumn(format="%.1f%%")}
                                )
                                st.caption(f"Based on all {total_raised:,} tickets raised, regardless of status.")

                        st.markdown("<br>", unsafe_allow_html=True)
                        st.markdown("##### 🥧 Share of Tickets Resolved by Category")
                        resolved_only = df_processed[df_processed['StatusBucket'].isin(RESOLVED_STATUSES)]
                        res_dist = resolved_only['MainCategory'].value_counts().reset_index()
                        res_dist.columns = ['Category', 'Tickets Resolved']
                        total_resolved = int(res_dist['Tickets Resolved'].sum())
                        if total_resolved == 0:
                            st.info("No tickets have been resolved yet, so there is nothing to split by category.")
                        else:
                            res_dist['Share %'] = (res_dist['Tickets Resolved'] / total_resolved * 100).round(1)
                            res_dist['Label'] = res_dist['Share %'].map(lambda v: f"{v:.1f}%")

                            res_pie_base = alt.Chart(res_dist).encode(
                                theta=alt.Theta("Tickets Resolved:Q", stack=True),
                                color=alt.Color("Category:N",
                                                scale=alt.Scale(scheme='tableau10'),
                                                legend=alt.Legend(title="Category")),
                                tooltip=['Category', 'Tickets Resolved', 'Share %']
                            )
                            res_pie = (
                                res_pie_base.mark_arc(innerRadius=55, outerRadius=115)
                                + res_pie_base.mark_text(radius=138, size=12).encode(text="Label:N")
                            ).properties(height=320)

                            rc1, rc2 = st.columns([3, 2])
                            with rc1:
                                st.altair_chart(res_pie, width="stretch")
                            with rc2:
                                # Closure rate per category, so a big slice isn't mistaken for good performance
                                res_table = res_dist[['Category', 'Tickets Resolved', 'Share %']].merge(
                                    cat_dist[['Category', 'Tickets Raised']], on='Category', how='left'
                                )
                                res_table['% Closure'] = (
                                    res_table['Tickets Resolved'] / res_table['Tickets Raised'] * 100
                                ).round(1)
                                st.dataframe(
                                    res_table[['Category', 'Tickets Resolved', 'Share %', '% Closure']],
                                    width="stretch", hide_index=True,
                                    column_config={
                                        "Share %": st.column_config.NumberColumn(format="%.1f%%"),
                                        "% Closure": st.column_config.NumberColumn(format="%.1f%%")
                                    }
                                )
                                st.caption(f"Based on {total_resolved:,} resolved tickets "
                                           f"({', '.join(RESOLVED_STATUSES)}).")
                    
                    st.markdown("---")
                    st.subheader("📊 Citywide & Zone-wise Snapshot")
                    c1, c2 = st.columns([2, 1])
                    
                    with c1:
                        st.markdown("**Tickets Raised vs. Closed by Zone**")
                        if COL_ZONE in df_processed.columns:
                            zone_raised = df_processed.groupby(COL_ZONE).size().rename("Total Raised")
                            zone_closed = df_processed[df_processed['StatusBucket'].isin(RESOLVED_STATUSES)].groupby(COL_ZONE).size().rename("Total Closed")
                            zone_bar_df = pd.concat([zone_raised, zone_closed], axis=1).fillna(0).astype(int)
                            st.bar_chart(zone_bar_df, width="stretch")
                        else:
                            st.info(f"⚠️ '{COL_ZONE}' column not found in data.")
                            
                    with c2:
                        st.markdown("**Citywide Status Breakdown**")
                        status_counts = df_processed['StatusBucket'].value_counts().reset_index()
                        status_counts.columns = ['Status', 'Count']
                        pie_chart = alt.Chart(status_counts).mark_arc(innerRadius=40).encode(
                            theta=alt.Theta(field="Count", type="quantitative"),
                            color=alt.Color(field="Status", type="nominal", 
                                            scale=alt.Scale(
                                                domain=STATUS_COLUMNS,
                                                range=['#EF4444', '#F59E0B', '#10B981', '#3B82F6'] 
                                            )),
                            tooltip=['Status', 'Count']
                        ).properties(height=350)
                        st.altair_chart(pie_chart, width="stretch")

                elif st.session_state.current_view == "Subcategory Drill-Down":
                    st.subheader("🔍 Subcategory Drill-Down")
                    tabs = st.tabs(main_categories)
                    for tab, main_cat in zip(tabs, main_categories):
                        with tab:
                            sub_df = df_processed[df_processed['MainCategory'] == main_cat]
                            if not sub_df.empty:
                                display_with_fixed_footer(generate_pivot_summary(sub_df, 'Subcategory_Clean', f"{main_cat} Total"))

                    # ==========================================
                    # TICKET INSPECTOR (DEEP DIVE)
                    # ==========================================
                    st.markdown("---")
                    st.subheader("🔎 Ticket Inspector (Deep Dive)")
                    st.caption("Use the filters below to pull up specific raw tickets based on the summary numbers above.")
                    
                    with st.expander("Click to Open Ticket Inspector", expanded=False):
                        f1, f2, f3, f4 = st.columns(4)
                        
                        with f1:
                            filter_cat = st.selectbox("1. Select Main Category", ["All"] + main_categories)
                        
                        with f2:
                            if filter_cat == "All":
                                avail_subs = ["All"] + sorted(df_processed['Subcategory_Clean'].dropna().unique().tolist())
                            else:
                                avail_subs = ["All"] + sorted(df_processed[df_processed['MainCategory'] == filter_cat]['Subcategory_Clean'].dropna().unique().tolist())
                            filter_sub = st.selectbox("2. Select Subcategory", avail_subs)
                            
                        with f3:
                            filter_status = st.selectbox("3. Select Status", ["All"] + STATUS_COLUMNS)

                        with f4:
                            if 'Assigned User Designation' in df_processed.columns:
                                avail_desig = ["All"] + sorted(df_processed['Assigned User Designation'].dropna().astype(str).unique().tolist())
                            else:
                                avail_desig = ["All"]
                            filter_desig = st.selectbox("4. Select Designation", avail_desig)
                            
                        st.markdown("<br>", unsafe_allow_html=True)
                        
                        d1, d2 = st.columns([1, 2])
                        with d1:
                            use_date = st.checkbox("📅 Filter by Date Range")
                        with d2:
                            if use_date:
                                min_date = df_processed[COL_CREATED].min().date()
                                max_date = df_processed[COL_CREATED].max().date()
                                filter_dates = st.date_input("5. Select Date Range", value=(min_date, max_date), min_value=min_date, max_value=max_date)
                            
                        deep_dive_df = df_processed.copy()
                        if filter_cat != "All":
                            deep_dive_df = deep_dive_df[deep_dive_df['MainCategory'] == filter_cat]
                        if filter_sub != "All":
                            deep_dive_df = deep_dive_df[deep_dive_df['Subcategory_Clean'] == filter_sub]
                        if filter_status != "All":
                            deep_dive_df = deep_dive_df[deep_dive_df['StatusBucket'] == filter_status]
                        if filter_desig != "All" and 'Assigned User Designation' in deep_dive_df.columns:
                            deep_dive_df = deep_dive_df[deep_dive_df['Assigned User Designation'] == filter_desig]
                            
                        if use_date and len(filter_dates) == 2:
                            start_d, end_d = filter_dates
                            deep_dive_df = deep_dive_df[(deep_dive_df[COL_CREATED].dt.date >= start_d) & (deep_dive_df[COL_CREATED].dt.date <= end_d)]
                            
                        st.markdown(f"**Found {len(deep_dive_df)} matching tickets:**")
                        
                        # Output columns structurally ordered
                        raw_cols = [COL_TICKET_ID, 'Subcategory_Clean', COL_ASSIGNED, 'Assigned User Designation', COL_ZONE, COL_WARD, COL_CREATED, 'AgeDays', COL_BEFORE_IMG, COL_AFTER_IMG]
                        display_cols = [c for c in raw_cols if c in deep_dive_df.columns]
                        
                        out_df = deep_dive_df[display_cols].copy()
                        
                        rename_mapping = {
                            COL_TICKET_ID: "Ticket Number",
                            'Subcategory_Clean': "Subcategory",
                            COL_ASSIGNED: "Officer Name",
                            'Assigned User Designation': "Designation",
                            COL_ZONE: "Zone",
                            COL_WARD: "Ward",
                            COL_CREATED: "Raised Date",
                            'AgeDays': "Age (Days)",
                            COL_BEFORE_IMG: "Before Image Link",
                            COL_AFTER_IMG: "After Image Link"
                        }
                        out_df = out_df.rename(columns=rename_mapping)
                        
                        st.dataframe(
                            out_df, 
                            width="stretch",
                            column_config={
                                "Before Image Link": st.column_config.ImageColumn("Before Image Preview"),
                                "After Image Link": st.column_config.ImageColumn("After Image Preview")
                            }
                        )

                # ==========================================
                # OFFICER LEADERBOARD (DATA DUMP BASED)
                # ==========================================
                elif st.session_state.current_view == "Officer Leaderboard":
                    st.subheader("🏆 Officer Leaderboard")
                    st.caption("Tracking performance directly mapped to the Assigned Officers in the data dump.")
                    
                    # --- 1. Dynamic Filters ---
                    f1, f2, f3 = st.columns(3)
                    
                    with f1: 
                        f_cat = st.selectbox("Category", ["All"] + main_categories)
                        
                    with f2: 
                        avail_zones = ["All"] + sorted(df_processed['Zone Name'].dropna().unique().tolist()) if 'Zone Name' in df_processed.columns else ["All"]
                        f_zone = st.selectbox("Zone", avail_zones)
                        
                    with f3: 
                        if f_cat == "All":
                            avail_subs = ["All"] + sorted(df_processed['Subcategory_Clean'].dropna().unique().tolist())
                        else:
                            avail_subs = ["All"] + sorted(df_processed[df_processed['MainCategory'] == f_cat]['Subcategory_Clean'].dropna().unique().tolist())
                        f_sub = st.selectbox("Subcategory", avail_subs)
                        
                    f4, f5 = st.columns(2)
                    
                    with f4:
                        if 'Assigned User Designation' in df_processed.columns:
                            avail_desig = sorted(df_processed['Assigned User Designation'].dropna().astype(str).unique().tolist())
                        else:
                            avail_desig = []
                        f_desig = st.multiselect("Designation", avail_desig, default=avail_desig)
                        
                    with f5:
                        avail_status = sorted(df_processed['StatusBucket'].dropna().unique().tolist())
                        f_status = st.multiselect("Status", avail_status, default=avail_status)
                    
                    # --- 2. Apply Filters ---
                    filt_df = df_processed.copy()
                    if f_cat != "All": 
                        filt_df = filt_df[filt_df['MainCategory'] == f_cat]
                    if f_zone != "All" and 'Zone Name' in filt_df.columns: 
                        filt_df = filt_df[filt_df['Zone Name'] == f_zone]
                    if f_sub != "All": 
                        filt_df = filt_df[filt_df['Subcategory_Clean'] == f_sub]
                    if f_desig and 'Assigned User Designation' in filt_df.columns:
                        filt_df = filt_df[filt_df['Assigned User Designation'].astype(str).isin(f_desig)]
                    if f_status:
                        filt_df = filt_df[filt_df['StatusBucket'].isin(f_status)]
                    
                    # --- 3. Generate Leaderboard ---
                    if not filt_df.empty and (not avail_desig or f_desig) and f_status:
                        group_cols = [COL_ASSIGNED]
                        
                        if 'Assigned User Designation' in filt_df.columns:
                            filt_df['Assigned User Designation'] = filt_df['Assigned User Designation'].fillna('Unknown')
                            group_cols.append('Assigned User Designation')
                            
                        # Group by Name (and Designation if it exists)
                        officer_summary = filt_df.groupby(group_cols + ['StatusBucket']).size().unstack(fill_value=0)
                        
                        # Guarantee all baseline columns exist even if no tickets match the current selection
                        for col in ['Open', 'Submit for Approval', 'Resolved', 'Closed / Complied']:
                            if col not in officer_summary.columns:
                                officer_summary[col] = 0
                                
                        # Calculate customized Pending and Closed buckets based on selected data
                        officer_summary['Pending'] = officer_summary['Open'] + officer_summary['Submit for Approval']
                        officer_summary['Closed'] = officer_summary['Resolved'] + officer_summary['Closed / Complied']
                        officer_summary['Total'] = officer_summary['Pending'] + officer_summary['Closed']
                        
                        # Clean up the final display table
                        officer_summary = officer_summary.reset_index()
                        
                        rename_dict = {COL_ASSIGNED: 'Officer Name'}
                        display_cols = ['Officer Name']
                        
                        if 'Assigned User Designation' in officer_summary.columns:
                            rename_dict['Assigned User Designation'] = 'Designation'
                            display_cols.append('Designation')
                            
                        display_cols.extend(['Pending', 'Closed', 'Total'])
                        
                        officer_summary = officer_summary.rename(columns=rename_dict)
                        officer_summary = officer_summary[display_cols].sort_values(by='Total', ascending=False).reset_index(drop=True)
                        
                        # 1-based indexing for ranking
                        officer_summary.index = officer_summary.index + 1
                        
                        st.dataframe(officer_summary, width="stretch")
                    else:
                        st.info("No tickets found matching the selected filters.")

                elif st.session_state.current_view == "Zone-wise Drill-Down":
                    st.subheader("🗺️ Zone-wise Drill-Down")
                    if COL_ZONE not in df_processed.columns:
                        st.error(f"Column '{COL_ZONE}' required for this view is missing.")
                    else:
                        st.markdown("##### 📍 Zone Comparison by Status & Closure Time")
                        b3_cat_all = st.selectbox("Select Main Category (For Zone Comparison)", main_categories, key="b3_cat_all")
                        zone_matrix_df = df_processed[df_processed['MainCategory'] == b3_cat_all]
                        if not zone_matrix_df.empty:
                            display_with_fixed_footer(generate_pivot_summary(zone_matrix_df, COL_ZONE, "ALL ZONES TOTAL", show_avg_time=True))
                        
                        st.markdown("<br>", unsafe_allow_html=True)
                        st.markdown("##### 📋 Subcategory Detail by Zone")
                        c1, c2 = st.columns(2)
                        with c1: b3_cat_spec = st.selectbox("Select Main Category", main_categories, key="b3_cat_spec")
                        with c2: b3_zone_spec = st.selectbox("Select Zone", sorted(df_processed[COL_ZONE].dropna().unique()), key="b3_zone_spec")
                        
                        zone_spec_df = df_processed[(df_processed['MainCategory'] == b3_cat_spec) & (df_processed[COL_ZONE] == b3_zone_spec)]
                        if not zone_spec_df.empty:
                            display_with_fixed_footer(generate_pivot_summary(zone_spec_df, 'Subcategory_Clean', f"{b3_cat_spec} - {b3_zone_spec} Total", show_avg_time=True))
                        else:
                            st.warning("No data found.")

                elif st.session_state.current_view == "Age-wise Pendency":
                    st.subheader("⏳ Age-wise Pendency Analysis")
                    
                    # --- 1. Summary Table ---
                    b5_cat = st.selectbox("Select Category", ["All Categories"] + main_categories)
                    
                    if b5_cat != "All Categories":
                        age_df = df_processed[(df_processed['MainCategory'] == b5_cat) & (df_processed['StatusBucket'].isin(UNRESOLVED_STATUSES))]
                        grouping_col = 'Subcategory_Clean'
                    else:
                        age_df = df_processed[df_processed['StatusBucket'].isin(UNRESOLVED_STATUSES)]
                        grouping_col = 'MainCategory'
                        
                    if not age_df.empty:
                        st.markdown("##### 📊 Age-wise Summary")
                        st.dataframe(generate_aging_summary(age_df, grouping_col), width="stretch")
                    else:
                        st.success("No unresolved tickets found for this category.")
                        
                    st.markdown("---")
                    st.subheader("🔎 Pendency Ticket Inspector")
                    
                    # --- 2. Ticket Inspector ---
                    with st.expander("Click to Open Pendency Inspector", expanded=False):
                        f1, f2, f3, f4 = st.columns(4)
                        
                        with f1:
                            filter_cat_age = st.selectbox("1. Category", ["All"] + main_categories, key="insp_cat_age")
                            
                        with f2:
                            if filter_cat_age == "All":
                                available_subs_age = ["All"] + sorted(df_processed['Subcategory_Clean'].dropna().unique().tolist())
                            else:
                                available_subs_age = ["All"] + sorted(df_processed[df_processed['MainCategory'] == filter_cat_age]['Subcategory_Clean'].dropna().unique().tolist())
                            filter_sub_age = st.selectbox("2. Subcategory", available_subs_age, key="insp_sub_age")
                            
                        with f3:
                            age_buckets = ['< 1 Month', '1-6 Months', '6-12 Months', '> 1 Year']
                            filter_age_bucket = st.selectbox("3. Age Bucket", ["All"] + age_buckets)

                        with f4:
                            if 'Assigned User Designation' in df_processed.columns:
                                avail_desig_age = ["All"] + sorted(df_processed['Assigned User Designation'].dropna().astype(str).unique().tolist())
                            else:
                                avail_desig_age = ["All"]
                            filter_desig_age = st.selectbox("4. Designation", avail_desig_age, key="insp_desig_age")
                            
                        insp_age_df = df_processed[df_processed['StatusBucket'].isin(UNRESOLVED_STATUSES)].copy()
                        
                        if filter_cat_age != "All":
                            insp_age_df = insp_age_df[insp_age_df['MainCategory'] == filter_cat_age]
                        if filter_sub_age != "All":
                            insp_age_df = insp_age_df[insp_age_df['Subcategory_Clean'] == filter_sub_age]
                        if filter_age_bucket != "All":
                            insp_age_df = insp_age_df[insp_age_df['AgeBucket'] == filter_age_bucket]
                        if filter_desig_age != "All" and 'Assigned User Designation' in insp_age_df.columns:
                            insp_age_df = insp_age_df[insp_age_df['Assigned User Designation'] == filter_desig_age]
                            
                        st.markdown(f"**Found {len(insp_age_df)} pending tickets:**")
                        
                        raw_cols_age = [COL_TICKET_ID, 'Subcategory_Clean', COL_ASSIGNED, 'Assigned User Designation', COL_CREATED, COL_ZONE, COL_WARD, COL_BEFORE_IMG]
                        display_cols_age = [c for c in raw_cols_age if c in insp_age_df.columns]
                        
                        out_age_df = insp_age_df[display_cols_age].copy()
                        
                        rename_mapping_age = {
                            COL_TICKET_ID: "Ticket Number",
                            'Subcategory_Clean': "Subcategory",
                            COL_ASSIGNED: "Officer Name",
                            'Assigned User Designation': "Designation",
                            COL_CREATED: "Raised Date",
                            COL_ZONE: "Zone",
                            COL_WARD: "Ward",
                            COL_BEFORE_IMG: "Before Image"
                        }
                        out_age_df = out_age_df.rename(columns=rename_mapping_age)
                        
                        st.dataframe(
                            out_age_df, 
                            width="stretch",
                            column_config={
                                "Before Image": st.column_config.ImageColumn("Before Image"),
                                "Raised Date": st.column_config.DatetimeColumn("Raised Date", format="DD MMM YYYY, HH:mm")
                            }
                        )

                elif st.session_state.current_view == "Monthly Trend Analysis":
                    st.subheader("📅 Monthly Trend Analysis")
                    st.caption("Compare ticket volumes and track average closure times across the year.")
                    
                    if all_years:
                        selected_year = st.selectbox("Select Year", all_years, key="trend_year")
                        st.markdown(f"**1. Monthly Ticket Volume ({selected_year})**")
                        
                        raised_mask = df_processed[COL_CREATED].dt.year == selected_year
                        raised_counts = df_processed[raised_mask][COL_CREATED].dt.month.value_counts().rename("Tickets Raised")
                        
                        closed_counts = pd.Series(dtype=int, name="Tickets Closed")
                        if COL_RESOLVED in df_processed.columns:
                            closed_mask = (df_processed[COL_RESOLVED].dt.year == selected_year) & (df_processed['StatusBucket'].isin(RESOLVED_STATUSES))
                            closed_counts = df_processed[closed_mask][COL_RESOLVED].dt.month.value_counts().rename("Tickets Closed")
                        
                        trend_df = pd.concat([raised_counts, closed_counts], axis=1).fillna(0).astype(int)
                        if not trend_df.empty:
                            trend_df = trend_df.sort_index()
                            table_df = trend_df.copy()
                            table_df.index = table_df.index.map(lambda x: calendar.month_abbr[int(x)] if pd.notna(x) else 'Unknown')
                            table_df.index.name = "Month"
                            
                            total_row = pd.DataFrame([{'Tickets Raised': table_df['Tickets Raised'].sum(), 'Tickets Closed': table_df['Tickets Closed'].sum()}], index=['**TOTAL**'])
                            st.dataframe(pd.concat([table_df, total_row]), width="stretch")
                            
                            chart_df = trend_df.copy()
                            chart_df.index = [f"{selected_year}-{str(int(m)).zfill(2)}" for m in chart_df.index]
                            st.bar_chart(chart_df, width="stretch")
                            
                            st.markdown("---")
                            st.markdown(f"**2. Average Closure Days by Subcategory ({selected_year})**")
                            
                            if COL_RESOLVED in df_processed.columns:
                                closed_year_df = df_processed[(df_processed[COL_RESOLVED].dt.year == selected_year) & (df_processed['StatusBucket'].isin(RESOLVED_STATUSES))].copy()
                                
                                if not closed_year_df.empty and 'ClosureTimeDays' in closed_year_df.columns:
                                    closed_year_df['ResolvedMonth'] = closed_year_df[COL_RESOLVED].dt.month
                                    
                                    st.markdown("##### 🏢 Main Category Averages")
                                    main_avg_pivot = closed_year_df.groupby(['MainCategory', 'ResolvedMonth'])['ClosureTimeDays'].mean().unstack(fill_value=None).round(1)
                                    for m in range(1, 13):
                                        if m not in main_avg_pivot.columns: main_avg_pivot[m] = None
                                            
                                    main_avg_pivot = main_avg_pivot[range(1, 13)]
                                    main_avg_pivot.columns = [calendar.month_abbr[m] for m in range(1, 13)]
                                    main_avg_pivot['Yearly Avg'] = closed_year_df.groupby('MainCategory')['ClosureTimeDays'].mean().round(1)
                                    
                                    monthly_avgs = closed_year_df.groupby('ResolvedMonth')['ClosureTimeDays'].mean().round(1)
                                    total_row_data = {calendar.month_abbr[m]: monthly_avgs.get(m, None) for m in range(1, 13)}
                                    total_row_data['Yearly Avg'] = closed_year_df['ClosureTimeDays'].mean().round(1)
                                    
                                    st.dataframe(pd.concat([main_avg_pivot, pd.DataFrame([total_row_data], index=['**OVERALL AVG**'])]), width="stretch")
                                    
                                    st.markdown("##### 🔍 Subcategory Drill-Down")
                                    for main_cat in sorted(closed_year_df['MainCategory'].unique()):
                                        with st.expander(f"📂 {main_cat} Subcategories"):
                                            sub_df = closed_year_df[closed_year_df['MainCategory'] == main_cat]
                                            sub_pivot = sub_df.groupby(['Subcategory_Clean', 'ResolvedMonth'])['ClosureTimeDays'].mean().unstack(fill_value=None).round(1)
                                            for m in range(1, 13):
                                                if m not in sub_pivot.columns: sub_pivot[m] = None
                                            sub_pivot = sub_pivot[range(1, 13)]
                                            sub_pivot.columns = [calendar.month_abbr[m] for m in range(1, 13)]
                                            sub_pivot['Yearly Avg'] = sub_df.groupby('Subcategory_Clean')['ClosureTimeDays'].mean().round(1)
                                            st.dataframe(sub_pivot, width="stretch")
                                    
                                    st.markdown("---")
                                    st.markdown("**3. Category-wise Average Closure Trend**")
                                    line_df = closed_year_df.groupby(['ResolvedMonth', 'MainCategory'])['ClosureTimeDays'].mean().unstack()
                                    line_df.index = [f"{selected_year}-{str(int(m)).zfill(2)}" for m in line_df.index]
                                    st.line_chart(line_df, width="stretch")
                                else:
                                    st.info("No closure time data available.")
                    else:
                        st.warning("⚠️ No valid dates found in the data.")

                elif st.session_state.current_view == "Custom Date Range Analysis":
                    st.subheader("📆 Custom Date Range Analysis")
                    c1, c2 = st.columns(2)
                    with c1:
                        min_date = df_processed[COL_CREATED].min().date()
                        max_date = df_processed[COL_CREATED].max().date()
                        custom_dates = st.date_input("1️⃣ Select Date Range", value=(min_date, max_date), min_value=min_date, max_value=max_date)
                    with c2:
                        custom_cat = st.selectbox("2️⃣ Select Category", ["All Categories"] + main_categories)
                        
                    if len(custom_dates) == 2:
                        start_date, end_date = custom_dates
                        raised_mask = (df_processed[COL_CREATED].dt.date >= start_date) & (df_processed[COL_CREATED].dt.date <= end_date)
                        raised_df = df_processed[raised_mask]
                        
                        if COL_RESOLVED in df_processed.columns:
                            closed_mask = (df_processed[COL_RESOLVED].dt.date >= start_date) & (df_processed[COL_RESOLVED].dt.date <= end_date) & (df_processed['StatusBucket'].isin(RESOLVED_STATUSES))
                            closed_df = df_processed[closed_mask]
                            closed_out_of_raised_df = raised_df[(raised_df['StatusBucket'].isin(RESOLVED_STATUSES)) & (raised_df[COL_RESOLVED].dt.date >= start_date) & (raised_df[COL_RESOLVED].dt.date <= end_date)]
                        else:
                            closed_df = closed_out_of_raised_df = pd.DataFrame(columns=df_processed.columns)
                            
                        if custom_cat != "All Categories":
                            raised_df = raised_df[raised_df['MainCategory'] == custom_cat]
                            closed_df = closed_df[closed_df['MainCategory'] == custom_cat]
                            closed_out_of_raised_df = closed_out_of_raised_df[closed_out_of_raised_df['MainCategory'] == custom_cat]
                            group_col = 'Subcategory_Clean'
                        else:
                            group_col = 'MainCategory'
                            
                        raised_grouped = raised_df.groupby(group_col).size().rename("Total Raised")
                        closed_grouped = closed_df.groupby(group_col).size().rename("Total Closed")
                        closed_out_grouped = closed_out_of_raised_df.groupby(group_col).size().rename("Closed (Out of Raised)")
                        
                        custom_summary = pd.concat([raised_grouped, closed_grouped, closed_out_grouped], axis=1).fillna(0).astype(int)
                        if not custom_summary.empty:
                            custom_summary["% of New Tickets Resolved"] = ((custom_summary["Closed (Out of Raised)"] / custom_summary["Total Raised"]) * 100).fillna(0).round(1)
                            total_raised = custom_summary["Total Raised"].sum()
                            total_row = pd.DataFrame([{
                                "Total Raised": total_raised, "Total Closed": custom_summary["Total Closed"].sum(),
                                "Closed (Out of Raised)": custom_summary["Closed (Out of Raised)"].sum(), 
                                "% of New Tickets Resolved": (custom_summary["Closed (Out of Raised)"].sum() / total_raised * 100) if total_raised > 0 else 0
                            }], index=["**TOTAL**"])
                            
                            st.dataframe(pd.concat([custom_summary, total_row]), width="stretch", column_config={"% of New Tickets Resolved": st.column_config.NumberColumn(format="%.1f%%")})
                            st.bar_chart(custom_summary[["Total Raised", "Total Closed", "Closed (Out of Raised)"]], width="stretch")
                        else:
                            st.info("No data found for this specific combination.")

                elif st.session_state.current_view == "Quarterly Performance (FY)":
                    st.subheader("📊 Quarterly Performance (FY)")
                    def get_fy(date_val):
                        if pd.isna(date_val): return None
                        if date_val.month <= 3: return f"{date_val.year - 1}-{str(date_val.year)[-2:]}"
                        else: return f"{date_val.year}-{str(date_val.year + 1)[-2:]}"
                    
                    def get_fy_q(date_val):
                        if pd.isna(date_val): return None
                        if date_val.month in [4, 5, 6]: return "Q1 (Apr-Jun)"
                        elif date_val.month in [7, 8, 9]: return "Q2 (Jul-Sep)"
                        elif date_val.month in [10, 11, 12]: return "Q3 (Oct-Dec)"
                        else: return "Q4 (Jan-Mar)"

                    fy_df = df_processed.copy()
                    fy_df['FY'] = fy_df[COL_CREATED].apply(get_fy)
                    fy_df['FY_Quarter'] = fy_df[COL_CREATED].apply(get_fy_q)

                    if COL_RESOLVED in fy_df.columns:
                        fy_df['Resolved_FY'] = fy_df[COL_RESOLVED].apply(get_fy)
                        fy_df['Resolved_FY_Quarter'] = fy_df[COL_RESOLVED].apply(get_fy_q)

                    available_fys = sorted(fy_df['FY'].dropna().unique().tolist(), reverse=True)
                    
                    if available_fys:
                        c1, c2 = st.columns(2)
                        with c1: selected_fy = st.selectbox("1️⃣ Select Financial Year", available_fys)
                        with c2: quarterly_cat = st.selectbox("2️⃣ Select Category", ["All Categories"] + main_categories)
                        
                        q_base_df = fy_df[fy_df['FY'] == selected_fy].copy()
                        if COL_RESOLVED in fy_df.columns:
                            q_closed_base_df = fy_df[fy_df['Resolved_FY'] == selected_fy].copy()
                        else:
                            q_closed_base_df = pd.DataFrame(columns=fy_df.columns)

                        if quarterly_cat != "All Categories":
                            q_base_df = q_base_df[q_base_df['MainCategory'] == quarterly_cat]
                            q_closed_base_df = q_closed_base_df[q_closed_base_df['MainCategory'] == quarterly_cat]
                        
                        if not q_base_df.empty or not q_closed_base_df.empty:
                            q_raised = q_base_df.groupby('FY_Quarter').size().rename("Tickets Raised")
                            q_total_closed = q_closed_base_df[q_closed_base_df['StatusBucket'].isin(RESOLVED_STATUSES)].groupby('Resolved_FY_Quarter').size().rename("Total Closed")
                            
                            if COL_RESOLVED in q_base_df.columns:
                                same_q_mask = (q_base_df['StatusBucket'].isin(RESOLVED_STATUSES)) & (q_base_df['Resolved_FY_Quarter'] == q_base_df['FY_Quarter']) & (q_base_df['Resolved_FY'] == q_base_df['FY'])
                                q_resolved = q_base_df[same_q_mask].groupby('FY_Quarter').size().rename("Resolved Same Quarter")
                            else:
                                q_resolved = pd.Series(dtype=int, name="Resolved Same Quarter")
                            
                            quarter_summary = pd.concat([q_raised, q_total_closed, q_resolved], axis=1).fillna(0).astype(int)
                            
                            for q in ['Q1 (Apr-Jun)', 'Q2 (Jul-Sep)', 'Q3 (Oct-Dec)', 'Q4 (Jan-Mar)']:
                                if q not in quarter_summary.index: quarter_summary.loc[q] = [0, 0, 0]
                            
                            quarter_summary = quarter_summary.sort_index()
                            quarter_summary['% Resolved Same Quarter'] = ((quarter_summary['Resolved Same Quarter'] / quarter_summary['Tickets Raised']) * 100).fillna(0).round(1)
                            
                            total_raised = quarter_summary["Tickets Raised"].sum()
                            total_row = pd.DataFrame([{
                                "Tickets Raised": total_raised, "Total Closed": quarter_summary["Total Closed"].sum(),
                                "Resolved Same Quarter": quarter_summary["Resolved Same Quarter"].sum(), 
                                "% Resolved Same Quarter": (quarter_summary["Resolved Same Quarter"].sum() / total_raised * 100) if total_raised > 0 else 0
                            }], index=["**TOTAL**"])
                            
                            st.dataframe(pd.concat([quarter_summary, total_row]), width="stretch", column_config={"% Resolved Same Quarter": st.column_config.NumberColumn(format="%.1f%%")})
                            st.bar_chart(quarter_summary[['Tickets Raised', 'Total Closed', 'Resolved Same Quarter']], width="stretch")
                            
                        st.markdown("---")
                        st.markdown("##### 🚜 Category Gap Analysis Trend")
                        c3, c4 = st.columns(2)
                        with c3: gap_fy = st.selectbox("3️⃣ Select Financial Year (Gap Trend)", available_fys, key="gap_fy")
                        with c4: gap_cats = st.multiselect("4️⃣ Select Categories", options=main_categories, default=main_categories[:2] if len(main_categories)>=2 else main_categories)
                        
                        if gap_cats:
                            sm_df = fy_df[(fy_df['FY'] == gap_fy) & (fy_df['MainCategory'].isin(gap_cats))].copy()
                            if not sm_df.empty:
                                sm_raised = sm_df.groupby('FY_Quarter').size().rename("Tickets Raised")
                                if COL_RESOLVED in sm_df.columns:
                                    sm_closed = sm_df[(sm_df['StatusBucket'].isin(RESOLVED_STATUSES)) & (sm_df['Resolved_FY_Quarter'] == sm_df['FY_Quarter']) & (sm_df['Resolved_FY'] == sm_df['FY'])].groupby('FY_Quarter').size().rename("Closed Same Quarter")
                                else:
                                    sm_closed = pd.Series(dtype=int, name="Closed Same Quarter")
                                    
                                sm_trend = pd.concat([sm_raised, sm_closed], axis=1).fillna(0).astype(int)
                                for q in ['Q1 (Apr-Jun)', 'Q2 (Jul-Sep)', 'Q3 (Oct-Dec)', 'Q4 (Jan-Mar)']:
                                    if q not in sm_trend.index: sm_trend.loc[q] = [0, 0]
                                        
                                sm_trend = sm_trend.sort_index()
                                sm_trend['Gap (Unresolved)'] = sm_trend['Tickets Raised'] - sm_trend['Closed Same Quarter']
                                sm_trend['% Resolved Same Quarter'] = ((sm_trend['Closed Same Quarter'] / sm_trend['Tickets Raised']) * 100).fillna(0).round(1)
                                
                                st.dataframe(sm_trend, width="stretch", column_config={"% Resolved Same Quarter": st.column_config.NumberColumn(format="%.1f%%")})
                                st.line_chart(sm_trend[['Tickets Raised', 'Closed Same Quarter']], width="stretch")

                elif st.session_state.current_view == "Summary Report":
                    st.subheader("📄 DSP Program Status — Summary Report")
                    st.caption("Generates the standard printed status report: overall category summary "
                               "followed by a zone-wise table for each category.")

                    rc1, rc2 = st.columns(2)
                    with rc1:
                        report_date = st.date_input(
                            "Report Date", value=datetime.now().date(), key="summary_report_date",
                            help="Printed on the report header. Defaults to today."
                        )
                    with rc2:
                        city_name = st.text_input("Report Heading", value="Lucknow Nagar Nigam", key="summary_city_name")

                    cutoff = st.checkbox(
                        "Count only tickets raised on or before the report date",
                        value=False, key="summary_report_cutoff",
                        help="Off by default - the report covers every ticket in the uploaded file. "
                             "Tick this to cut the data off at the report date instead."
                    )

                    cat_table, zone_tables = build_summary_tables(
                        df_processed, as_of_date=report_date if cutoff else None
                    )

                    if cat_table.empty or cat_table['Raised'].sum() == 0:
                        st.warning("⚠️ No tickets fall within the selected reporting period.")
                    else:
                        st.markdown("#### Dispersed sources ticket resolution status")
                        cat_display = _add_total_row(cat_table, 'Category').rename(columns={
                            'Raised': 'Tickets raised', 'Closed': 'Tickets closed',
                            'Submit for Approval': 'Submit for approval', 'Pending': 'Tickets pending',
                            '% Closure': '% closure'
                        })
                        st.dataframe(cat_display, width="stretch", hide_index=True,
                                     column_config={"% closure": st.column_config.NumberColumn(format="%.2f%%")})

                        for category, zt in zone_tables.items():
                            st.markdown(f"#### {category} Ticket status")
                            st.dataframe(_add_total_row(zt, 'Zone'), width="stretch", hide_index=True,
                                         column_config={"% Closure": st.column_config.NumberColumn(format="%.2f%%")})

                        st.markdown("---")
                        dl1, dl2 = st.columns(2)
                        try:
                            pdf_bytes = build_summary_pdf(cat_table, zone_tables, report_date, city_name)
                            with dl1:
                                st.download_button(
                                    "📄 Download Report (PDF)",
                                    data=pdf_bytes,
                                    file_name=f"{city_name.replace(' ', '_')}_DSP_Report_{report_date.strftime('%Y%m%d')}.pdf",
                                    mime="application/pdf",
                                    type="primary"
                                )
                            with dl2:
                                qc_resolved = load_qc_resolved_l2(cat_map)
                                if qc_resolved is None:
                                    st.caption("ℹ️ Quality check data unavailable - the detailed report "
                                               "will be produced without the QC section.")
                                detailed_bytes = build_detailed_pdf(
                                    cat_table, zone_tables, report_date, city_name,
                                    qc_resolved=qc_resolved
                                )
                                st.download_button(
                                    "📘 Download Detailed Report (PDF)",
                                    data=detailed_bytes,
                                    file_name=f"{city_name.replace(' ', '_')}_DSP_Detailed_Report_"
                                              f"{report_date.strftime('%Y%m%d')}.pdf",
                                    mime="application/pdf"
                                )
                        except ImportError:
                            st.error("⚠️ PDF export needs the `reportlab` package. Add `reportlab` to requirements.txt and redeploy.")
                        except Exception as pdf_err:
                            st.error(f"⚠️ Could not build the PDF: {pdf_err}")

                elif st.session_state.current_view == "Surveyor Performance":
                    st.subheader("📝 Surveyor Performance & Operations")
                    
                    if COL_SURVEYOR in df_processed.columns:
                        view_df = df_processed[df_processed['Rationalised_Surveyor'] != 'IGNORED'].copy()
                        
                        st.markdown("### 🏆 Top Surveyors Overview")

                        # Which mapped surveyors actually appear in this upload, and which don't
                        mapped_names = sorted(set(surv_map.values()))
                        present_names = sorted(set(view_df['Rationalised_Surveyor'].dropna().unique()))
                        missing_names = [n for n in mapped_names if n not in present_names]
                        unmatched_raw = sorted(
                            df_processed.loc[df_processed['Rationalised_Surveyor'] == 'IGNORED', 'Raw_Surveyor']
                            .dropna().unique()
                        ) if 'Raw_Surveyor' in df_processed.columns else []

                        st.caption(f"{len(mapped_names)} surveyor(s) in the mapping sheet • "
                                   f"{len(present_names)} with tickets in this upload")
                        if missing_names or unmatched_raw:
                            with st.expander("ℹ️ Surveyor mapping check"):
                                if missing_names:
                                    st.write("**In the sheet but no tickets in this file:** " + ", ".join(missing_names))
                                if unmatched_raw:
                                    st.write(f"**{len(unmatched_raw)} app login name(s) not found in the sheet "
                                             "(counted as IGNORED):**")
                                    st.write(", ".join(unmatched_raw[:50]))
                                    st.caption("Add any of these to column A of the Surveyor sheet to include them.")

                        if all_years:
                            sy1, sy2 = st.columns([1, 1])
                            with sy1:
                                surveyor_year = st.selectbox("Select Year for Overview", all_years, key="surv_year")
                            with sy2:
                                min_tickets = st.number_input(
                                    "Minimum tickets to appear", min_value=1, value=1, step=1, key="surv_min_tickets",
                                    help="Surveyors below this count are hidden from the overview table. "
                                         "Set to 1 to show everyone who raised at least one ticket."
                                )
                            surveyor_df = view_df[view_df[COL_CREATED].dt.year == surveyor_year]
                            if not surveyor_df.empty:
                                user_ticket_counts = surveyor_df['Rationalised_Surveyor'].value_counts()
                                top_users = user_ticket_counts[user_ticket_counts >= min_tickets].index.tolist()
                                if top_users:
                                    top_surveyor_df = surveyor_df[surveyor_df['Rationalised_Surveyor'].isin(top_users)]
                                    surveyor_pivot = pd.crosstab(index=top_surveyor_df[COL_CREATED].dt.month, columns=top_surveyor_df['Rationalised_Surveyor'], margins=True, margins_name='**TOTAL**')
                                    surveyor_pivot.index = surveyor_pivot.index.map(lambda val: calendar.month_abbr[int(val)] if str(val).isdigit() or isinstance(val, (int, float)) else val)
                                    surveyor_pivot.index.name = "Month"
                                    st.dataframe(surveyor_pivot, width="stretch")
                                else:
                                    st.info(f"No mapped surveyor reached {min_tickets} ticket(s) in {surveyor_year}.")
                        
                        st.markdown("---")
                        st.markdown("### 🗓️ Days Worked in a Month")
                        try:
                            st.caption("Counts the distinct dates on which each surveyor raised at least one ticket.")

                            month_periods = sorted(view_df[COL_CREATED].dropna().dt.to_period('M').unique(), reverse=True)
                            if not month_periods:
                                st.info("No dated tickets available.")
                            else:
                                dm1, dm2 = st.columns(2)
                                with dm1:
                                    dw_year = st.selectbox(
                                        "Year", sorted({p.year for p in month_periods}, reverse=True),
                                        key="surv_days_year"
                                    )
                                with dm2:
                                    year_months = [p.month for p in month_periods if p.year == dw_year]
                                    dw_month = st.selectbox(
                                        "Month", year_months,
                                        format_func=lambda m: calendar.month_name[int(m)],
                                        key="surv_days_month"
                                    )

                                dw_df = view_df[
                                    (view_df[COL_CREATED].dt.year == dw_year)
                                    & (view_df[COL_CREATED].dt.month == dw_month)
                                ].copy()

                                if dw_df.empty:
                                    st.info(f"No tickets raised in {calendar.month_name[int(dw_month)]} {dw_year}.")
                                else:
                                    days_in_month = calendar.monthrange(int(dw_year), int(dw_month))[1]
                                    dw_df['SurveyDate'] = dw_df[COL_CREATED].dt.date

                                    days_table = (
                                        dw_df.groupby('Rationalised_Surveyor')
                                             .agg(**{'Days Worked': ('SurveyDate', 'nunique'),
                                                     'Tickets Raised': ('SurveyDate', 'size')})
                                             .reset_index()
                                             .rename(columns={'Rationalised_Surveyor': 'Surveyor Name'})
                                    )
                                    days_table['Avg Tickets / Day'] = (
                                        days_table['Tickets Raised'] / days_table['Days Worked']
                                    ).round(1)
                                    days_table = days_table.sort_values(
                                        ['Days Worked', 'Tickets Raised'], ascending=False
                                    ).reset_index(drop=True)
                                    days_table.index = days_table.index + 1

                                    dk1, dk2, dk3 = st.columns(3)
                                    dk1.metric("Surveyors Active", len(days_table))
                                    dk2.metric("Tickets Raised", f"{len(dw_df):,}")
                                    dk3.metric("Days in Month", days_in_month)

                                    # Productivity = tickets per surveyor per day worked, pooled
                                    # (total tickets / total surveyor-days), not a mean of rates.
                                    survey_days = dw_df['SurveyDate'].nunique()
                                    surveyor_days = int(days_table['Days Worked'].sum())
                                    dp1, dp2, dp3 = st.columns(3)
                                    dp1.metric("Survey Days in Month", survey_days,
                                               help="Distinct dates on which any surveyor raised a ticket.")
                                    dp2.metric("Avg Tickets / Surveyor / Day",
                                               f"{len(dw_df) / surveyor_days:.1f}" if surveyor_days else "–",
                                               help="Total tickets ÷ total surveyor-days worked.")
                                    dp3.metric("Avg Days Worked / Surveyor",
                                               f"{surveyor_days / len(days_table):.1f}" if len(days_table) else "–")

                                    st.dataframe(days_table, width="stretch")

                                    st.download_button(
                                        "⬇️ Download (CSV)",
                                        data=days_table.to_csv(index=False).encode('utf-8-sig'),
                                        file_name=f"days_worked_{dw_year}{int(dw_month):02d}.csv",
                                        mime="text/csv",
                                        key="surv_days_dl"
                                    )

                                    dw_inactive = sorted(
                                        set(view_df['Rationalised_Surveyor'].dropna().unique())
                                        - set(dw_df['Rationalised_Surveyor'].dropna().unique())
                                    )
                                    if dw_inactive:
                                        with st.expander(f"🚫 {len(dw_inactive)} surveyor(s) raised no tickets this month"):
                                            st.write(", ".join(dw_inactive))

                        except Exception as dw_err:
                            st.error(f"⚠️ Could not build the days-worked table: {dw_err}")

                        st.markdown("---")
                        st.markdown("### 🔍 Surveyor Deep Dive")
                        c1, c2 = st.columns(2)
                        with c1:
                            min_date = view_df[COL_CREATED].min().date()
                            max_date = view_df[COL_CREATED].max().date()
                            surv_dates = st.date_input("1. Select Date Range", value=(min_date, max_date), min_value=min_date, max_value=max_date, key="surv_dates")
                        with c2:
                            all_surveyors = sorted(view_df['Rationalised_Surveyor'].dropna().unique().tolist())
                            selected_surv = st.selectbox("2. Select Surveyor", ["Select a Surveyor..."] + all_surveyors)
                            
                        if len(surv_dates) == 2 and selected_surv != "Select a Surveyor...":
                            start_d, end_d = surv_dates
                            mask = ((view_df[COL_CREATED].dt.date >= start_d) & (view_df[COL_CREATED].dt.date <= end_d) & (view_df['Rationalised_Surveyor'] == selected_surv))
                            surv_filtered_df = view_df[mask].copy()
                            
                            if not surv_filtered_df.empty:
                                st.markdown(f"**Category-wise Tickets for {selected_surv}**")
                                cat_counts = surv_filtered_df['MainCategory'].value_counts().reset_index()
                                cat_counts.columns = ['Category', 'Tickets Raised']
                                cat_counts.index = cat_counts.index + 1
                                st.dataframe(cat_counts, width="stretch")
                                
                                st.markdown(f"**Detailed Tickets ({len(surv_filtered_df)} found)**")
                                raw_cols = [COL_TICKET_ID, COL_CREATED, COL_STATUS, COL_WARD, COL_ZONE, COL_BEFORE_IMG, COL_AFTER_IMG]
                                display_cols = [c for c in raw_cols if c in surv_filtered_df.columns]
                                
                                out_df = surv_filtered_df[display_cols].copy()
                                rename_mapping = {
                                    COL_TICKET_ID: "Ticket Number", COL_CREATED: "Raised Date", COL_STATUS: "Status",
                                    COL_WARD: "Ward", COL_ZONE: "Zone", COL_BEFORE_IMG: "Before Image", COL_AFTER_IMG: "After Image"
                                }
                                st.dataframe(out_df.rename(columns=rename_mapping), width="stretch", column_config={"Before Image": st.column_config.ImageColumn("Before Image"), "After Image": st.column_config.ImageColumn("After Image"), "Raised Date": st.column_config.DatetimeColumn("Raised Date", format="DD MMM YYYY, HH:mm")})
                            else:
                                st.info("No tickets found for this surveyor in the selected date range.")
                                
                        st.markdown("---")
                        st.markdown("### 📅 Ward Survey Schedule")
                        st.caption("Tracks the last ticket raised by an authorized surveyor in each ward and projects the next 30-day survey deadline.")
                        
                        if COL_ZONE in view_df.columns and COL_WARD in view_df.columns:
                            schedule_zone = st.selectbox("Select Zone for Schedule", ["All"] + sorted(view_df[COL_ZONE].dropna().unique().tolist()))
                            sched_df = view_df.copy()
                            if schedule_zone != "All": sched_df = sched_df[sched_df[COL_ZONE] == schedule_zone]
                                
                            if not sched_df.empty:
                                schedule_summary = sched_df.groupby(COL_WARD)[COL_CREATED].max().reset_index()
                                schedule_summary.columns = ['Ward', 'Last Survey Date']
                                schedule_summary['Next Survey Due Date'] = schedule_summary['Last Survey Date'] + pd.Timedelta(days=30)
                                schedule_summary = schedule_summary.sort_values('Next Survey Due Date', ascending=True).reset_index(drop=True)
                                schedule_summary.index = schedule_summary.index + 1
                                
                                st.dataframe(schedule_summary, width="stretch", column_config={"Last Survey Date": st.column_config.DateColumn("Last Survey Date", format="DD MMM YYYY"), "Next Survey Due Date": st.column_config.DateColumn("Next Survey Due Date", format="DD MMM YYYY")})
                            else:
                                st.warning("No ward data available for this zone.")

                elif st.session_state.current_view == "CAAQM Focus Survey":
                    st.subheader("🎯 CAAQM Focus Survey")
                    st.caption(f"Tickets located within {CAAQM_RADIUS_KM:g} km of each CAAQM station "
                               f"(stations read from the CAAQM tab of the mapping sheet).")

                    points, pts_msg = load_caaqm_points()
                    missing = [c for c in (COL_LAT, COL_LON) if c not in df_processed.columns]
                    if pts_msg:
                        st.warning(f"⚠️ {pts_msg}")
                    aqi_by_station = {}
                    if not points.empty:
                        aqi_by_station = render_caaqm_aqi_panel(points)
                        st.markdown("---")
                    if missing:
                        st.error(f"❌ This view needs the column(s) {', '.join(missing)} in the uploaded data "
                                 f"(ticket latitude / longitude).")
                    elif points.empty:
                        st.error("❌ No CAAQM stations available - check the CAAQM tab of the mapping sheet.")
                    else:
                        # --- Filters ---
                        fc1, fc2 = st.columns([2, 1])
                        with fc1:
                            min_d = df_processed[COL_CREATED].min()
                            max_d = df_processed[COL_CREATED].max()
                            caaqm_dates = st.date_input(
                                "Raised between", value=(min_d.date(), max_d.date()),
                                min_value=min_d.date(), max_value=max_d.date(), key="caaqm_dates")
                        with fc2:
                            caaqm_overlap = st.radio(
                                "Ticket inside two circles", ["Nearest station only", "Every station"],
                                key="caaqm_overlap",
                                help="Some circles overlap. 'Nearest station only' counts each ticket once; "
                                     "'Every station' counts it under each circle it falls in, so the station "
                                     "rows can add up to more than the unique-ticket total.")

                        c_df = df_processed
                        if isinstance(caaqm_dates, (list, tuple)) and len(caaqm_dates) == 2:
                            c_df = c_df[(c_df[COL_CREATED].dt.date >= caaqm_dates[0]) &
                                        (c_df[COL_CREATED].dt.date <= caaqm_dates[1])]

                        pairs, no_coords = tag_caaqm_tickets(c_df, points)
                        overlap_n = int(pairs.index[pairs.index.duplicated()].nunique())
                        in_df = pairs if caaqm_overlap == "Every station" else pairs[pairs['Nearest']]

                        m1, m2, m3, m4 = st.columns(4)
                        m1.metric("Tickets in period", f"{len(c_df):,}")
                        m2.metric("Inside a CAAQM circle", f"{pairs.index.nunique():,}")
                        m3.metric("In overlapping circles", f"{overlap_n:,}")
                        m4.metric("No usable coordinates", f"{no_coords:,}")
                        if no_coords:
                            st.caption(f"⚠️ {no_coords:,} ticket(s) have blank, zero or invalid "
                                       f"{COL_LAT}/{COL_LON} and could not be placed.")

                        if in_df.empty:
                            st.info("No tickets fall within any CAAQM circle for this period.")
                        else:
                            # --- 1. Station summary ---
                            st.markdown("##### 📍 Tickets by CAAQM Station")
                            station_tbl = generate_pivot_summary(in_df, 'CAAQM_Station', "ALL STATIONS TOTAL", show_avg_time=True)
                            # Keep stations in sheet order, and show stations with zero tickets too
                            body = station_tbl.iloc[:-1].reindex(points['Station'])
                            count_cols = [c for c in body.columns if c != 'Avg Closure Time (Days)']
                            body[count_cols] = body[count_cols].fillna(0)
                            station_tbl = pd.concat([body, station_tbl.iloc[[-1]]])
                            station_tbl.index.name = 'CAAQM Station'
                            display_with_fixed_footer(station_tbl)
                            if caaqm_overlap == "Every station" and overlap_n:
                                st.caption("Total row counts a ticket once per circle it falls in.")

                            # --- PDF report (built on request: it downloads map tiles) ---
                            if isinstance(caaqm_dates, (list, tuple)) and len(caaqm_dates) == 2:
                                period_label = (f"{_format_report_date(caaqm_dates[0])} to "
                                                f"{_format_report_date(caaqm_dates[1])}")
                            else:
                                period_label = "(all dates)"
                            pdf_sig = (period_label, caaqm_overlap, len(in_df),
                                       int(pd.util.hash_pandas_object(
                                           in_df[['CAAQM_Station', 'StatusBucket']], index=True).sum()))
                            pc1, pc2, _ = st.columns([1.3, 1.3, 2])
                            if pc1.button("📄 Prepare Focus Survey PDF", key="caaqm_pdf_build",
                                          help="Overall status, then each station's map and zone-wise "
                                               "subcategory tables. Follows the date range and overlap "
                                               "setting above."):
                                try:
                                    with st.spinner("Building report and drawing station maps..."):
                                        st.session_state["caaqm_pdf"] = (pdf_sig, build_caaqm_pdf(
                                            in_df, points, period_label, caaqm_overlap, no_coords,
                                            int(pairs.index.nunique())))
                                except ImportError as imp_err:
                                    st.error(f"❌ The PDF needs a package that isn't installed ({imp_err}). "
                                             f"Check requirements.txt has reportlab, matplotlib and staticmap.")
                                except Exception as pdf_err:
                                    st.error(f"❌ Could not build the Focus Survey PDF: {pdf_err}")
                            saved_pdf = st.session_state.get("caaqm_pdf")
                            if saved_pdf and saved_pdf[0] == pdf_sig:
                                pc2.download_button(
                                    "⬇️ Download Focus Survey PDF", data=saved_pdf[1],
                                    file_name=f"Lucknow_CAAQM_Focus_Survey_{datetime.now():%Y%m%d}.pdf",
                                    mime="application/pdf", type="primary", key="caaqm_pdf_dl")
                            elif saved_pdf:
                                pc2.caption("Filters changed - prepare the PDF again.")

                            # --- 2. Drill-down per station ---
                            st.markdown("<br>", unsafe_allow_html=True)
                            st.markdown("##### 📋 Station Drill-Down")
                            dc1, dc2, dc3, dc4 = st.columns([2, 1.3, 1.7, 2])
                            with dc1:
                                sel_station = st.selectbox("Select CAAQM Station",
                                                           ["All Stations"] + points['Station'].tolist(), key="caaqm_station")
                            with dc2:
                                sel_cat = st.selectbox("Main Category", ["All"] + main_categories, key="caaqm_cat")
                            with dc3:
                                # Only subcategories that occur for the chosen station + category
                                sub_src = in_df if sel_station == "All Stations" else in_df[in_df['CAAQM_Station'] == sel_station]
                                if sel_cat != "All":
                                    sub_src = sub_src[sub_src['MainCategory'] == sel_cat]
                                sub_opts = ["All"] + sorted(sub_src['Subcategory_Clean'].dropna().unique().tolist())
                                if st.session_state.get("caaqm_subcat") not in sub_opts:
                                    st.session_state["caaqm_subcat"] = "All"   # previous pick no longer applies
                                sel_subcat = st.selectbox("Subcategory", sub_opts, key="caaqm_subcat")
                            with dc4:
                                sel_status = st.multiselect("Status", STATUS_COLUMNS, default=STATUS_COLUMNS,
                                                            key="caaqm_status",
                                                            help="Leave all selected to see every ticket.")

                            st_df = in_df if sel_station == "All Stations" else in_df[in_df['CAAQM_Station'] == sel_station]
                            if sel_station == "All Stations":
                                # one row per ticket, so a ticket in two circles isn't double counted here
                                st_df = st_df[~st_df.index.duplicated()]
                            if sel_cat != "All":
                                st_df = st_df[st_df['MainCategory'] == sel_cat]
                            if sel_subcat != "All":
                                st_df = st_df[st_df['Subcategory_Clean'] == sel_subcat]
                            st_df = st_df[st_df['StatusBucket'].isin(sel_status)]

                            if not sel_status:
                                st.warning("Select at least one status.")
                            elif st_df.empty:
                                st.warning("No tickets for this selection.")
                            else:
                                tab_map, tab_sub, tab_zone, tab_ward, tab_list = st.tabs(
                                    ["🗺️ Map", "By Subcategory", "By Zone", "By Ward", "Ticket List"])
                                with tab_map:
                                    try:
                                        map_html = build_caaqm_map_html(st_df, points, sel_station,
                                                                        aqi_by_station=aqi_by_station)
                                        embed_html(map_html, height=620)
                                        st.caption("🔴 Open · 🟠 Submit for Approval · 🟢 Resolved / Closed. "
                                                   "Click a dot for ticket details; use the layer box (top right) "
                                                   "to hide statuses.")
                                    except ImportError:
                                        st.error("❌ The map needs the `folium` package - add it to requirements.txt.")
                                with tab_sub:
                                    display_with_fixed_footer(generate_pivot_summary(
                                        st_df, 'Subcategory_Clean', f"{sel_station} Total", show_avg_time=True))
                                with tab_zone:
                                    if COL_ZONE in st_df.columns:
                                        zt = generate_pivot_summary(st_df, COL_ZONE, f"{sel_station} Total", show_avg_time=True)
                                        body = zt.iloc[:-1]
                                        body = body.loc[sorted(body.index, key=_natural_zone_key)]
                                        display_with_fixed_footer(pd.concat([body, zt.iloc[[-1]]]))
                                    else:
                                        st.error(f"Column '{COL_ZONE}' is missing from the uploaded data.")
                                with tab_ward:
                                    if COL_WARD in st_df.columns:
                                        display_with_fixed_footer(generate_pivot_summary(
                                            st_df, COL_WARD, f"{sel_station} Total", show_avg_time=True))
                                    else:
                                        st.error(f"Column '{COL_WARD}' is missing from the uploaded data.")
                                with tab_list:
                                    list_cols = [COL_TICKET_ID, 'CAAQM_Station', 'Distance_km', COL_CREATED, COL_STATUS,
                                                 'MainCategory', 'Subcategory_Clean', COL_ZONE, COL_WARD, COL_LAT, COL_LON]
                                    out_df = st_df[[c for c in list_cols if c in st_df.columns]].rename(columns={
                                        COL_TICKET_ID: "Ticket Number", 'CAAQM_Station': "CAAQM Station",
                                        'Distance_km': "Distance (km)", COL_CREATED: "Raised Date", COL_STATUS: "Status",
                                        'MainCategory': "Category", 'Subcategory_Clean': "Subcategory",
                                        COL_ZONE: "Zone", COL_WARD: "Ward"})
                                    out_df = out_df.sort_values(["CAAQM Station", "Distance (km)"]).reset_index(drop=True)
                                    out_df.index = out_df.index + 1
                                    st.dataframe(out_df, width="stretch", column_config={
                                        "Raised Date": st.column_config.DatetimeColumn("Raised Date", format="DD MMM YYYY")})
                                    safe_name = re.sub(r'[^A-Za-z0-9]+', '_', sel_station).strip('_').lower()
                                    st.download_button(
                                        "⬇️ Download tickets (CSV)",
                                        data=out_df.to_csv(index=False).encode('utf-8-sig'),
                                        file_name=f"caaqm_{safe_name}_tickets.csv",
                                        mime="text/csv", key="caaqm_dl")

            except Exception as e:
                st.error(f"❌ Error: {str(e)}")
                st.exception(e)
        else:
            st.info("👆 Please upload the Data file in the sidebar to begin.")

if __name__ == "__main__":
    main()