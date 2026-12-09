"""
Job Radar - daily job collector and ranker for ECE freshers.
Runs once a day via GitHub Actions, or manually with: python scrape_jobs.py
Outputs: index.html (dashboard), jobs.csv, data/jobs.json
"""

import hashlib
import json
import os
import re
from datetime import datetime, timezone, timedelta

import pandas as pd
from jobspy import scrape_jobs

# ------------------- EDIT YOUR SEARCH HERE -------------------
# The roles you want. Add or remove terms freely.
ROLE_TERMS = [
    "embedded engineer",
    "VLSI engineer",
    "electronics engineer",
    "hardware engineer fresher",
    "CAE engineer",
]

# The cities you can work in.
LOCATIONS = ["Chennai", "Bengaluru", "Coimbatore"]

# Job sites to search. "indeed" and "linkedin" work best.
# You can add "naukri", but it sometimes blocks automated searches.
SITES = ["indeed", "linkedin"]

# How many results to pull per search (higher = slower, more jobs)
RESULTS_WANTED = 15

# Only keep jobs posted in the last N hours (168 = 1 week)
HOURS_OLD = 168
# --------------------------------------------------------------

# Core ECE words. One of these must be in the job TITLE for a top score.
CORE_ECE = {
    "embedded": 22, "firmware": 22, "vlsi": 22, "asic": 22, "fpga": 20,
    "rtl": 20, "physical design": 20, "dft": 16, "soc": 14,
    "electronics": 18, "semiconductor": 18, "analog": 16, "pcb": 16,
    "cae": 20, "fea": 20, "ansys": 18, "hypermesh": 18,
    "iot": 14, "circuit": 12, "hardware": 14, "layout": 14,
    "verification": 14, "validation": 10,
}

# Supporting words. Nice to see, but not enough on their own.
SUPPORT = {
    "design engineer": 8, "test engineer": 8, "ece": 10, "electrical": 8,
    "instrumentation": 10, "automation": 8, "robotics": 10,
    "trainee engineer": 10,
}

# Points added when the job looks fresher-friendly
FRESHER_KEYWORDS = {
    "fresher": 30, "freshers": 30, "entry level": 25, "entry-level": 25,
    "trainee": 25, "graduate": 20, "graduates": 20, "junior": 15,
    "intern": 8, "internship": 8, "campus": 15, "0-1": 15, "0-2": 15,
    "0 - 1": 15, "0 - 2": 15, "apprentice": 15,
}

# Points removed when the job looks too senior
SENIOR_KEYWORDS = {
    "senior": -40, "sr.": -40, "sr ": -40, "lead": -40, "principal": -50,
    "manager": -50, "staff engineer": -30, "staff -": -30, "staff ": -30,
    "architect": -25, "head": -40, "director": -60, "5+": -30, "6+": -35,
    "7+": -40, "8+": -45, "10+": -60, "12+": -60,
}

# Jobs that are not core ECE. Heavy negatives keep them off the top.
OFF_TRACK = {
    "cloud": -35, "devops": -35, "desktop support": -45, "it support": -45,
    "helpdesk": -45, "full stack": -30, "full-stack": -30, "java": -25,
    "python developer": -25, "data analyst": -30, "data scientist": -30,
    "sales": -40, "marketing": -40, "recruiter": -45, "customer": -35,
    "support engineer": -35, "software support": -40, "web developer": -25,
    "frontend": -25, "backend": -25, "android": -20, "business analyst": -35,
    "accountant": -50, "hr ": -40,
}

# Skills we recognise on a posting (matched against title + description).
SKILL_TAGS = [
    "Embedded C", "C++", "Python", "Verilog", "VHDL", "SystemVerilog",
    "UVM", "FPGA", "ASIC", "RTL Design", "MATLAB", "Simulink", "ANSYS",
    "HyperMesh", "OptiStruct", "FEA", "CFD", "IoT", "PCB Design",
    "Altium", "KiCad", "RTOS", "FreeRTOS", "Linux", "CAN", "I2C", "SPI",
    "UART", "ARM", "Microcontrollers", "STM32", "Arduino", "LabVIEW",
    "AutoCAD", "SolidWorks", "CREO", "CATIA", "PLC", "SCADA",
    "Signal Processing", "Antenna", "RF",
]

JOB_TYPES = {
    "fulltime": "Full-time", "parttime": "Part-time",
    "internship": "Internship", "contract": "Contract",
    "temporary": "Temporary",
}


def score_job(title, summary=""):
    """Raw points for fresher-ECE fit. No core ECE word in the title = capped low."""
    t = str(title).lower()
    s400 = str(summary or "")[:400].lower()
    core = sum(p for w, p in CORE_ECE.items() if w in t)
    support = sum(p for w, p in SUPPORT.items() if w in t)
    fresh = sum(p for w, p in FRESHER_KEYWORDS.items() if w in t or w in s400)
    senior = sum(p for w, p in SENIOR_KEYWORDS.items() if w in t)
    off = sum(p for w, p in OFF_TRACK.items() if w in t)
    raw = core + support + fresh + senior + off
    if core == 0:
        raw = min(raw, 18)
    return raw


def display_score(raw):
    """Turn raw points into a friendly 0-99 score for the dashboard."""
    if raw <= 0:
        return 5
    return min(99, round(100 * min(1.0, raw / 55) ** 0.7))


def tier(score):
    if score >= 80:
        return "hot"
    if score >= 49:
        return "good"
    return "maybe"


def norm(s):
    return re.sub(r"\s+", " ", str(s or "").strip().lower())


STATE_CODES = {"TN": "Tamil Nadu", "KA": "Karnataka", "KL": "Kerala",
               "AP": "Andhra Pradesh", "TS": "Telangana", "MH": "Maharashtra"}


def clean_location(loc):
    """Indeed gives locations like 'TN, IN' - make them readable."""
    m = re.fullmatch(r"([A-Z]{2}),\s*IN", loc)
    if m and m.group(1) in STATE_CODES:
        return STATE_CODES[m.group(1)] + ", India"
    return loc


def safe_str(v):
    """Cell -> clean string; NaN/None become empty."""
    return str(v).strip() if v is not None and pd.notna(v) else ""


