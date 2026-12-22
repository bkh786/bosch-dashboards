#!/usr/bin/env python3
"""
Automated Data Synchronizer for Bosch Dashboards:
1. Program Performance Dashboard (index.html, data.json from 'vm_rank_report')
2. QC Performance Dashboard (qc.html, data_qc.json from 'QC Tracker')
Downloads latest live datasets directly from SharePoint export URLs,
embeds parsed structured datasets into index.html and qc.html,
and optionally pushes updates to GitHub.
"""

import urllib.request
import http.cookiejar
from pyxlsb import open_workbook
import openpyxl
import io
import json
import datetime
import os
import subprocess
import sys

SHAREPOINT_PROGRAM_URL = "https://teamchannelplay-my.sharepoint.com/:x:/g/personal/bikash_roy1_channelplay_in/IQC5rvkJBy1dRYzVkAjdHFo6AaOSY7IoFmC7EVtBuJZzCAA?e=u5PYBz&download=1"
SHAREPOINT_QC_URL = "https://teamchannelplay-my.sharepoint.com/:x:/g/personal/bikash_roy1_channelplay_in/IQDvQ_YpN5ZKQoyoPYtSEiPeAQXU4oOQqunN3wp0jnjdBX0?e=IiKb9c&download=1"

PROGRAM_LOCAL_FALLBACKS = [
    "/Users/bikash/Library/CloudStorage/OneDrive-ChannelplayLimited/My Laptop/0 Active Projects/Bosch VM/Dashboard Data/Downloads/Bosch AOM's Report Aug'26.xlsb",
    "/Users/bikash/Downloads/Bosch AOM's Report Aug'26.xlsb",
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "Bosch AOM's Report Aug'26.xlsb")
]

QC_LOCAL_FALLBACKS = [
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "qc_download.xlsx"),
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "QC_Tracker.xlsx")
]

def get_opener():
    cookie_jar = http.cookiejar.CookieJar()
    return urllib.request.build_opener(
        urllib.request.HTTPCookieProcessor(cookie_jar),
        urllib.request.HTTPRedirectHandler
    )

def fetch_url(url, fallback_paths, label="dataset"):
    print(f"Fetching latest {label} from SharePoint...")
    opener = get_opener()
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36"}
    )
    try:
        data = opener.open(req, timeout=45).read()
        if len(data) > 3000:
            print(f"✓ Downloaded {len(data):,} bytes for {label}")
            return io.BytesIO(data)
    except Exception as e:
        print(f"SharePoint fetch failed for {label}: {e}. Checking local fallbacks...")

    for path in fallback_paths:
        if os.path.exists(path):
            print(f"✓ Using local fallback for {label}: {path}")
            with open(path, "rb") as f:
                return io.BytesIO(f.read())

    print(f"⚠️ Could not download {label} or locate local fallback file.")
    return None

def extract_date_from_val(val):
    if val is None:
        return None
    # Excel serial date (float/int roughly between 2000 and 2080)
    if isinstance(val, (int, float)) and 35000 <= val <= 65000:
        d = datetime.date(1899, 12, 30) + datetime.timedelta(days=int(val))
        return d.strftime("%d %b %Y")
    if isinstance(val, (datetime.datetime, datetime.date)):
        return val.strftime("%d %b %Y")
    val_str = str(val).strip()
    if not val_str:
        return None
    for fmt in ("%d-%b-%y", "%d-%b-%Y", "%d/%m/%Y", "%Y-%m-%d", "%d %b %Y", "%d-%m-%Y"):
        try:
            return datetime.datetime.strptime(val_str, fmt).strftime("%d %b %Y")
        except ValueError:
            pass
    return val_str