def find_skills(title, summary):
    text = (str(title) + " " + str(summary or "")).lower()
    found = []
    for skill in SKILL_TAGS:
        if skill.lower() in text:
            found.append(skill)
    return found[:5]


def fmt_salary(row):
    """Show salary only when the listing really carries one. Never invent."""
    lo, hi = row.get("min_amount"), row.get("max_amount")
    if pd.isna(lo) and pd.isna(hi):
        return ""
    cur = safe_str(row.get("currency")) or ""
    interval = safe_str(row.get("interval"))
    try:
        lo = float(lo) if pd.notna(lo) else None
        hi = float(hi) if pd.notna(hi) else None
    except (TypeError, ValueError):
        return ""
    if cur == "INR" and interval == "yearly":
        if lo and hi:
            return f"\u20b9{lo/100000:.1f}-{hi/100000:.1f} LPA"
        if lo:
            return f"\u20b9{lo/100000:.1f}+ LPA"
        if hi:
            return f"Up to \u20b9{hi/100000:.1f} LPA"
    return ""


def collect():
    frames = []
    for location in LOCATIONS + ["Remote"]:
        for term in ROLE_TERMS:
            for site in SITES:
                try:
                    df = scrape_jobs(
                        site_name=[site],
                        search_term=term,
                        location=location,
                        results_wanted=RESULTS_WANTED,
                        hours_old=HOURS_OLD,
                        country_indeed="India",
                        linkedin_fetch_description=False,
                        verbose=0,
                    )
                    if df is not None and len(df):
                        df["search_location"] = location
                        frames.append(df)
                        print(f"  {site} / {term} / {location}: {len(df)} jobs")
                except Exception as e:
                    # One failing site or search must not stop the whole run
                    print(f"  skipped {site} / {term} / {location}: {type(e).__name__}")
    if not frames:
        return pd.DataFrame()
    all_jobs = pd.concat(frames, ignore_index=True)
    # Remove duplicates (same title + company can appear on several sites/searches)
    all_jobs["dedupe_key"] = all_jobs["title"].map(norm) + "|" + all_jobs["company"].map(norm)
    all_jobs = all_jobs.drop_duplicates(subset="dedupe_key")
    return all_jobs


def build_records(df):
    records = []
    for _, row in df.iterrows():
        title = safe_str(row.get("title"))
        if not title:
            continue
        company = safe_str(row.get("company"))
        area = safe_str(row.get("search_location"))
        location = clean_location(safe_str(row.get("location")))
        url = safe_str(row.get("job_url")) or safe_str(row.get("job_url_direct"))
        date_str = safe_str(row.get("date_posted"))[:10]
        summary = safe_str(row.get("description"))
        # Remote searches also return worldwide jobs - keep only India-based ones
        if area == "Remote" and location:
            if not re.search(r"india|\bIN\b", location, re.I):
                continue
        raw = score_job(title, summary)
        if raw < 5:
            continue  # senior and off-track roles are dropped
        score = display_score(raw)
        snippet = re.sub(r"\s+", " ", summary).strip()[:280]
        jtype = JOB_TYPES.get(safe_str(row.get("job_type")).lower(), "")
        logo = safe_str(row.get("company_logo"))
        if not logo.startswith("http"):
            logo = ""
        records.append({
            "id": hashlib.md5(norm(title + "|" + company).encode()).hexdigest()[:10],
            "title": title,
            "company": company,
            "location": location,
            "area": area,
            "site": safe_str(row.get("site")),
            "url": url,
            "date_posted": date_str,
            "score": score,
            "tier": tier(score),
            "type": jtype,
            "remote": bool(row.get("is_remote")) if pd.notna(row.get("is_remote")) else False,
            "salary": fmt_salary(row),
            "industry": safe_str(row.get("company_industry")),
            "logo": logo,
            "skills": find_skills(title, summary),
            "snippet": snippet,
        })
    records.sort(key=lambda r: (r["score"], r["date_posted"]), reverse=True)
    return records


DASHBOARD_TEMPLATE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<meta name="description" content="Job Radar - entry-level ECE jobs in Chennai, Bengaluru, Coimbatore and remote India, collected daily and ranked for fresher fit. Built by Santhosh V.">
<meta name="theme-color" content="#0a66c2">
<title>Job Radar - Entry-level ECE jobs, ranked daily</title>
<link rel="icon" href="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 32 32'%3E%3Ccircle cx='16' cy='16' r='14' fill='%230a66c2'/%3E%3Ccircle cx='16' cy='16' r='8' fill='none' stroke='white' stroke-width='2'/%3E%3Ccircle cx='16' cy='16' r='3' fill='white'/%3E%3C/svg%3E">
<style>
  :root { --accent: #0a66c2; --accent-dark: #084d94; --ink: #17202b; --ink-2: #5b6470; --line: #e3e7ec;
          --bg: #f4f6f8; --card: #ffffff; --hot: #c2410c; --hot-bg: #fff3ec; --good-bg: #eef5fd; }
  * { margin: 0; padding: 0; box-sizing: border-box; }
  body { font-family: 'Segoe UI', system-ui, -apple-system, sans-serif; background: var(--bg); color: var(--ink); }
  a:focus-visible, button:focus-visible, input:focus-visible, select:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }

  nav { position: sticky; top: 0; z-index: 50; background: #fffffff2; backdrop-filter: blur(8px); border-bottom: 1px solid var(--line); }
  .nav-in { max-width: 1020px; margin: 0 auto; padding: 12px 18px; display: flex; align-items: center; gap: 18px; }
  .brand { display: flex; align-items: center; gap: 9px; font-weight: 700; font-size: 1.06rem; color: var(--ink); text-decoration: none; }
  .brand svg { flex-shrink: 0; }
  .nav-links { margin-left: auto; display: flex; gap: 18px; align-items: center; }
  .nav-links a { color: var(--ink-2); text-decoration: none; font-size: 0.88rem; }
  .nav-links a:hover { color: var(--accent); }
  .updated-pill { background: var(--good-bg); color: var(--accent-dark); font-size: 0.74rem; font-weight: 600; padding: 5px 12px; border-radius: 999px; white-space: nowrap; }
  @media (max-width: 560px) { .nav-links a { display: none; } }

  .hero { background: linear-gradient(180deg, #ffffff 0%, var(--bg) 100%); border-bottom: 1px solid var(--line); }
  .hero-in { max-width: 1020px; margin: 0 auto; padding: 52px 18px 40px; }
  .eyebrow { color: var(--accent); font-size: 0.74rem; font-weight: 700; letter-spacing: 1.6px; text-transform: uppercase; }
  .hero h1 { font-size: clamp(1.7rem, 4.5vw, 2.7rem); line-height: 1.15; margin: 12px 0 10px; max-width: 620px; }
  .hero p { color: var(--ink-2); font-size: 1rem; max-width: 560px; line-height: 1.55; }
  .hero-stats { display: flex; gap: 26px; flex-wrap: wrap; margin-top: 24px; }
  .hs b { display: block; font-size: 1.45rem; color: var(--accent); }
  .hs span { color: var(--ink-2); font-size: 0.8rem; }
  .cta { display: inline-block; margin-top: 24px; background: var(--accent); color: #fff; text-decoration: none; font-weight: 600; padding: 12px 26px; border-radius: 10px; font-size: 0.95rem; }
  .cta:hover { background: var(--accent-dark); }

  .wrap { max-width: 1020px; margin: 0 auto; padding: 0 18px; }

  .toolbar { background: var(--card); border: 1px solid var(--line); border-radius: 14px; padding: 14px 16px; margin: 26px 0 6px;
             display: flex; flex-wrap: wrap; gap: 10px; align-items: center; position: sticky; top: 58px; z-index: 20; box-shadow: 0 2px 10px #17202b0d; }
  #search { flex: 1; min-width: 180px; border: 1px solid var(--line); border-radius: 9px; padding: 10px 14px; font-size: 0.92rem; color: var(--ink); background: #fbfcfd; }
  #sort { border: 1px solid var(--line); border-radius: 9px; padding: 10px 12px; font-size: 0.88rem; color: var(--ink); background: #fbfcfd; }
  .chiprows { display: flex; flex-wrap: wrap; gap: 8px; margin: 12px 0 4px; }
  .chip { border: 1px solid var(--line); background: var(--card); color: var(--ink-2); border-radius: 999px; padding: 7px 15px; font-size: 0.82rem; cursor: pointer; transition: all .15s; }
  .chip:hover { border-color: var(--accent); color: var(--accent); }
  .chip.active { background: var(--accent); border-color: var(--accent); color: #fff; font-weight: 600; }
  #count { color: var(--ink-2); font-size: 0.82rem; margin: 12px 2px 14px; }

  .job { background: var(--card); border: 1px solid var(--line); border-radius: 14px; padding: 18px 20px; margin-bottom: 12px; transition: box-shadow .15s, border-color .15s; }
  .job:hover { border-color: #c8d2dd; box-shadow: 0 4px 18px #17202b12; }
  .job.hot { border-left: 4px solid var(--hot); }
  .job-top { display: flex; gap: 14px; }
  .logo { width: 52px; height: 52px; border-radius: 10px; flex-shrink: 0; display: flex; align-items: center; justify-content: center;
          font-weight: 700; font-size: 1.2rem; overflow: hidden; border: 1px solid var(--line); background: #f0f3f7; }
  .logo img { width: 100%; height: 100%; object-fit: contain; }
  .job-main { flex: 1; min-width: 0; }
  .job-title-row { display: flex; justify-content: space-between; gap: 10px; align-items: flex-start; }
  .job h3 { font-size: 1.05rem; line-height: 1.3; }
  .job h3 a { color: var(--ink); text-decoration: none; }
  .job h3 a:hover { color: var(--accent); text-decoration: underline; }
  .company-line { color: var(--ink-2); font-size: 0.88rem; margin-top: 2px; }
  .facts { display: flex; flex-wrap: wrap; gap: 4px 16px; color: var(--ink-2); font-size: 0.83rem; margin-top: 8px; }
  .facts .salary { color: #15803d; font-weight: 600; }
  .ago { color: #8a94a1; }
  .tags { display: flex; flex-wrap: wrap; gap: 6px; margin-top: 10px; }
  .tag { background: #f0f3f7; color: #39424e; font-size: 0.74rem; font-weight: 600; padding: 4px 11px; border-radius: 999px; }
  .snippet { color: var(--ink-2); font-size: 0.87rem; line-height: 1.55; margin-top: 10px; display: none; }
  .snippet.open { display: block; }
  .more-btn { background: none; border: 0; color: var(--accent); font-size: 0.83rem; font-weight: 600; cursor: pointer; padding: 6px 0 0; }
  .job-side { display: flex; flex-direction: column; align-items: center; gap: 6px; flex-shrink: 0; }
  .fit { text-align: center; }
  .fit .ring { position: relative; width: 56px; height: 56px; }
  .fit .num { position: absolute; inset: 0; display: flex; flex-direction: column; align-items: center; justify-content: center; font-weight: 700; font-size: 1rem; line-height: 1; }
  .fit .num small { font-size: 0.52rem; color: #8a94a1; font-weight: 700; letter-spacing: 0.5px; margin-top: 2px; }
  .fit .tw { font-size: 0.64rem; font-weight: 700; letter-spacing: 1px; margin-top: 4px; display: block; }
  .tw.hot { color: var(--hot); } .tw.good { color: var(--accent); } .tw.maybe { color: #8a94a1; }
  .job-actions { display: flex; gap: 10px; align-items: center; margin-top: 12px; }
  .apply { background: var(--accent); color: #fff; font-weight: 600; text-decoration: none; padding: 9px 22px; border-radius: 9px; font-size: 0.87rem; }
  .apply:hover { background: var(--accent-dark); }
  .save { background: none; border: 1px solid var(--line); border-radius: 9px; width: 38px; height: 38px; cursor: pointer; font-size: 1rem; color: #8a94a1; }
  .save.saved { color: var(--hot); border-color: var(--hot); background: var(--hot-bg); }
  @media (max-width: 560px) {
    .job-top { flex-wrap: wrap; }
    .job-side { flex-direction: row; align-items: center; }
  }

  .insights { margin: 34px 0; }
  .insights h2, .about h2 { font-size: 1.25rem; margin-bottom: 14px; }
  .insight-grid { display: grid; gap: 12px; grid-template-columns: 1fr; }
  @media (min-width: 720px) { .insight-grid { grid-template-columns: 1fr 1fr; } }
  .panel { background: var(--card); border: 1px solid var(--line); border-radius: 14px; padding: 18px 20px; }
  .panel h4 { color: var(--ink-2); font-size: 0.74rem; text-transform: uppercase; letter-spacing: 1.2px; margin-bottom: 14px; font-weight: 700; }
  .bar-row { display: flex; align-items: center; gap: 10px; margin-bottom: 9px; }
  .bar-row:last-child { margin-bottom: 0; }
  .bar-row .bl { width: 86px; color: var(--ink); font-size: 0.84rem; flex-shrink: 0; }
  .bar-track { flex: 1; background: #eef1f5; border-radius: 6px; height: 15px; overflow: hidden; }
  .bar-fill { height: 100%; border-radius: 6px; background: linear-gradient(90deg, var(--accent-dark), var(--accent)); width: 0; transition: width .9s ease; }
  .bar-row .bn { width: 26px; text-align: right; color: var(--accent); font-weight: 700; font-size: 0.84rem; }
  .co-row { display: flex; justify-content: space-between; padding: 7px 0; border-bottom: 1px solid #f0f3f7; font-size: 0.88rem; }
  .co-row:last-child { border: 0; }
  .co-row b { color: var(--accent); }

  .about { background: var(--card); border: 1px solid var(--line); border-radius: 14px; padding: 22px 24px; margin-bottom: 30px; }
  .about p { color: var(--ink-2); font-size: 0.9rem; line-height: 1.6; margin-bottom: 10px; }
  footer { border-top: 1px solid var(--line); background: #fff; }
  .foot-in { max-width: 1020px; margin: 0 auto; padding: 22px 18px; color: #8a94a1; font-size: 0.8rem; line-height: 1.6; }
  .empty { text-align: center; color: var(--ink-2); padding: 60px 20px; background: var(--card); border: 1px solid var(--line); border-radius: 14px; }
</style>
<style id="matcher-style">
#matcher{padding:38px 0 8px;border-top:1px solid var(--line,#e5e1d8)}
#matcher h2{font-size:1.35rem;margin:0 0 6px}
#matcher .sub{color:var(--mute,#5d5f66);font-size:.95rem;max-width:70ch;margin:0 0 18px}
#matcher .mmgrid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:16px}
#matcher .mmgrid>*{min-width:0}
@media(max-width:820px){#matcher .mmgrid{grid-template-columns:1fr}}
#matcher label{display:block;font-size:.72rem;letter-spacing:.1em;text-transform:uppercase;color:var(--mute,#5d5f66);margin-bottom:6px}
#matcher textarea{width:100%;min-height:190px;padding:12px;border:1px solid var(--line,#e5e1d8);border-radius:8px;font:inherit;font-size:.92rem;resize:vertical;background:#fff;color:inherit}
#matcher .row2{display:flex;gap:10px;flex-wrap:wrap;align-items:center;margin:14px 0 4px}
#matcher select{width:100%;max-width:100%;min-width:0;text-overflow:ellipsis}
#matcher select,#matcher button{font:inherit;font-size:.9rem;padding:9px 14px;border-radius:8px;border:1px solid var(--line,#e5e1d8);background:#fff;color:inherit;cursor:pointer}
#matcher button.primary{background:#d9480f;border-color:#d9480f;color:#fff;font-weight:600}
#matcher button:disabled{opacity:.5;cursor:not-allowed}
#matcher .mmout{margin-top:18px;display:none}
#matcher .mmout.on{display:block}
#matcher .mmrow{display:flex;gap:26px;flex-wrap:wrap;margin-bottom:14px}
#matcher .mmstat{min-width:120px}
#matcher .mmstat b{display:block;font-size:1.6rem;line-height:1.1}
#matcher .mmstat span{font-size:.72rem;letter-spacing:.1em;text-transform:uppercase;color:var(--mute,#5d5f66)}
#matcher .mmbar{height:8px;border-radius:99px;background:#eee7dc;overflow:hidden;margin:6px 0 16px}
#matcher .mmbar i{display:block;height:100%;width:0;background:#d9480f;transition:width .4s}
#matcher .mmcols{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:18px}
#matcher .mmcols>*{min-width:0}
@media(max-width:820px){#matcher .mmcols{grid-template-columns:1fr}}
#matcher h4{font-size:.78rem;letter-spacing:.1em;text-transform:uppercase;color:var(--mute,#5d5f66);margin:0 0 6px}
#matcher ul{margin:0 0 14px;padding-left:18px}
#matcher li{margin-bottom:5px;font-size:.93rem}
#matcher .mmnote{color:var(--mute,#5d5f66);font-size:.85rem;max-width:75ch;margin-top:14px}
#matcher .mmwarn{color:#b23b1d;font-size:.9rem;margin-top:8px}
</style>
</head>
<body>
<nav aria-label="Main">
  <div class="nav-in">
    <a class="brand" href="#top" aria-label="Job Radar home">
      <svg width="26" height="26" viewBox="0 0 32 32" aria-hidden="true"><circle cx="16" cy="16" r="14" fill="#0a66c2"/><circle cx="16" cy="16" r="8" fill="none" stroke="white" stroke-width="2"/><circle cx="16" cy="16" r="3" fill="white"/></svg>
      Job Radar
    </a>
    <div class="nav-links">
      <a href="#jobs">Jobs</a><a href="#insights">Insights</a><a href="#about">About</a>
      <span class="updated-pill">Updated __UPDATED_SHORT__</span>
    </div>
  </div>
</nav>

<header class="hero" id="top">
  <div class="hero-in">
    <span class="eyebrow">Updated daily &middot; LinkedIn + Indeed</span>
    <h1>Entry-level ECE jobs, ranked for fresher fit.</h1>
    <p>Job Radar collects the newest embedded, VLSI, electronics, hardware and CAE openings across Chennai, Bengaluru, Coimbatore and remote India, then scores each one so the best matches surface first.</p>
    <div class="hero-stats">
      <div class="hs"><b id="total">0</b><span>open roles</span></div>
      <div class="hs"><b id="hot">0</b><span>hot matches</span></div>
      <div class="hs"><b id="companies">0</b><span>companies hiring</span></div>
    </div>
    <a class="cta" href="#jobs">Browse jobs</a>
  </div>
</header>

<main class="wrap" id="jobs">
  <div class="toolbar" role="search">
    <input id="search" type="search" placeholder="Search title, company or skill..." aria-label="Search jobs">
    <select id="sort" aria-label="Sort jobs">
      <option value="fit">Best fit first</option>
      <option value="new">Newest first</option>
      <option value="company">Company A-Z</option>
    </select>
  </div>
  <div class="chiprows" id="fit-chips" role="group" aria-label="Filter by fit">
    <button class="chip active" data-g="fit" data-f="all">All</button>
    <button class="chip" data-g="fit" data-f="hot">Hot</button>
    <button class="chip" data-g="fit" data-f="good">Good</button>
    <button class="chip" data-g="fit" data-f="saved">Saved</button>
  </div>
  <div class="chiprows" id="area-chips" role="group" aria-label="Filter by area">
    <button class="chip active" data-g="area" data-f="all">Everywhere</button>
    <button class="chip" data-g="area" data-f="Chennai">Chennai</button>
    <button class="chip" data-g="area" data-f="Bengaluru">Bengaluru</button>
    <button class="chip" data-g="area" data-f="Coimbatore">Coimbatore</button>
    <button class="chip" data-g="area" data-f="Remote">Remote</button>
  </div>
  <div class="chiprows" id="date-chips" role="group" aria-label="Filter by date posted">
    <button class="chip active" data-g="date" data-f="any">Any time</button>
    <button class="chip" data-g="date" data-f="1">Past 24 hours</button>
    <button class="chip" data-g="date" data-f="3">Past 3 days</button>
    <button class="chip" data-g="date" data-f="7">Past week</button>
  </div>
  <p id="count" aria-live="polite"></p>
  <section id="list" aria-label="Job listings"></section>

  <section class="insights" id="insights" aria-label="Insights">
    <h2>Insights</h2>
    <div class="insight-grid">
      <div class="panel"><h4>Jobs by area</h4><div id="chart"></div></div>
      <div class="panel"><h4>Top companies hiring</h4><div id="topco"></div></div>
    </div>
  </section>

<section id="matcher" aria-label="Resume matcher">
  <h2>Resume matcher <span style="font-weight:400;font-size:.85rem;color:var(--mute,#5d5f66)">Job Matcher v2</span></h2>
  <p class="sub">Paste a resume and a job description to see how well the wording lines up. It runs in your browser with keyword matching and a fixed skill list: no API, no language model, nothing sent anywhere. The listing scores above are untouched.</p>
  <div class="mmgrid">
    <div>
      <label for="mm-resume">Resume text</label>
      <textarea id="mm-resume" placeholder="Paste the resume here"></textarea>
    </div>
    <div>
      <label for="mm-jd">Job description</label>
      <textarea id="mm-jd" placeholder="Paste a job description, or load one from the list below"></textarea>
      <div class="row2">
        <select id="mm-pick" aria-label="Load a listed job"><option value="">Load a job from the list&hellip;</option></select>
      </div>
    </div>
  </div>
  <div class="row2">
    <button class="primary" id="mm-run" type="button">Match</button>
    <button id="mm-clear" type="button">Clear</button>
  </div>
  <div class="mmwarn" id="mm-warn" hidden></div>
  <div class="mmout" id="mm-out">
    <div class="mmrow">
      <div class="mmstat"><b id="mm-score">0%</b><span>Match score</span></div>
      <div class="mmstat"><b id="mm-mc">0</b><span>Skills matched</span></div>
      <div class="mmstat"><b id="mm-ms">0</b><span>Skills missing</span></div>
    </div>
    <div class="mmbar"><i id="mm-fill"></i></div>
    <div class="mmcols">
      <div>
        <h4>Skills that match</h4>
        <ul id="mm-matched"></ul>
        <h4>Also on the resume</h4>
        <ul id="mm-extra"></ul>
      </div>
      <div>
        <h4>Skills the posting asks for and the resume does not show</h4>
        <ul id="mm-missing"></ul>
        <h4>Suggestions</h4>
        <ul id="mm-tips"></ul>
      </div>
    </div>
    <p class="mmnote">Keyword matching, not Gemini: half the score is word overlap (cosine over word counts, with a small bonus for shared phrases) and half is how much of the posting's skill list the resume covers, against a fixed list of skills. The full Job Matcher v2 adds Gemini scoring and embedding-based skill similarity, keeps past analyses in SQLite and runs in Docker. Nothing here decides a hiring outcome, and no accuracy is claimed.</p>
  </div>
</section>

  <section class="about" id="about" aria-label="About">
    <h2>About Job Radar</h2>
    <p>Job Radar is a personal job tracker built and maintained by Santhosh V, a final-year B.E. ECE student. Every morning at 6 AM IST, a GitHub Actions workflow collects the latest postings from LinkedIn and Indeed using Python (JobSpy), removes duplicates, filters out senior and unrelated roles, and scores what remains for fresher-ECE fit.</p>
    <p>Scores run from 0 to 99: Hot (80+) means a strong title match on core ECE skills with fresher-friendly signals; Good (49-79) is worth a look; Maybe covers everything else. Listings always link back to the original source, where you can verify details and apply.</p>
  </section>
</main>

<footer>
  <div class="foot-in">
    Sources: LinkedIn and Indeed. All job listings belong to their original posters - verify the role, salary and company on the source site before applying. Salary and job type are shown only when the listing itself provides them.<br>
    Last refreshed __UPDATED__. Built with Python, JobSpy, pandas and GitHub Actions.
  </div>
</footer>

<script>
const JOBS = __JOBS_JSON__;
const state = { fit: "all", area: "all", date: "any", sort: "fit", q: "" };
const saved = new Set(JSON.parse(localStorage.getItem("jr-saved") || "[]"));
const el = id => document.getElementById(id);

el("total").textContent = JOBS.length;
el("hot").textContent = JOBS.filter(j => j.tier === "hot").length;
el("companies").textContent = new Set(JOBS.map(j => j.company)).size;

function esc(s){ const d = document.createElement("div"); d.textContent = s || ""; return d.innerHTML; }
function daysAgo(ds){
  if (!ds) return 999;
  const d = new Date(ds + "T00:00:00");
  if (isNaN(d)) return 999;
  return Math.floor((Date.now() - d.getTime()) / 86400000);
}
function ago(ds){
  const n = daysAgo(ds);
  if (n === 0) return "Today";
  if (n === 1) return "Yesterday";
  if (n <= 13) return n + " days ago";
  return "2+ weeks ago";
}
function ring(score, t){
  const c = 2 * Math.PI * 22;
  const off = c * (1 - score / 100);
  const col = t === "hot" ? "#c2410c" : t === "good" ? "#0a66c2" : "#8a94a1";
  return '<div class="fit"><div class="ring"><svg width="56" height="56" viewBox="0 0 56 56" aria-hidden="true">' +
    '<circle cx="28" cy="28" r="22" stroke="#e8ecf1" stroke-width="5" fill="none"/>' +
    '<circle cx="28" cy="28" r="22" stroke="' + col + '" stroke-width="5" fill="none" stroke-linecap="round" stroke-dasharray="' + c.toFixed(1) + '" stroke-dashoffset="' + off.toFixed(1) + '" transform="rotate(-90 28 28)"/>' +
    '</svg><div class="num" style="color:' + col + '">' + score + '<small>/ 100</small></div></div>' +
    '<span class="tw ' + t + '">' + t.toUpperCase() + '</span></div>';
}
function logo(j){
  if (j.logo) return '<div class="logo"><img src="' + esc(j.logo) + '" data-co="' + esc(j.company) + '" alt="' + esc(j.company) + ' logo" loading="lazy" onerror="logoFallback(this)"></div>';
  return '<div class="logo" style="' + monoStyle(j.company) + '">' + esc((j.company || "?").trim().charAt(0).toUpperCase() || "?") + '</div>';
}
function logoFallback(img){ img.parentNode.innerHTML = monogram(img.dataset.co || "?"); }
function monoStyle(name){
  let h = 0; for (const c of (name || "?")) h = (h * 31 + c.charCodeAt(0)) % 360;
  return 'background:hsl(' + h + ',38%,92%);color:hsl(' + h + ',45%,38%)';
}
function monogram(name){
  return '<span style="display:flex;align-items:center;justify-content:center;width:100%;height:100%;' + monoStyle(name) + '">' + esc((name || "?").trim().charAt(0).toUpperCase() || "?") + '</span>';
}
function toggleSave(id, btn){
  if (saved.has(id)) { saved.delete(id); btn.classList.remove("saved"); btn.textContent = "♡"; btn.setAttribute("aria-label", "Save job"); }
  else { saved.add(id); btn.classList.add("saved"); btn.textContent = "♥"; btn.setAttribute("aria-label", "Unsave job"); }
  localStorage.setItem("jr-saved", JSON.stringify([...saved]));
  if (state.fit === "saved") render();
}
function filtered(){
  let list = JOBS.filter(j => {
    if (state.fit === "saved" && !saved.has(j.id)) return false;
    if (["hot", "good"].includes(state.fit) && j.tier !== state.fit) return false;
    if (state.area !== "all" && j.area !== state.area) return false;
    if (state.date !== "any" && daysAgo(j.date_posted) > parseInt(state.date)) return false;
    if (state.q && !(j.title + " " + j.company + " " + j.skills.join(" ")).toLowerCase().includes(state.q)) return false;
    return true;
  });
  if (state.sort === "new") list.sort((a, b) => daysAgo(a.date_posted) - daysAgo(b.date_posted));
  else if (state.sort === "company") list.sort((a, b) => a.company.localeCompare(b.company));
  return list;
}
function card(j){
  const facts = [j.location, j.type, j.remote ? "Remote ok" : "", j.salary].filter(Boolean)
    .map(f => '<span class="' + (f === j.salary && j.salary ? "salary" : "") + '">' + esc(f) + "</span>").join("");
  return '<article class="job ' + j.tier + '">' +
    '<div class="job-top">' + logo(j) +
      '<div class="job-main">' +
        '<div class="job-title-row"><h3><a href="' + esc(j.url) + '" target="_blank" rel="noopener">' + esc(j.title) + "</a></h3></div>" +
        '<div class="company-line">' + esc(j.company) + (j.industry ? " · " + esc(j.industry) : "") + '</div>' +
        '<div class="facts">' + facts + '<span class="ago">' + ago(j.date_posted) + ' · ' + esc(j.site) + "</span></div>" +
        (j.skills.length ? '<div class="tags">' + j.skills.map(s => '<span class="tag">' + esc(s) + "</span>").join("") + "</div>" : "") +
        (j.snippet ? '<p class="snippet" id="snip-' + j.id + '">' + esc(j.snippet) + '…</p>' : "") +
        '<div class="job-actions">' +
          '<a class="apply" href="' + esc(j.url) + '" target="_blank" rel="noopener">Apply</a>' +
          '<button class="save' + (saved.has(j.id) ? " saved" : "") + '" data-id="' + j.id + '" aria-label="' + (saved.has(j.id) ? "Unsave job" : "Save job") + '">' + (saved.has(j.id) ? "♥" : "♡") + "</button>" +
          (j.snippet ? '<button class="more-btn" data-id="' + j.id + '">Details</button>' : "") +
        "</div>" +
      "</div>" +
      '<div class="job-side">' + ring(j.score, j.tier) + "</div>" +
    "</div></article>";
}
function render(){
  const listEl = el("list");
  if (JOBS.length === 0) {
    el("count").textContent = "";
    listEl.innerHTML = '<div class="empty"><b>No fresh jobs today.</b><br>New postings land every morning - check back after 6 AM IST.</div>';
    return;
  }
  const list = filtered();
  el("count").textContent = "Showing " + list.length + " of " + JOBS.length + " jobs";
  listEl.innerHTML = list.length ? list.map(card).join("")
    : '<div class="empty">No jobs match these filters. Try widening them.</div>';
}
document.querySelectorAll(".chip").forEach(c => c.onclick = () => {
  document.querySelectorAll('.chip[data-g="' + c.dataset.g + '"]').forEach(x => x.classList.remove("active"));
  c.classList.add("active");
  state[c.dataset.g] = c.dataset.f;
  render();
});
el("list").addEventListener("click", e => {
  const sv = e.target.closest(".save");
  if (sv) { toggleSave(sv.dataset.id, sv); return; }
  const mb = e.target.closest(".more-btn");
  if (mb) {
    const s = document.getElementById("snip-" + mb.dataset.id);
    if (s) { s.classList.toggle("open"); mb.textContent = s.classList.contains("open") ? "Show less" : "Details"; }
  }
});
el("search").oninput = e => { state.q = e.target.value.toLowerCase(); render(); };
el("sort").onchange = e => { state.sort = e.target.value; render(); };

(function drawInsights(){
  const areas = ["Chennai", "Bengaluru", "Coimbatore", "Remote"];
  const counts = areas.map(a => JOBS.filter(j => j.area === a).length);
  const maxv = Math.max(1, ...counts);
  el("chart").innerHTML = areas.map((a, i) =>
    '<div class="bar-row"><span class="bl">' + a + '</span><div class="bar-track"><div class="bar-fill" data-w="' +
    (counts[i] / maxv * 100).toFixed(0) + '"></div></div><span class="bn">' + counts[i] + "</span></div>").join("");
  const co = {};
  JOBS.forEach(j => { if (j.company) co[j.company] = (co[j.company] || 0) + 1; });
  const top = Object.entries(co).sort((a, b) => b[1] - a[1]).slice(0, 6);
  el("topco").innerHTML = top.length ? top.map(([n, c]) => '<div class="co-row"><span>' + esc(n) + "</span><b>" + c + "</b></div>").join("") : '<div class="co-row"><span>No data yet</span></div>';
  setTimeout(() => document.querySelectorAll(".bar-fill").forEach(b => b.style.width = b.dataset.w + "%"), 80);
})();

render();
</script>
<script id="matcher-script">
(function(){
  var SKILLS = ["python","java","javascript","typescript","c","c++","c#","sql","html","css","react","node","django","flask","fastapi","streamlit","pandas","numpy","matplotlib","scikit-learn","sklearn","tensorflow","keras","pytorch","opencv","mediapipe","nlp","computer vision","deep learning","machine learning","data analysis","statistics","excel","power bi","tableau","git","github","docker","kubernetes","linux","aws","azure","gcp","mongodb","postgresql","mysql","sqlite","rest api","json","verilog","vhdl","fpga","arduino","esp8266","esp32","raspberry pi","pcb design","pcb","kicad","fritzing","embedded systems","embedded c","microcontroller","iot","matlab","simulink","autocad","ltspice","multisim","asic","rf","soldering","communication","teamwork","problem solving","leadership","presentation","documentation","testing","debugging","agile","scrum","research"];
  var STOP = {};
  ("a an the and or of to in for with on at by from as is are was were be been being this that these those it its we you your our their his her they he she i my me our us not no if then than so such can will would should could may might must have has had do does did about into over under between within without across per via using use used more most less least other others same also very just only any all each both few many much some own role job work working experience skills skill year years month months team teams company candidate candidates please apply application position positions looking required require requirements responsibilities responsibility including include includes etc").split(" ");
  for (var i=0;i<STOP.length;i++) STOP[STOP[i]]=1;
  var BOIL="reports report reporting senior junior guidance support team member members including includes strong good excellent ability able knowledge understanding plus preferred must nice join looking candidate applicants".split(" ");
  for (var b2i=0;b2i<BOIL.length;b2i++) STOP[BOIL[b2i]]=1;

  function toks(t){
    var w = (t||"").toLowerCase().match(/[a-z0-9+#.]+/g) || [], out=[];
    for (var i=0;i<w.length;i++){
      var x = w[i].replace(/\\.+$/,"");
      if (x.length>1 && !STOP[x]) out.push(x);
    }
    return out;
  }
  function bigrams(t){
    var w = (t||"").toLowerCase().match(/[a-z0-9+#.]+/g) || [], out=[];
    for (var i=0;i<w.length-1;i++) out.push(w[i]+" "+w[i+1]);
    return out;
  }
  function count(arr){ var m={}; for(var i=0;i<arr.length;i++){ m[arr[i]]=(m[arr[i]]||0)+1; } return m; }
  function stem(w){
    if (w.length>5 && /ing$/.test(w)) return w.slice(0,-3);
    if (w.length>4 && /ed$/.test(w)) return w.slice(0,-2);
    if (w.length>4 && /(ses|xes|zes|ches|shes)$/.test(w)) return w.slice(0,-2);
    if (w.length>3 && /s$/.test(w) && !/ss$/.test(w)) return w.slice(0,-1);
    return w;
  }
  function stemSet(t){
    var w = (t||"").toLowerCase().match(/[a-z0-9+#.]+/g) || [], m={};
    for (var i=0;i<w.length;i++){ var x=w[i].replace(/\\.+$/,""); if(x.length>1) m[stem(x)]=x; }
    return m;
  }
  // a tracked skill counts as present when the same word, or its simple stem, appears
  function skillsIn(t){
    var present = stemSet(t), hits={};
    for (var i=0;i<SKILLS.length;i++){
      var s = SKILLS[i];
      if (s.indexOf(" ") >= 0){
        if ((" " + (t||"").toLowerCase().replace(/\\s+/g," ") + " ").indexOf(" " + s + " ") >= 0) hits[s]=1;
      } else if (present[stem(s)]) hits[s]=1;
    }
    return hits;
  }
  function cosine(a,b){
    var ta=toks(a), tb=toks(b);
    if(!ta.length||!tb.length) return 0;
    var ca=count(ta), cb=count(tb), dot=0, na=0, nb=0, k;
    for(k in ca){ na += ca[k]*ca[k]; if(cb[k]) dot += ca[k]*cb[k]; }
    for(k in cb){ nb += cb[k]*cb[k]; }
    if(!na||!nb) return 0;
    var ba=bigrams(a), bb=bigrams(b), sb={}, common=0;
    for(var i=0;i<bb.length;i++) sb[bb[i]]=1;
    for(var j=0;j<ba.length;j++) if(sb[ba[j]]) common++;
    var bonus = 0.1 * (common / Math.max(1, bb.length));
    return Math.min(1, dot/(Math.sqrt(na)*Math.sqrt(nb)) + bonus);
  }
  function sortedKeys(o){ var a=[]; for(var k in o) a.push(k); a.sort(); return a; }
  function list(el, items, empty){
    el.innerHTML="";
    var arr = items.length? items : [empty];
    for(var i=0;i<arr.length;i++){
      var li=document.createElement("li");
      li.textContent = arr[i];
      el.appendChild(li);
    }
  }

  var R=document.getElementById("mm-resume"), J=document.getElementById("mm-jd"),
      out=document.getElementById("mm-out"), warn=document.getElementById("mm-warn"),
      pick=document.getElementById("mm-pick");

  // fill the "load a listed job" menu from the page's own job data
  try{
    if (typeof JOBS !== "undefined" && JOBS && JOBS.length){
      for (var i=0;i<JOBS.length && i<40;i++){
        var o=document.createElement("option");
        o.value=String(i);
        o.textContent=JOBS[i].title + " — " + JOBS[i].company;
        pick.appendChild(o);
      }
    }
  }catch(e){}

  pick.addEventListener("change", function(){
    if(pick.value==="") return;
    var j = JOBS[Number(pick.value)];
    if(!j) return;
    var parts=[j.title, "at "+j.company, j.location||"", (j.skills||[]).join(", "), j.snippet||""];
    J.value = parts.filter(Boolean).join("\\n\\n").replace(/\\*\\*/g,"");
  });

  document.getElementById("mm-clear").addEventListener("click", function(){
    R.value=""; J.value=""; out.className="mmout"; warn.hidden=true; pick.value="";
  });

  document.getElementById("mm-run").addEventListener("click", function(){
    var resume=R.value.trim(), jd=J.value.trim();
    if(!resume || !jd){
      warn.textContent="Paste both a resume and a job description, then press Match.";
      warn.hidden=false;
      return;
    }
    warn.hidden=true;
    var word=cosine(resume,jd);
    var rs=skillsIn(resume), js=skillsIn(jd), matched=[], missing=[], extra=[];
    for(var s in js){ if(rs[s]) matched.push(s); else missing.push(s); }
    for(var t in rs){ if(!js[t]) extra.push(t); }
    matched.sort(); missing.sort(); extra.sort();

    // half the score is wording overlap, half is how much of the posting skill list the resume covers
    var asked = matched.length + missing.length;
    var cov = asked ? matched.length/asked : 0;
    var score = 0.5*cov + 0.5*Math.min(1, word/0.8);

    document.getElementById("mm-score").textContent = Math.round(score*100)+"%";
    document.getElementById("mm-mc").textContent = matched.length;
    document.getElementById("mm-ms").textContent = missing.length;
    document.getElementById("mm-fill").style.width = Math.round(score*100)+"%";

    list(document.getElementById("mm-matched"), matched, "None of the tracked skills appear in both texts.");
    var extraShown = extra.slice(0,12);
    if (extra.length > extraShown.length) extraShown = extraShown.concat(["and " + (extra.length-extraShown.length) + " more"]);
    list(document.getElementById("mm-extra"), extraShown, "None.");
    list(document.getElementById("mm-missing"), missing, "None of the tracked skills are missing.");

    var tips=[];
    if(missing.length) tips.push("Add evidence for these, if they are honestly true: " + missing.slice(0,8).join(", ") + ".");
    if(!/\\d/.test(resume)) tips.push("The resume has no numbers. Add sizes, counts or durations to make claims concrete.");
    if(toks(resume).length < 150) tips.push("The resume is short. Add project detail, the tools used and what the work produced.");
    if(!/(project|built|made|implemented|deployed|designed)/i.test(resume)) tips.push("Name at least one project and what it does, rather than listing skills alone.");
    // words the posting leans on that the resume never uses; the title and company lines are skipped
    var lines = jd.split(/\\n+/), head = {};
    for (var h=0; h<lines.length && h<3; h++){
      if (h===0 || /^\\s*at\\s/i.test(lines[h]) || /\\s,\\s/.test(lines[h])){
        var ht = toks(lines[h]); for (var hh=0; hh<ht.length; hh++) head[ht[hh]]=1;
      }
    }
    var jdCounts=count(toks(jd)), top=[];
    for(var w in jdCounts) if(w.length>4 && !head[w] && jdCounts[w]>1 && !/^[0-9]+$/.test(w)) top.push([w,jdCounts[w]]);
    top.sort(function(a,b){ return b[1]-a[1]; });
    var absent=[], seen={}, rlow=resume.toLowerCase();
    for(var k=0;k<top.length && absent.length<6;k++){
      var ww=top[k][0], st=stem(ww);
      if(seen[st]) continue;
      if(rlow.indexOf(ww)<0){ seen[st]=1; absent.push(ww); }
    }
    if(absent.length) tips.push("The posting repeats these words and the resume never uses them: " + absent.join(", ") + ".");
    if(word < 0.2) tips.push("The wording barely overlaps. Mirror the posting's own terms where they are honestly true.");
    if(toks(jd).length < 60) tips.push("This posting text is short. Paste the full job description for a sharper read.");
    if(!tips.length) tips.push("Nothing stands out. The resume already covers the posting's tracked skills and wording.");
    list(document.getElementById("mm-tips"), tips, "");

    out.className="mmout on";
    out.scrollIntoView({block:"nearest"});
  });
})();
</script>

</body>
</html>
"""


def main():
    print("Collecting jobs...")
    df = collect()
    records = build_records(df) if len(df) else []
    print(f"Total unique jobs after filtering: {len(records)}")

    os.makedirs("data", exist_ok=True)
    with open("data/jobs.json", "w", encoding="utf-8") as f:
        json.dump(records, f, ensure_ascii=False, indent=2)
    pd.DataFrame(records).to_csv("jobs.csv", index=False)

    ist = timezone(timedelta(hours=5, minutes=30))
    now = datetime.now(ist)
    html = (DASHBOARD_TEMPLATE
            .replace("__JOBS_JSON__", json.dumps(records, ensure_ascii=False))
            .replace("__UPDATED_SHORT__", now.strftime("%d %b"))
            .replace("__UPDATED__", now.strftime("%d %b %Y, %I:%M %p IST")))
    with open("index.html", "w", encoding="utf-8") as f:
        f.write(html)
    print("Dashboard written to index.html")


if __name__ == "__main__":
    main()


# END OF FILE