# ----------------- 1. PROGRAM DATA PARSING -----------------
def parse_program_dataset(wb_stream):
    with open_workbook(wb_stream) as wb:
        sheet_name = "vm_rank_report" if "vm_rank_report" in wb.sheets else wb.sheets[0]
        print(f"Reading sheet: {sheet_name}")
        with wb.get_sheet(sheet_name) as s:
            rows = list(s.rows())

    if len(rows) < 2:
        raise ValueError("Sheet does not contain enough rows.")

    # Dynamically extract 'Data Updated Upto' date and 'currentMonth' from Row 0, Cell A1
    _now = datetime.datetime.now()
    data_updated_upto = _now.strftime("%d %b %Y")
    current_month = _now.strftime("%b'%y")
    if rows and len(rows) > 0 and len(rows[0]) > 0:
        cell_val = rows[0][0].v
        parsed_date = extract_date_from_val(cell_val)
        if parsed_date:
            data_updated_upto = parsed_date
            print(f"✓ Detected master data update date: {data_updated_upto}")

        if isinstance(cell_val, (int, float)) and 35000 <= cell_val <= 65000:
            d = datetime.date(1899, 12, 30) + datetime.timedelta(days=int(cell_val))
            current_month = d.strftime("%b'%y")
        elif isinstance(cell_val, (datetime.datetime, datetime.date)):
            current_month = cell_val.strftime("%b'%y")
        elif isinstance(cell_val, str):
            for fmt in ("%d-%b-%y", "%d-%b-%Y", "%d/%m/%Y", "%Y-%m-%d", "%d %b %Y", "%d-%m-%Y"):
                try:
                    d = datetime.datetime.strptime(cell_val.strip(), fmt)
                    current_month = d.strftime("%b'%y")
                    break
                except ValueError:
                    pass
    print(f"✓ Derived current month from A1: {current_month}")

    header_row = [cell.v for cell in rows[1]]
    rank_indices = [i for i, h in enumerate(header_row) if h and str(h).strip().lower() == 'rank']
    vm_col_end = rank_indices[0] + 1 if rank_indices else len(header_row)
    headers = header_row[:vm_col_end]
    vm_records = []

    for r in rows[2:]:
        vals = [cell.v for cell in r[:vm_col_end]]
        if len(vals) > 4 and vals[0] and (vals[3] or vals[4]):
            rec = {}
            for idx, h in enumerate(headers):
                if h:
                    v = vals[idx] if idx < len(vals) else None
                    rec[h] = v
                    if "unproductive visit" in str(h).lower():
                        if "%" in str(h):
                            rec["Productive Visit %"] = v
                        else:
                            rec["Productive Visits"] = v
            vm_records.append(rec)

    # Sort records: preserve Rank if available
    vm_records.sort(key=lambda x: (x.get('Rank') if x.get('Rank') is not None else 999))

    # Verify current_month matches values in data, fallback to first month if needed
    distinct_months = [r.get('Month') for r in vm_records if r.get('Month')]
    if current_month not in distinct_months and distinct_months:
        current_month = distinct_months[0]

    # Calculate AOM records for the current month for baseline/fallback summaries
    curr_month_vms = [r for r in vm_records if r.get('Month') == current_month] or vm_records

    aom_base_towns = {
        'Irfan Ali': 'Hyderabad',
        'Najeeb Hydrose': 'Cochin',
        'Pratik Kumar  Pandey': 'Delhi',
        'Pratik Kumar Pandey': 'Delhi',
        'Danish Khan': 'Mumbai'
    }
    aom_dict = {}
    for r in curr_month_vms:
        aom = r.get('AOM Name')
        if not aom:
            continue
        if aom not in aom_dict:
            aom_dict[aom] = {
                'Aom Name': aom,
                'Base Town': aom_base_towns.get(aom, r.get('Base Town', '--')),
                'cov_tgt': 0, 'cov_ach': 0,
                'cata_tgt': 0, 'cata_ach': 0,
                'md_tgt': 0, 'md_ach': 0,
                'visits_ach': 0,
                'adh_sum': 0,
                'final_sum': 0,
                'count': 0
            }
        acc = aom_dict[aom]
        acc['count'] += 1
        acc['cov_tgt'] += float(r.get('Coverage Target') or 0)
        acc['cov_ach'] += float(r.get('Coverage Achievement') or 0)
        acc['cata_tgt'] += float(r.get('Cat A Target') or 0)
        acc['cata_ach'] += float(r.get('Cat A 1st visit') or 0)
        acc['md_tgt'] += float(r.get('Target Man-days') or 0)
        acc['md_ach'] += float(r.get('Man-days Achieved') or 0)
        acc['visits_ach'] += float(r.get('Visits Achieved') or 0)
        acc['adh_sum'] += float(r.get('First Visit Time Adherence (11:30 AM)') or 0)
        acc['final_sum'] += float(r.get('Final Achievement') or 0)

    aom_records = []
    for aom, acc in aom_dict.items():
        n = acc['count'] or 1
        cov_pct = acc['cov_ach'] / acc['cov_tgt'] if acc['cov_tgt'] else 0
        cata_pct = acc['cata_ach'] / acc['cata_tgt'] if acc['cata_tgt'] else 0
        md_pct = acc['md_ach'] / acc['md_tgt'] if acc['md_tgt'] else 0
        prod = acc['visits_ach'] / acc['md_ach'] if acc['md_ach'] else 0
        adh = acc['adh_sum'] / n
        final_ach = acc['final_sum'] / n
        aom_records.append({
            'Aom Name': aom,
            'Base Town': acc['Base Town'],
            'Coverage %': cov_pct,
            'Cat A Coverage': cata_pct,
            'Achi Mandays %': md_pct,
            'Productivity': prod,
            'First Visit Time Adherence (11:30 AM)': adh,
            'Final Achievement': final_ach
        })

    aom_records.sort(key=lambda x: x['Final Achievement'], reverse=True)
    for idx, item in enumerate(aom_records):
        item['Rank'] = idx + 1

    return {
        "lastSynced": datetime.datetime.now().strftime("%d %b %Y, %I:%M %p"),
        "timestamp": datetime.datetime.now().isoformat(),
        "dataUpdatedUpto": data_updated_upto,
        "currentMonth": current_month,
        "totalVMs": len(curr_month_vms),
        "totalAOMs": len(aom_records),
        "vms": vm_records,
        "aoms": aom_records
    }

# ----------------- 2. QC DATA PARSING -----------------
def parse_qc_dataset(wb_stream):
    wb = openpyxl.load_workbook(wb_stream, data_only=True)
    target_sheet_name = None
    for name in wb.sheetnames:
        if "qc tracker" in name.lower() or "qc" in name.lower():
            target_sheet_name = name
            break
    if not target_sheet_name:
        target_sheet_name = wb.sheetnames[0]

    print(f"Reading QC sheet: {target_sheet_name}")
    sheet = wb[target_sheet_name]

    def serialize_val(v):
        if isinstance(v, (datetime.date, datetime.datetime)):
            return v.strftime('%Y-%m-%d')
        return v

    rows = []
    for r in range(1, sheet.max_row + 1):
        row_vals = [serialize_val(sheet.cell(r, c).value) for c in range(1, sheet.max_column + 1)]
        if any(x is not None for x in row_vals):
            rows.append(row_vals)

    return rows

# ----------------- 2B. PJP HEATMAP DATA PARSING -----------------
def _norm_str(v):
    if v is None:
        return ""
    return " ".join(str(v).replace("\u00a0", " ").split()).strip()

def _code_str(v):
    if v is None or v == "":
        return ""
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    s = str(v).strip()
    if s.endswith(".0") and s[:-2].isdigit():
        return s[:-2]
    return s

def _num_val(v):
    if v is None or v == "":
        return 0
    try:
        f = float(v)
        return int(f) if f.is_integer() else round(f, 2)
    except Exception:
        return 0

def _xl_date_str(v):
    if v is None or v == "":
        return ""
    if isinstance(v, (int, float)) and 35000 <= v <= 65000:
        d = datetime.date(1899, 12, 30) + datetime.timedelta(days=int(v))
        return d.strftime("%d-%m-%Y")
    if isinstance(v, (datetime.datetime, datetime.date)):
        return v.strftime("%d-%m-%Y")
    return _norm_str(v)

def _norm_sub_region(raw):
    s = _norm_str(raw)
    if s.lower() == "south2":
        return "South 2"
    if s.lower() == "south1":
        return "South 1"
    return s

def _norm_coverage_status(raw):
    s = _norm_str(raw)
    low = s.lower()
    if low == "covered":
        return "Covered"
    if low in ("visit pending", "pending"):
        return "Visit Pending"
    return s or "Visit Pending"

def parse_pjp_dataset(wb_stream):
    wb_stream.seek(0)
    with open_workbook(wb_stream) as wb:
        pjp_sheet = next((s for s in wb.sheets if s.strip().lower() == "pjp"), None)
        if not pjp_sheet:
            raise ValueError(f"Could not find 'PJP' sheet in workbook. Available sheets: {wb.sheets}")
        print(f"Reading PJP sheet: {pjp_sheet}")
        with wb.get_sheet(pjp_sheet) as s:
            rows = list(s.rows())

    if len(rows) < 2:
        raise ValueError("PJP sheet does not contain enough rows.")

    headers = [_norm_str(c.v) for c in rows[0]]
    header_lower = [h.lower() for h in headers]

    def find_col(*candidates):
        for cand in candidates:
            c_low = cand.lower()
            if c_low in header_lower:
                return header_lower.index(c_low)
        return -1

    idx_ch = find_col("channel name", "channel")
    idx_sc = find_col("store code")
    idx_csc = find_col("client store code")
    idx_sn = find_col("store name")
    idx_addr = find_col("store address")
    idx_ct = find_col("city", "store city")
    idx_cls = find_col("store classification", "classification")
    idx_st = find_col("state", "store state")
    idx_sr = find_col("sub region", "sub-region", "region")
    idx_cat = find_col("category name", "category")
    idx_sop = find_col("sop")
    idx_vm = find_col("vm name")
    idx_vb = find_col("vm base")
    idx_aom = find_col("aom name", "aom")
    idx_ps = find_col("planning status")
    idx_cs = find_col("coverage status", "visit status")
    idx_tv = find_col("total visit", "total visits")
    idx_stgt = find_col("sop target")
    idx_bt = find_col("bt/upc", "bf/upc")
    idx_vd = find_col("visit dates", "visit date")
    idx_pd1 = find_col("plan date 1")
    idx_pd2 = find_col("plan date 2")
    idx_lat = find_col("latitude", "lattitude")
    idx_lng = find_col("longitude", "longtitude")

    if idx_lat < 0 or idx_lng < 0:
        raise ValueError(f"Could not find Latitude/Longitude columns in PJP sheet. Headers: {headers}")

    def cell_at(vals, idx):
        return vals[idx] if (0 <= idx < len(vals)) else None

    plotted = []
    total_stores = 0
    skipped_coords = 0

    for r in rows[1:]:
        vals = [c.v for c in r]
        if not any(v is not None and str(v).strip() != "" for v in vals):
            continue

        sn = _norm_str(cell_at(vals, idx_sn))
        sc = _code_str(cell_at(vals, idx_sc))
        csc = _code_str(cell_at(vals, idx_csc))
        if not sn and not sc and not csc:
            continue

        total_stores += 1

        raw_lat = cell_at(vals, idx_lat)
        raw_lng = cell_at(vals, idx_lng)
        try:
            lat = float(raw_lat)
            lng = float(raw_lng)
            if (lat == 0 and lng == 0) or not (6.0 <= lat <= 38.0 and 68.0 <= lng <= 98.0):
                skipped_coords += 1
                continue
        except (TypeError, ValueError):
            skipped_coords += 1
            continue

        plotted.append({
            "ch": _norm_str(cell_at(vals, idx_ch)),
            "sc": sc,
            "csc": csc,
            "sn": sn,
            "addr": _norm_str(cell_at(vals, idx_addr)),
            "ct": _norm_str(cell_at(vals, idx_ct)),
            "cls": _norm_str(cell_at(vals, idx_cls)),
            "st": _norm_str(cell_at(vals, idx_st)),
            "sr": _norm_sub_region(cell_at(vals, idx_sr)),
            "cat": _norm_str(cell_at(vals, idx_cat)),
            "sop": _num_val(cell_at(vals, idx_sop)),
            "vm": _norm_str(cell_at(vals, idx_vm)),
            "vb": _norm_str(cell_at(vals, idx_vb)),
            "aom": _norm_str(cell_at(vals, idx_aom)),
            "ps": _norm_str(cell_at(vals, idx_ps)),
            "cs": _norm_coverage_status(cell_at(vals, idx_cs)),
            "tv": _num_val(cell_at(vals, idx_tv)),
            "stgt": _num_val(cell_at(vals, idx_stgt)),
            "bt": _norm_str(cell_at(vals, idx_bt)),
            "vd": _xl_date_str(cell_at(vals, idx_vd)),
            "pd1": _xl_date_str(cell_at(vals, idx_pd1)),
            "pd2": _xl_date_str(cell_at(vals, idx_pd2)),
            "lat": round(lat, 6),
            "lng": round(lng, 6),
        })

    return {
        "meta": {
            "preFiltered": True,
            "sheetName": pjp_sheet,
            "totalStores": total_stores,
            "plottedStores": len(plotted),
            "skippedCoords": skipped_coords,
            "syncedAt": datetime.datetime.now().strftime("%d %b %Y, %I:%M %p"),
        },
        "rows": plotted,
    }


# ----------------- 2C. MVT FIELD ROUTE MAP DATA PARSING -----------------
def _parse_lat_lng_pair(raw_lat, raw_lng, raw_combined=None):
    lat = None
    lng = None
    if raw_lat not in (None, "") and raw_lng not in (None, ""):
        try:
            lat = float(str(raw_lat).strip())
            lng = float(str(raw_lng).strip())
        except (TypeError, ValueError):
            lat = lng = None
    if (lat is None or lng is None) and raw_combined not in (None, ""):
        s = str(raw_combined).strip()
        import re
        parts = [p for p in re.split(r"[\s,;]+", s) if p]
        if len(parts) >= 2:
            try:
                lat = float(parts[0])
                lng = float(parts[1])
            except (TypeError, ValueError):
                lat = lng = None
    if lat is None or lng is None:
        return None
    if (lat == 0 and lng == 0) or not (6.0 <= lat <= 38.0 and 68.0 <= lng <= 98.0):
        return None
    return (round(lat, 6), round(lng, 6))


def _parse_mvt_date(val):
    """Return (iso_date 'YYYY-MM-DD', display_date 'DD MMM YYYY') or (None, None)."""
    if val is None or val == "":
        return (None, None)
    if isinstance(val, (int, float)) and 35000 <= val <= 65000:
        d = datetime.date(1899, 12, 30) + datetime.timedelta(days=int(val))
        return (d.strftime("%Y-%m-%d"), d.strftime("%d %b %Y"))
    if isinstance(val, (datetime.datetime, datetime.date)):
        return (val.strftime("%Y-%m-%d"), val.strftime("%d %b %Y"))
    s = _norm_str(val)
    if not s:
        return (None, None)
    # Strip time part if combined
    date_part = s.split(",")[0].split(" ")[0].strip()
    for fmt in ("%d/%m/%Y", "%d-%m-%Y", "%Y-%m-%d", "%d-%b-%Y", "%d-%b-%y", "%m/%d/%Y", "%d.%m.%Y"):
        try:
            d = datetime.datetime.strptime(date_part, fmt)
            return (d.strftime("%Y-%m-%d"), d.strftime("%d %b %Y"))
        except ValueError:
            pass
    return (None, None)


def _parse_mvt_time(val):
    """Return (seconds_of_day int, display_hm 'HH:MM AM', display_hms 'HH:MM:SS AM') or (None, '', '')."""
    if val is None or val == "":
        return (None, "", "")
    if isinstance(val, (int, float)):
        frac = float(val) % 1.0
        if frac == 0 and float(val) >= 1:
            return (None, "", "")
        total_sec = int(round(frac * 86400)) % 86400
        h, rem = divmod(total_sec, 3600)
        m, sec = divmod(rem, 60)
        t = datetime.time(h, m, sec)
        return (total_sec, t.strftime("%I:%M %p"), t.strftime("%I:%M:%S %p"))
    if isinstance(val, datetime.datetime):
        total_sec = val.hour * 3600 + val.minute * 60 + val.second
        return (total_sec, val.strftime("%I:%M %p"), val.strftime("%I:%M:%S %p"))
    if isinstance(val, datetime.time):
        total_sec = val.hour * 3600 + val.minute * 60 + val.second
        return (total_sec, val.strftime("%I:%M %p"), val.strftime("%I:%M:%S %p"))

    s = _norm_str(val)
    if not s:
        return (None, "", "")
    import re
    # Extract time token like "9:22:34 am" or "09:22 AM" or "14:35:10"
    m = re.search(r"(\d{1,2}):(\d{2})(?::(\d{2}))?\s*(am|pm)?", s, re.IGNORECASE)
    if not m:
        return (None, "", "")
    h = int(m.group(1))
    mi = int(m.group(2))
    sec = int(m.group(3) or 0)
    ampm = (m.group(4) or "").lower()
    if ampm == "pm" and h < 12:
        h += 12
    elif ampm == "am" and h == 12:
        h = 0
    if not (0 <= h <= 23 and 0 <= mi <= 59 and 0 <= sec <= 59):
        return (None, "", "")
    total_sec = h * 3600 + mi * 60 + sec
    t = datetime.time(h, mi, sec)
    return (total_sec, t.strftime("%I:%M %p"), t.strftime("%I:%M:%S %p"))


def _norm_visit_status(raw_vs, raw_ci_status=""):
    s = _norm_str(raw_vs).lower()
    ci = _norm_str(raw_ci_status).lower()
    if s in ("productive", "done", "visited", "completed", "covered"):
        return "Productive"
    if s in ("unproductive", "not done", "skipped", "missed", "not visited", "closed"):
        return "Unproductive"
    if ci == "visited":
        return "Productive"
    if ci == "skipped":
        return "Unproductive"
    return _norm_str(raw_vs) or "Other"


def parse_mvt_dataset(wb_stream):
    wb_stream.seek(0)
    with open_workbook(wb_stream) as wb:
        mvt_sheet = next((s for s in wb.sheets if s.strip().lower() == "mvt"), None)
        if not mvt_sheet:
            raise ValueError(f"Could not find 'MVT' sheet in workbook. Available sheets: {wb.sheets}")
        print(f"Reading MVT sheet: {mvt_sheet}")
        with wb.get_sheet(mvt_sheet) as s:
            mvt_rows = list(s.rows())

        # Optional PJP lookup for coordinate enrichment and hierarchy (AOM, VM Base, Branch/Sub Region)
        pjp_by_sc = {}
        pjp_by_csc = {}
        pjp_by_vm = {}
        pjp_sheet = next((s for s in wb.sheets if s.strip().lower() == "pjp"), None)
        if pjp_sheet:
            with wb.get_sheet(pjp_sheet) as ps:
                p_rows = list(ps.rows())
            if len(p_rows) > 1:
                ph = [_norm_str(c.v).lower() for c in p_rows[0]]
                def pcol(*names):
                    for n in names:
                        if n.lower() in ph:
                            return ph.index(n.lower())
                    return -1
                p_sc = pcol("store code")
                p_csc = pcol("client store code")
                p_lat = pcol("latitude", "lattitude")
                p_lng = pcol("longitude", "longtitude")
                p_aom = pcol("aom name", "aom")
                p_vb = pcol("vm base")
                p_vm = pcol("vm name")
                p_sr = pcol("sub region", "sub-region", "branch")
                p_addr = pcol("store address")
                p_cat = pcol("category name", "category")
                for pr in p_rows[1:]:
                    pv = [c.v for c in pr]
                    def pget(idx):
                        return pv[idx] if (0 <= idx < len(pv)) else None
                    coords = _parse_lat_lng_pair(pget(p_lat), pget(p_lng))
                    info = {
                        "lat": coords[0] if coords else None,
                        "lng": coords[1] if coords else None,
                        "aom": _norm_str(pget(p_aom)),
                        "vb": _norm_str(pget(p_vb)),
                        "br": _norm_sub_region(pget(p_sr)),
                        "addr": _norm_str(pget(p_addr)),
                        "cat": _norm_str(pget(p_cat)),
                    }
                    sc = _code_str(pget(p_sc))
                    csc = _code_str(pget(p_csc))
                    vm = _norm_str(pget(p_vm)).lower()
                    if sc and sc not in pjp_by_sc:
                        pjp_by_sc[sc] = info
                    if csc and csc not in pjp_by_csc:
                        pjp_by_csc[csc] = info
                    if vm and vm not in pjp_by_vm:
                        pjp_by_vm[vm] = info

    if len(mvt_rows) < 2:
        raise ValueError("MVT sheet does not contain enough rows.")

    headers = [_norm_str(c.v) for c in mvt_rows[0]]
    header_lower = [h.lower() for h in headers]

    def find_col(*candidates):
        for cand in candidates:
            c_low = cand.lower()
            if c_low in header_lower:
                return header_lower.index(c_low)
        for cand in candidates:
            c_low = cand.lower()
            for idx, h in enumerate(header_lower):
                if c_low in h:
                    return idx
        return -1

    idx_dt = find_col("visit date", "date")
    idx_sn = find_col("store name")
    idx_sc = find_col("store code")
    idx_csc = find_col("client store code", "shop code")
    idx_ct = find_col("store city", "city")
    idx_st = find_col("store state", "state")
    idx_zn = find_col("zone")
    idx_br = find_col("branch", "sub region", "sub-region")
    idx_ch = find_col("channel type", "channel")
    idx_cat = find_col("store category", "store type", "category")
    idx_subcat = find_col("store sub category", "sub category")
    idx_un = find_col("user name", "visitor", "vm name")
    idx_uc = find_col("user code", "visimax code")
    idx_vb = find_col("vm base")
    idx_aom = find_col("aom name", "aom")
    idx_tmm = find_col("tmm mapping", "tmm")
    idx_cis = find_col("check-in status", "checkin status")
    idx_pl = find_col("planned / unplanned", "planned")
    idx_rmk = find_col("no check-in remarks", "remarks")
    idx_ci = find_col("check-in time", "visit check-in time", "checkin time", "check-in", "timestamp")
    idx_co = find_col("check-out time", "checkout time", "check-out", "checkout")
    idx_dur = find_col("duration (min)", "duration")
    idx_vs = find_col("visit status")
    idx_dc = find_col("display count")
    idx_lat = find_col("check-in latitude", "latitude", "lattitude")
    idx_lng = find_col("check-in longitude", "longitude", "longtitude")
    idx_slat = find_col("store latitude")
    idx_slng = find_col("store longitude")
    idx_ll = find_col("lat long", "latitude/longitude", "lat/long", "lat_long", "coordinates")

    def cell_at(vals, idx):
        return vals[idx] if (0 <= idx < len(vals)) else None

    visits = []
    total_rows = 0
    skipped_coords = 0
    enriched_from_pjp = 0

    for r in mvt_rows[1:]:
        vals = [c.v for c in r]
        if not any(v is not None and str(v).strip() != "" for v in vals):
            continue

        un = _norm_str(cell_at(vals, idx_un))
        sn = _norm_str(cell_at(vals, idx_sn))
        if not un or not sn:
            continue

        total_rows += 1
        sc = _code_str(cell_at(vals, idx_sc))
        csc = _code_str(cell_at(vals, idx_csc))

        iso_dt, dt_label = _parse_mvt_date(cell_at(vals, idx_dt))
        if not iso_dt:
            # Try extracting date from check-in timestamp
            iso_dt, dt_label = _parse_mvt_date(cell_at(vals, idx_ci))
        if not iso_dt:
            skipped_coords += 1
            continue

        # Coordinates: prefer Check-in Latitude/Longitude, fallback to Store Latitude/Longitude, Lat Long, then PJP lookup
        coords = _parse_lat_lng_pair(
            cell_at(vals, idx_lat),
            cell_at(vals, idx_lng),
            None,
        )
        if not coords and idx_slat >= 0 and idx_slng >= 0:
            coords = _parse_lat_lng_pair(
                cell_at(vals, idx_slat),
                cell_at(vals, idx_slng),
                None,
            )
        if not coords:
            coords = _parse_lat_lng_pair(None, None, cell_at(vals, idx_ll))
        pjp_info = pjp_by_sc.get(sc) or pjp_by_csc.get(csc) or {}
        vm_info = pjp_by_vm.get(un.lower()) or {}

        coord_src = "mvt"
        if not coords and pjp_info.get("lat") is not None and pjp_info.get("lng") is not None:
            coords = (pjp_info["lat"], pjp_info["lng"])
            coord_src = "pjp"
            enriched_from_pjp += 1

        if not coords:
            skipped_coords += 1
            continue

        ci_sec, ci_hm, ci_hms = _parse_mvt_time(cell_at(vals, idx_ci))
        co_sec, co_hm, _ = _parse_mvt_time(cell_at(vals, idx_co))
        dur = _num_val(cell_at(vals, idx_dur))
        if not dur and ci_sec is not None and co_sec is not None and co_sec >= ci_sec:
            dur = round((co_sec - ci_sec) / 60.0)

        raw_vs = _norm_str(cell_at(vals, idx_vs))
        raw_cis = _norm_str(cell_at(vals, idx_cis))
        vs_norm = _norm_visit_status(raw_vs, raw_cis)

        br = _norm_sub_region(cell_at(vals, idx_br)) or pjp_info.get("br") or vm_info.get("br") or ""
        aom = _norm_str(cell_at(vals, idx_aom)) or pjp_info.get("aom") or vm_info.get("aom") or ""
        vb = _norm_str(cell_at(vals, idx_vb)) or pjp_info.get("vb") or vm_info.get("vb") or ""
        tmm = _norm_str(cell_at(vals, idx_tmm))

        visits.append({
            "dt": iso_dt,
            "dtL": dt_label,
            "un": un,
            "uc": _code_str(cell_at(vals, idx_uc)),
            "zn": _norm_str(cell_at(vals, idx_zn)),
            "st": _norm_str(cell_at(vals, idx_st)),
            "ct": _norm_str(cell_at(vals, idx_ct)),
            "br": br,
            "aom": aom,
            "tmm": tmm,
            "vb": vb,
            "sc": sc,
            "csc": csc,
            "sn": sn,
            "ch": _norm_str(cell_at(vals, idx_ch)),
            "cat": _norm_str(cell_at(vals, idx_cat)) or pjp_info.get("cat") or "",
            "scat": _norm_str(cell_at(vals, idx_subcat)),
            "ciSec": ci_sec if ci_sec is not None else -1,
            "ci": ci_hm,
            "ciS": ci_hms,
            "co": co_hm,
            "dur": dur,
            "vs": vs_norm,
            "vsRaw": raw_vs,
            "cis": raw_cis,
            "pl": _norm_str(cell_at(vals, idx_pl)),
            "rmk": _norm_str(cell_at(vals, idx_rmk)),
            "dc": _num_val(cell_at(vals, idx_dc)) if idx_dc >= 0 else 0,
            "lat": coords[0],
            "lng": coords[1],
            "csrc": coord_src,
        })

    # Sort globally by date desc, user asc, check-in time asc
    visits.sort(key=lambda x: (x["dt"], x["un"].lower(), x["ciSec"] if x["ciSec"] >= 0 else 999999))

    return {
        "meta": {
            "sheetName": mvt_sheet,
            "totalRows": total_rows,
            "plottedVisits": len(visits),
            "skippedCoords": skipped_coords,
            "enrichedFromPjp": enriched_from_pjp,
            "syncedAt": datetime.datetime.now().strftime("%d %b %Y, %I:%M %p"),
        },
        "rows": visits,
    }

# ----------------- 3. HTML EMBEDDING -----------------
def embed_into_html(data, html_file, json_file=None):
    compact_json = json.dumps(data, separators=(",", ":"))

    if json_file:
        with open(json_file, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
        print(f"✓ Saved {json_file}")

    if not os.path.exists(html_file):
        print(f"⚠️ HTML file {html_file} does not exist.")
        return

    with open(html_file, "r", encoding="utf-8") as f:
        html = f.read()

    tag_start = '<script id="sample-data" type="application/json">'
    tag_end = '</script>'

    idx1 = html.find(tag_start)
    if idx1 != -1:
        idx2 = html.find(tag_end, idx1)
        if idx2 != -1:
            html = html[:idx1 + len(tag_start)] + compact_json + html[idx2:]

            # Also update static <b id="metaDataUpdatedUpto">...</b> tag in HTML
            date_val = None
            if isinstance(data, dict) and "dataUpdatedUpto" in data:
                date_val = data["dataUpdatedUpto"]
            elif isinstance(data, list):
                max_d = None
                for row in data[2:]:
                    if len(row) > 8 and row[8]:
                        v = str(row[8])
                        if len(v) >= 10:
                            try:
                                d = datetime.datetime.strptime(v[:10], "%Y-%m-%d")
                                if not max_d or d > max_d: max_d = d
                            except: pass
                if max_d:
                    date_val = max_d.strftime("%d %b %Y")

            if date_val:
                import re
                html = re.sub(r'(<b id="metaDataUpdatedUpto">)[^<]*(</b>)', rf'\g<1>{date_val}\g<2>', html)

            with open(html_file, "w", encoding="utf-8") as f:
                f.write(html)
            print(f"✓ Embedded live data and updated date header in {html_file}")
            return

    print(f"⚠️ Could not find sample-data tag in {html_file}")

def auto_push_to_github():
    print("\n--- Checking for GitHub updates ---")
    try:
        files = ["index.html", "data.json", "qc.html", "data_qc.json", "heatmap.html", "data_pjp.json", "route_map.html", "data_mvt.json"]
        subprocess.run(["git", "add"] + [f for f in files if os.path.exists(f)], check=True)
        res = subprocess.run(["git", "diff", "--staged", "--quiet"])
        if res.returncode != 0:
            msg = f"chore(data): auto-sync latest live SharePoint datasets ({datetime.datetime.now().strftime('%Y-%m-%d %H:%M')})"
            subprocess.run(["git", "commit", "-m", msg], check=True)
            subprocess.run(["git", "push", "origin", "main"], check=True)
            print("🚀 Successfully pushed updated datasets to GitHub main branch!")
        else:
            print("No data changes detected. Remote repository is already up-to-date.")
    except Exception as e:
        print("Note: Could not push to git automatically:", e)

def main():
    print("=== Bosch VM Dashboards: Data Synchronizer ===")

    # 1. Sync Program Performance Data & PJP Outlet Heat Map Data
    try:
        stream_prog = fetch_url(SHAREPOINT_PROGRAM_URL, PROGRAM_LOCAL_FALLBACKS, "Program Report (xlsb)")
        if stream_prog:
            dataset_prog = parse_program_dataset(stream_prog)
            print(f"Successfully parsed Program Data: {dataset_prog['totalVMs']} VMs, {dataset_prog['totalAOMs']} AOMs")
            embed_into_html(dataset_prog, "index.html", "data.json")

            try:
                dataset_pjp = parse_pjp_dataset(stream_prog)
                m = dataset_pjp["meta"]
                print(f"Successfully parsed PJP Heatmap Data: {m['plottedStores']} plotted, {m['skippedCoords']} skipped (of {m['totalStores']} stores)")
                embed_into_html(dataset_pjp, "heatmap.html", "data_pjp.json")
            except Exception as e:
                print("Error syncing PJP Heatmap Data:", e)

            try:
                dataset_mvt = parse_mvt_dataset(stream_prog)
                mm = dataset_mvt["meta"]
                print(f"Successfully parsed MVT Route Map Data: {mm['plottedVisits']} plotted ({mm['enrichedFromPjp']} enriched via PJP), {mm['skippedCoords']} skipped (of {mm['totalRows']} visits)")
                embed_into_html(dataset_mvt, "route_map.html", "data_mvt.json")
            except Exception as e:
                print("Error syncing MVT Route Map Data:", e)
    except Exception as e:
        print("Error syncing Program Performance Data:", e)

    # 2. Sync QC Performance Data
    try:
        stream_qc = fetch_url(SHAREPOINT_QC_URL, QC_LOCAL_FALLBACKS, "QC Tracker (xlsx)")
        if stream_qc:
            dataset_qc = parse_qc_dataset(stream_qc)
            print(f"Successfully parsed QC Tracker Data: {len(dataset_qc)} rows")
            embed_into_html(dataset_qc, "qc.html", "data_qc.json")
    except Exception as e:
        print("Error syncing QC Performance Data:", e)

    if "--push" in sys.argv:
        auto_push_to_github()

if __name__ == "__main__":
    main()
