"""
Job Radar - daily job collector and ranker for freshers in every field.
Runs once a day via GitHub Actions, or manually with: python scrape_jobs.py
Outputs: index.html (dashboard), jobs.csv, data/jobs.json
"""

import hashlib
import json
import os
import re
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone, timedelta

import pandas as pd
from jobspy import scrape_jobs

# ------------------- EDIT YOUR SEARCH HERE -------------------
# Every field the site covers, with the search terms that feed it.
# The field name becomes a filter chip on the page. Add or remove freely.
FIELD_TERMS = {
    "Electronics": ["embedded engineer", "VLSI engineer", "electronics engineer",
                    "hardware engineer fresher", "CAE engineer"],
    "Software": ["software developer fresher", "full stack developer fresher"],
    "Data": ["data analyst fresher"],
    "Mechanical": ["mechanical design engineer fresher"],
    "Civil": ["civil engineer fresher"],
    "Electrical": ["electrical engineer fresher"],
    "Marketing": ["digital marketing fresher"],
    "Business": ["business analyst fresher"],
    "Content": ["content writer fresher"],
    "HR": ["hr recruiter fresher"],
    "QA": ["qa engineer fresher"],
}

# The cities you can work in.
LOCATIONS = ["Chennai", "Bengaluru", "Coimbatore"]

# Job sites to search. "indeed" and "linkedin" work best.
# You can add "naukri", but it sometimes blocks automated searches.
SITES = ["indeed", "linkedin"]

# How many results to pull per search (higher = slower, more jobs)
RESULTS_WANTED = 12

# Only keep jobs posted in the last N hours (168 = 1 week)
HOURS_OLD = 168
# --------------------------------------------------------------

# Points for looking like a fresher job, whatever the field.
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

# No field gets a head start. A job earns points for being fresher-friendly
# and for naming skills we recognise, whichever field it is in. Which field
# suits a person is decided by their resume, not by this score.
BASE_POINTS = 4

# Skills we recognise on a posting (matched against title + description).
SKILL_TAGS = [
    # engineering and electronics
    "Embedded C", "C++", "Python", "Verilog", "VHDL", "SystemVerilog",
    "UVM", "FPGA", "ASIC", "RTL Design", "MATLAB", "Simulink", "ANSYS",
    "HyperMesh", "OptiStruct", "FEA", "CFD", "IoT", "PCB Design",
    "Altium", "KiCad", "RTOS", "FreeRTOS", "Linux", "CAN", "I2C", "SPI",
    "UART", "ARM", "Microcontrollers", "STM32", "Arduino", "LabVIEW",
    "AutoCAD", "SolidWorks", "CREO", "CATIA", "PLC", "SCADA",
    "Signal Processing", "Antenna", "RF", "Power Electronics", "VLSI",
    "Analog Design", "Circuit Design", "Sensors", "Robotics", "Firmware",
    # software and data
    "Java", "JavaScript", "TypeScript", "React", "Node.js", "Django",
    "Flask", "FastAPI", "SQL", "MongoDB", "PostgreSQL", "MySQL",
    "REST API", "Git", "Docker", "Kubernetes", "AWS", "Azure", "GCP",
    "HTML", "CSS", "Pandas", "NumPy", "scikit-learn", "TensorFlow",
    "PyTorch", "OpenCV", "Machine Learning", "Deep Learning", "NLP",
    "Data Analysis", "Power BI", "Tableau", "Excel", "Statistics",
    "Selenium", "Manual Testing", "API Testing", "Postman", "JIRA",
    "Agile", "Scrum", "Data Structures", "OOP", "DBMS", "Networking",
    "Cyber Security", "Flutter", "React Native", "Kotlin", "PHP",
    # mechanical, civil, electrical
    "Fusion 360", "NX CAD", "Mastercam", "CNC", "GD&T", "Six Sigma",
    "Lean Manufacturing", "HVAC", "Thermodynamics", "Production Planning",
    "Quality Control", "Supply Chain", "Procurement", "Inventory",
    "Revit", "STAAD Pro", "ETABS", "Quantity Surveying", "Surveying",
    "Site Supervision", "Construction Management", "Estimation",
    "Project Management", "MS Project", "Primavera", "Power Systems",
    "Switchgear", "Substation", "ETAP", "Electrical Design", "Wiring",
    # marketing, content, business, HR, finance, support
    "SEO", "Google Analytics", "Google Ads", "Social Media Marketing",
    "Content Writing", "Copywriting", "Blogging", "WordPress", "Canva",
    "Photoshop", "Illustrator", "Premiere Pro", "Figma", "Email Marketing",
    "CRM", "Salesforce", "HubSpot", "Market Research", "Branding",
    "Lead Generation", "Digital Marketing", "Customer Service",
    "Customer Support", "Zendesk", "Business Analysis",
    "Requirement Gathering", "Stakeholder Management", "Wireframing",
    "Product Management", "Forecasting", "MS Office", "PowerPoint",
    "Google Sheets", "VLOOKUP", "Pivot Tables", "Data Visualization",
    "Recruitment", "Talent Acquisition", "Sourcing", "Screening",
    "Onboarding", "Payroll", "HRMS", "Employee Engagement",
    "Accounting", "Tally", "GST", "Taxation", "Bookkeeping",
    "Financial Analysis", "SAP", "Audit", "Invoicing", "ERP",
    "Communication", "Teamwork", "Problem Solving", "Leadership",
    "Presentation", "Documentation", "Research", "Negotiation",
]

JOB_TYPES = {
    "fulltime": "Full-time", "parttime": "Part-time",
    "internship": "Internship", "contract": "Contract",
    "temporary": "Temporary",
}


def score_job(title, summary=""):
    """Raw points for fresher fit, in any field. No category bonus, no category penalty."""
    t = str(title).lower()
    s400 = str(summary or "")[:400].lower()
    fresh = sum(p for w, p in FRESHER_KEYWORDS.items() if w in t or w in s400)
    senior = sum(p for w, p in SENIOR_KEYWORDS.items() if w in t)
    skills = len(find_skills(title, summary))
    return BASE_POINTS + fresh + senior + min(12, 3 * skills)


def display_score(raw):
    """Turn raw points into a friendly 0-99 score for the dashboard."""
    if raw <= 0:
        return 5
    return min(99, round(100 * min(1.0, raw / 60) ** 0.7))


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
    """Skills named on a posting. Short names need a real word boundary, so
    'AWS', 'SAP' or 'IoT' do not match inside another word."""
    text = (str(title) + " " + str(summary or "")).lower()
    found = []
    for skill in SKILL_TAGS:
        s = skill.lower()
        if len(s) <= 4:
            if re.search(r"(?<![a-z0-9+#])" + re.escape(s) + r"(?![a-z0-9+#])", text):
                found.append(skill)
        elif s in text:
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



# ---------------------------------------------------------------------------
# Company career pages, straight from the applicant tracking systems.
#
# Most product companies and startups publish their openings on an ATS, and
# every one of those ATSs exposes a public, unauthenticated job-board API that
# its own careers page calls. Those are the endpoints read here - no logins, no
# CAPTCHA or bot-check workarounds, nothing whose terms forbid it. Each job
# keeps the posting's own URL, so Apply goes to the company's posting and never
# to a search page.
#
# Big Indian services firms (TCS, Infosys, Wipro and the like) run their own
# portals with no public feed, so they are not covered here and cannot be.
# ---------------------------------------------------------------------------

ATS_GREENHOUSE = [
    "mongodb", "databricks", "stripe", "sigmoid", "zenoti", "gitlab",
    "hackerrank", "elastic", "twilio", "groww", "airbnb", "coinbase",
    "metropolis", "samsara", "flexport", "earnin", "druva", "figma",
    "brex", "robinhood", "reddit", "lyft", "pinterest", "asana",
    "instacart", "dropbox", "gusto", "clear", "discord", "airtable",
    "slice", "porter", "ramp",
]

ATS_LEVER = [
    "meesho", "zeta", "dozee", "cred", "fampay", "porter",
]

ATS_ASHBY = [
    "sarvam", "kong", "openai", "clickhouse", "vultr", "elevenlabs",
    "cerebras", "atlan", "diagrid", "notion", "temporal", "cartesia",
    "fal-ai", "amplitude", "deepgram", "zapier", "sierra", "ramp",
    "perplexity", "plaid", "baseten", "cohere", "langchain", "rogo",
    "decagon", "n8n", "supabase", "1password", "modal", "suno",
    "vanta", "hex", "tenex", "render", "reducto", "parloa",
    "sentry", "replit", "dust", "linear", "webflow", "openrouter",
    "coder", "workos", "attio", "astronomer", "synthesia", "tavus",
    "merge", "pika", "oyster", "glitch", "miro", "zilliz",
    "posthog", "infisical", "pinecone", "lancedb", "glide", "persona",
    "resend", "influxdata", "railway", "prefect", "materialize", "speakeasy",
    "llamaindex", "navi", "unstructured", "restate", "doppler", "inngest",
    "svix", "runway", "clerk", "checkly", "opsmill", "scaler",
    "weaviate", "stacker", "hightouch", "neon", "unit", "paragon",
    "bunny", "bubble",
]

ATS_SMARTRECRUITERS = [
    "Sutherland", "Continental", "RobertBosch", "Thales",
]

# Workable publishes one cross-company search for its own job board. It returns
# 20 per page and starts refusing above that, so we drive it with the same terms
# the rest of the site uses, one page each.
ATS_WORKABLE_TERMS = ["embedded engineer", "vlsi engineer", "electronics engineer",
                      "hardware engineer", "software developer", "full stack developer",
                      "data analyst", "mechanical design engineer", "civil engineer",
                      "electrical engineer", "digital marketing", "business analyst",
                      "content writer", "hr recruiter", "qa engineer", "graduate trainee"]

ATS_INDIA = ["india", "bengaluru", "bangalore", "hyderabad", "pune", "chennai", "mumbai",
             "gurgaon", "gurugram", "noida", "new delhi", "delhi", "ahmedabad", "kolkata",
             "jaipur", "indore", "coimbatore", "kochi", "cochin", "trivandrum",
             "thiruvananthapuram", "chandigarh", "mysore", "mysuru", "nagpur",
             "visakhapatnam", "bhubaneswar", "thane", "vadodara", "surat", "lucknow",
             "madurai", "trichy", "tiruchirappalli", "salem", "vellore", "tirupati",
             "warangal", "guntur", "nashik", "goa", "dehradun", "jodhpur", "udaipur",
             "raipur", "ranchi", "patna", "bhopal", "kanpur", "agra", "tirunelveli",
             "erode", "hosur", "manipal", "mangalore", "belgaum", "hubli", "aurangabad",
             "kolhapur", "solapur", "amritsar", "ludhiana", "jalandhar", "guwahati",
             "siliguri", "durgapur", "asansol", "cuttack", "rourkela", "tirupur",
             "tiruppur", "pondicherry", "puducherry", "nagercoil", "thoothukudi",
             "dindigul", "karur", "namakkal"]

ATS_FIELD_WORDS = {
    "Electronics": ["embedded", "vlsi", "electronics", "hardware", "asic", "fpga", "pcb", "rf ", "signal integrity", "verilog", "cae"],
    "Software": ["software", "developer", "full stack", "fullstack", "backend", "frontend", "web", "python", "java", "react", "node"],
    "Data": ["data analyst", "data science", "data engineer", "analytics", "machine learning", "business intelligence"],
    "Mechanical": ["mechanical", "design engineer", "cad", "solidworks", "catia", "hvac", "manufacturing"],
    "Civil": ["civil", "structural", "site engineer", "construction", "quantity survey"],
    "Electrical": ["electrical", "power system", "substation", "switchgear", "electric"],
    "Marketing": ["marketing", "seo", "social media", "brand", "growth", "campaign"],
    "Business": ["business analyst", "operations", "strategy", "consultant", "product manager", "sales"],
    "Content": ["content", "writer", "editor", "copywriter", "documentation"],
    "HR": ["hr ", "human resource", "recruit", "talent", "people operations"],
    "QA": ["qa ", "quality assurance", "tester", "testing", "sdet", "automation test"],
}

ATS_TAG_RE = re.compile(r"<[^>]+>")
ATS_UA = ("JobRadarBot/1.0 (personal job board; "
          "+https://github.com/santhoshvijayaragavan07-crypto/Job-radar)")
ATS_COLUMNS = ["title", "company", "location", "job_url", "description", "date_posted",
               "site", "job_type", "is_remote", "search_field", "search_location"]


def ats_is_india(text):
    if not text:
        return False
    low = text.lower()
    if re.search(r"\bindia\b", low):
        return True
    return any(k in low for k in ATS_INDIA)


def ats_clean(html, limit=1200):
    if not html:
        return ""
    text = ATS_TAG_RE.sub(" ", str(html))
    text = (text.replace("&amp;", "&").replace("&nbsp;", " ").replace("&quot;", '"')
                .replace("&#39;", "'").replace("&lt;", "<").replace("&gt;", ">"))
    return re.sub(r"\s+", " ", text).strip()[:limit]


def ats_get(url, timeout=25):
    req = urllib.request.Request(url, headers={"User-Agent": ATS_UA, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


def ats_field_for(title, summary):
    hay = (title + " " + summary).lower()
    best, best_hits = "Other", 0
    for field, words in ATS_FIELD_WORDS.items():
        hits = sum(1 for w in words if w in hay)
        if hits > best_hits:
            best, best_hits = field, hits
    return best


def ats_row(title, company, location, url, summary, date_posted, site, job_type=""):
    return {
        "title": title or "", "company": company or "", "location": location or "",
        "job_url": url or "", "description": summary or "", "date_posted": date_posted or "",
        "site": site, "job_type": job_type or "",
        "is_remote": "remote" in (location or "").lower(),
        "search_field": ats_field_for(title or "", summary or ""),
        "search_location": "India",
    }


def ats_greenhouse(token):
    rows = []
    data = ats_get("https://boards-api.greenhouse.io/v1/boards/%s/jobs?content=true" % token)
    for j in data.get("jobs") or []:
        loc = (j.get("location") or {}).get("name") or ""
        if not ats_is_india(loc):
            continue
        rows.append(ats_row(j.get("title"), j.get("company_name") or token.title(), loc,
                            j.get("absolute_url"), ats_clean(j.get("content")),
                            (j.get("updated_at") or "")[:10], "Greenhouse"))
    return rows


def ats_lever(token):
    rows = []
    for j in ats_get("https://api.lever.co/v0/postings/%s?mode=json" % token) or []:
        cats = j.get("categories") or {}
        loc = cats.get("location") or ""
        if not ats_is_india(loc):
            continue
        rows.append(ats_row(j.get("text"), token.title(), loc, j.get("hostedUrl"),
                            ats_clean(j.get("descriptionPlain") or j.get("description")),
                            time.strftime("%Y-%m-%d", time.gmtime((j.get("createdAt") or 0) / 1000)),
                            "Lever", cats.get("commitment") or ""))
    return rows


def ats_ashby(token):
    rows = []
    for j in ats_get("https://api.ashbyhq.com/posting-api/job-board/%s" % token).get("jobs") or []:
        locs = [j.get("location") or ""] + [(s or {}).get("location", "")
                                            for s in (j.get("secondaryLocations") or [])]
        loc = ", ".join(x for x in locs if x)
        if not ats_is_india(loc):
            continue
        rows.append(ats_row(j.get("title"), token.replace("-", " ").title(), loc, j.get("jobUrl"),
                            ats_clean(j.get("descriptionPlain") or j.get("descriptionHtml")),
                            (j.get("publishedAt") or "")[:10], "Ashby",
                            j.get("employmentType") or ""))
    return rows


def ats_smartrecruiters(token):
    rows, offset = [], 0
    while offset < 600:
        data = ats_get("https://api.smartrecruiters.com/v1/companies/%s/postings"
                       "?limit=100&offset=%d" % (token, offset))
        content = data.get("content") or []
        for j in content:
            loc = j.get("location") or {}
            where = " ".join(str(loc.get(k) or "") for k in ("city", "region", "country"))
            if not ats_is_india(where):
                continue
            url = ""
            try:
                detail = ats_get("https://api.smartrecruiters.com/v1/companies/%s/postings/%s"
                                 % (token, j.get("id")))
                url = detail.get("applyUrl") or detail.get("postingUrl") or ""
            except Exception:
                url = ""
            if not url:
                continue
            rows.append(ats_row(j.get("name"), (j.get("company") or {}).get("name") or token,
                                where.strip(" ,"), url, "",
                                (j.get("releasedDate") or "")[:10], "SmartRecruiters",
                                (j.get("typeOfEmployment") or {}).get("label") or ""))
        offset += 100
        if offset >= (data.get("totalFound") or 0) or not content:
            break
    return rows


def ats_workable(term):
    rows = []
    url = ("https://jobs.workable.com/api/v1/jobs?location=India&limit=20&query="
           + urllib.parse.quote(term))
    for j in ats_get(url).get("jobs") or []:
        loc = j.get("location") or {}
        where = ", ".join(x for x in [loc.get("city"), loc.get("subregion"), loc.get("countryName")]
                          if x) or "India"
        rows.append(ats_row(j.get("title"), (j.get("company") or {}).get("title") or "",
                            where + (" (remote)" if j.get("workplace") == "remote" else ""),
                            j.get("url"), ats_clean(j.get("description")),
                            (j.get("created") or "")[:10], "Workable",
                            j.get("employmentType") or ""))
    return rows


def collect_ats():
    """Every India posting we can read straight from a company's own job board."""
    jobs, failures = [], []
    tasks = ([("greenhouse", t) for t in ATS_GREENHOUSE] + [("lever", t) for t in ATS_LEVER]
             + [("ashby", t) for t in ATS_ASHBY]
             + [("smartrecruiters", t) for t in ATS_SMARTRECRUITERS])
    fns = {"greenhouse": ats_greenhouse, "lever": ats_lever,
           "ashby": ats_ashby, "smartrecruiters": ats_smartrecruiters}

    def one(task):
        ats, token = task
        try:
            return fns[ats](token), None
        except Exception as e:
            return [], "%s:%s:%s" % (ats, token, type(e).__name__)

    with ThreadPoolExecutor(max_workers=8) as pool:
        for rows, err in pool.map(one, tasks):
            jobs.extend(rows)
            if err:
                failures.append(err)

    for term in ATS_WORKABLE_TERMS:
        try:
            jobs.extend(ats_workable(term))
        except Exception as e:
            failures.append("workable:%s:%s" % (term, type(e).__name__))
        time.sleep(0.8)

    seen, unique = set(), []
    for j in jobs:
        key = (j["title"].lower().strip(), j["company"].lower().strip())
        if key in seen or not j["job_url"]:
            continue
        seen.add(key)
        unique.append(j)

    print("  company career pages: %d postings from %d companies (%d boards unreachable)"
          % (len(unique), len({j["company"] for j in unique}), len(failures)))
    if not unique:
        return pd.DataFrame(columns=ATS_COLUMNS)
    return pd.DataFrame(unique, columns=ATS_COLUMNS)


def collect():
    frames = []
    for location in LOCATIONS + ["Remote"]:
        for field, terms in FIELD_TERMS.items():
            for term in terms:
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
                            df["search_field"] = field
                            frames.append(df)
                            print(f"  {site} / {term} / {location}: {len(df)} jobs")
                    except Exception as e:
                        # One failing site or search must not stop the whole run
                        print(f"  skipped {site} / {term} / {location}: {type(e).__name__}")
    ats = collect_ats()
    if ats is not None and len(ats):
        frames.append(ats)
    if not frames:
        return pd.DataFrame()
    all_jobs = pd.concat(frames, ignore_index=True)
    # Remove duplicates (same title + company can appear on several sites/searches)
    all_jobs["dedupe_key"] = all_jobs["title"].map(norm) + "|" + all_jobs["company"].map(norm)
    all_jobs = all_jobs.drop_duplicates(subset="dedupe_key")
    return all_jobs


KEEP_EMPTY = {"id", "title", "company", "location", "url", "date_posted", "score",
              "tier", "field", "site", "skills", "snippet", "remote"}


def build_records(df):
    records = []
    for _, row in df.iterrows():
        title = safe_str(row.get("title"))
        if not title:
            continue
        company = safe_str(row.get("company"))
        area = safe_str(row.get("search_location"))
        field = safe_str(row.get("search_field")) or "Other"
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
        snippet = re.sub(r"\s+", " ", summary).strip()[:200]
        jtype = JOB_TYPES.get(safe_str(row.get("job_type")).lower(), "")
        logo = safe_str(row.get("company_logo"))
        if not logo.startswith("http"):
            logo = ""
        rec = {
            "id": hashlib.md5(norm(title + "|" + company).encode()).hexdigest()[:10],
            "title": title,
            "company": company,
            "location": location,
            "area": area,
            "field": field,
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
        }
        # Keep the page light: leave out the optional keys when they are empty.
        records.append({k: v for k, v in rec.items()
                        if v not in ("", None) or k in KEEP_EMPTY})
    records.sort(key=lambda r: (r["score"], r["date_posted"]), reverse=True)
    return records


DASHBOARD_TEMPLATE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<meta name="description" content="Job Radar - entry-level jobs in every field, in Chennai, Bengaluru, Coimbatore and remote India, collected daily and ranked for fresher fit. Built by Santhosh V.">
<meta name="theme-color" content="#0a66c2">
<title>Job Radar - Entry-level jobs in every field, ranked daily</title>
<link rel="icon" href="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 32 32'%3E%3Ccircle cx='16' cy='16' r='14' fill='%230a66c2'/%3E%3Ccircle cx='16' cy='16' r='8' fill='none' stroke='white' stroke-width='2'/%3E%3Ccircle cx='16' cy='16' r='3' fill='white'/%3E%3C/svg%3E">
<style>
  :root { --accent: #0a66c2; --accent-dark: #084d94; --ink: #17202b; --ink-2: #5b6470; --line: #e3e7ec;
          --bg: #f4f6f8; --card: #ffffff; --hot: #c2410c; --hot-bg: #fff3ec; --good-bg: #eef5fd; }
  * { margin: 0; padding: 0; box-sizing: border-box; }
  body { font-family: 'Segoe UI', system-ui, -apple-system, sans-serif; background: var(--bg); color: var(--ink);
         line-height: 1.6; -webkit-font-smoothing: antialiased; -moz-osx-font-smoothing: grayscale; }
  a:focus-visible, button:focus-visible, input:focus-visible, select:focus-visible, textarea:focus-visible, summary:focus-visible {
    outline: 2px solid var(--accent); outline-offset: 2px; border-radius: 6px; }
  ::selection { background: #cfe3fa; }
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
  footer { border-top: 1px solid var(--line); background: #fff; margin-top: 34px; }
  .foot-top { display: flex; align-items: center; gap: 16px; flex-wrap: wrap; padding-bottom: 16px; margin-bottom: 16px; border-bottom: 1px solid var(--line); }
  .foot-brand { display: inline-flex; align-items: center; gap: 8px; font-weight: 800; letter-spacing: -0.2px; color: var(--ink); text-decoration: none; }
  .foot-tag { color: var(--ink-2); font-size: 0.86rem; }
  .foot-links { margin-left: auto; display: flex; gap: 16px; flex-wrap: wrap; }
  .foot-links a { color: var(--ink-2); text-decoration: none; font-size: 0.86rem; font-weight: 600; }
  .foot-links a:hover { color: var(--accent); }
  .foot-in { max-width: 1020px; margin: 0 auto; padding: 22px 18px; color: #8a94a1; font-size: 0.8rem; line-height: 1.6; }
  .empty { text-align: center; color: var(--ink-2); padding: 60px 20px; background: var(--card); border: 1px solid var(--line); border-radius: 14px; }
</style>
<style id="matcher-style">
#matcher{background:var(--card,#fff);border:1px solid var(--line,#e3e7ec);border-radius:14px;padding:22px 24px;margin:26px 0 6px}
#matcher h2{font-size:1.25rem;margin:0 0 6px}
#matcher h2 .mmlab{font-weight:400;font-size:.78rem;color:var(--ink-2,#5b6470);letter-spacing:.04em;margin-left:6px}
#matcher .sub{color:var(--ink-2,#5b6470);font-size:.92rem;max-width:74ch;margin:0 0 16px;line-height:1.55}
#matcher .mmup{display:flex;flex-wrap:wrap;gap:10px 16px;align-items:center;padding:16px;border:1.5px dashed #c8d2dd;border-radius:12px;background:#fbfcfd}
#matcher .mmup.hot{border-color:var(--accent,#0a66c2);background:#eef5fd}
#matcher .mmfile{display:inline-flex;align-items:center;gap:9px;background:var(--accent,#0a66c2);color:#fff;font-weight:600;font-size:.9rem;padding:10px 18px;border-radius:9px;cursor:pointer}
#matcher .mmfile:hover{background:var(--accent-dark,#084d94)}
#matcher .mmfile span{font-weight:400;font-size:.76rem;opacity:.88}
#matcher .mmlvl{display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin:12px 0 2px}
#matcher .mmlvl .mmlvlab{font-size:.83rem;color:var(--ink-2);margin-right:2px}
#matcher .mmlvl .chip{padding:6px 13px;font-size:.79rem}
#matcher #mm-level .chip.active{background:var(--accent,#0a66c2) !important;border-color:var(--accent,#0a66c2) !important;color:#fff !important;font-weight:600}
#matcher input[type=file]{position:absolute;width:1px;height:1px;opacity:0;pointer-events:none}
#matcher .mmfname{margin:0;color:var(--ink-2,#5b6470);font-size:.85rem}
#matcher .mmfname b{color:var(--ink,#17202b)}
#matcher .mmpaste{margin-top:12px}
#matcher .mmlink{background:none;border:0;padding:0;color:var(--accent,#0a66c2);font:inherit;font-size:.88rem;font-weight:600;cursor:pointer;text-decoration:underline}
#matcher textarea{width:100%;min-height:150px;margin-top:10px;padding:12px;border:1px solid var(--line,#e3e7ec);border-radius:10px;font:inherit;font-size:.92rem;resize:vertical;background:#fff;color:inherit}
#matcher .row2{display:flex;gap:10px;flex-wrap:wrap;align-items:center;margin:14px 0 0}
#matcher button{font:inherit;font-size:.9rem;padding:10px 18px;border-radius:9px;border:1px solid var(--line,#e3e7ec);background:#fff;color:inherit;cursor:pointer}
#matcher button.primary{background:var(--accent,#0a66c2);border-color:var(--accent,#0a66c2);color:#fff;font-weight:600}
#matcher button.primary:hover{background:var(--accent-dark,#084d94)}
#matcher button:disabled{opacity:.55;cursor:not-allowed}
#matcher .mmwarn{color:#b23b1d;font-size:.89rem;margin-top:12px;background:#fff3ec;border:1px solid #f6c9b3;border-radius:9px;padding:10px 14px;line-height:1.5}
#matcher .mmout{margin-top:18px;display:none}
#matcher .mmout.on{display:block}
#matcher .mmrow{display:flex;gap:26px;flex-wrap:wrap;margin-bottom:6px}
#matcher .mmstat{min-width:110px}
#matcher .mmstat b{display:block;font-size:1.5rem;line-height:1.1;color:var(--accent,#0a66c2)}
#matcher .mmstat span{font-size:.7rem;letter-spacing:.1em;text-transform:uppercase;color:var(--ink-2,#5b6470)}
#matcher h4{font-size:.72rem;letter-spacing:.1em;text-transform:uppercase;color:var(--ink-2,#5b6470);margin:16px 0 6px}
#matcher .mmskills{font-size:.88rem;line-height:1.9;color:var(--ink,#17202b)}
#matcher .mmskills span{display:inline-block;background:#eef5fd;color:var(--accent-dark,#084d94);font-weight:600;font-size:.76rem;padding:3px 10px;border-radius:999px;margin:0 6px 4px 0}
#matcher .mmskills em{color:var(--ink-2,#5b6470);font-style:normal;line-height:1.6}
#matcher .mmnote{color:var(--ink-2,#5b6470);font-size:.81rem;max-width:80ch;margin-top:18px;line-height:1.6}
.matchbar{display:flex;flex-wrap:wrap;gap:10px 16px;align-items:center;justify-content:space-between;background:var(--hot-bg,#fff3ec);border:1px solid #f6c9b3;border-radius:12px;padding:12px 16px;margin:14px 0 0;font-size:.86rem;color:#8a3413;line-height:1.5}
.matchbar[hidden]{display:none}
.matchbar button{background:#fff;border:1px solid #f0b79b;color:#8a3413;font:inherit;font-size:.84rem;font-weight:600;padding:7px 14px;border-radius:8px;cursor:pointer}
.matchbar button:hover{background:#fff7f2}
.mmatch{text-align:center;margin-top:4px}
.mmatch b{display:block;font-size:1.02rem;line-height:1.1;color:var(--hot,#c2410c)}
.mmatch small{font-size:.55rem;letter-spacing:.08em;text-transform:uppercase;color:#8a94a1;font-weight:700}
.cta-row{display:flex;gap:12px;flex-wrap:wrap;margin-top:24px}
.cta-row .cta{margin-top:0}
.cta.ghost{background:#fff;color:var(--accent);border:1px solid var(--accent)}
  .morewrap { text-align: center; margin: 4px 0 26px; }
  #more { background: var(--card); border: 1px solid var(--line); color: var(--accent); font-weight: 600; font-size: 0.9rem; padding: 11px 22px; border-radius: 10px; cursor: pointer; }
  #more:hover { border-color: var(--accent); }
  .tag.fld { background: var(--good-bg); color: var(--accent-dark); }
  .chip .n { opacity: .6; font-size: .74rem; margin-left: 2px; }
  .feedback { background: var(--card); border: 1px solid var(--line); border-radius: 14px; padding: 22px 24px; margin: 6px 0 26px; }
  .feedback h2 { font-size: 1.15rem; margin-bottom: 6px; }
  .feedback p { color: var(--ink-2); font-size: 0.9rem; line-height: 1.55; }
  .feedback details { margin-top: 14px; }
  .feedback summary { cursor: pointer; display: inline-block; background: var(--accent); color: #fff; font-weight: 600; font-size: 0.9rem; padding: 10px 20px; border-radius: 9px; list-style: none; }
  .feedback summary::-webkit-details-marker { display: none; }
  .feedback summary:hover { background: var(--accent-dark); }
  .feedback .fbbtn { margin: 16px 0 10px; }
  .feedback a.fbgo { display: inline-block; background: var(--accent); color: #fff; font-weight: 600; font-size: 0.9rem; padding: 11px 20px; border-radius: 9px; text-decoration: none; }
  .feedback a.fbgo:hover { background: var(--accent-dark); }
  .fbsmall { font-size: 0.78rem; color: #8a94a1; margin-top: 10px; }
.cta.ghost:hover{background:var(--good-bg);color:var(--accent-dark)}
</style>
<script>
    !function(t,e){var o,n,p,r;e.__SV||(window.posthog && window.posthog.__loaded)||(window.posthog=e,e._i=[],e.init=function(i,s,a){function g(t,e){var o=e.split(".");2==o.length&&(t=t[o[0]],e=o[1]),t[e]=function(){t.push([e].concat(Array.prototype.slice.call(arguments,0)))}}p||((p=t.createElement("script")).type="text/javascript",p.crossOrigin="anonymous",p.async=!0,p.src=s.api_host.replace(".i.posthog.com","-assets.i.posthog.com")+"/static/array.js",p.onerror=function(){p=null},(r=t.getElementsByTagName("script")[0]).parentNode.insertBefore(p,r));var u=e;for(void 0!==a?u=e[a]=[]:a="posthog",u.people=u.people||[],Object.defineProperty(u,"toString",{configurable:!0,enumerable:!0,writable:!0,value:function(t){var e="posthog";return"posthog"!==a&&(e+="."+a),t||(e+=" (stub)"),e}}),Object.defineProperty(u.people,"toString",{configurable:!0,enumerable:!0,writable:!0,value:function(){return u.toString(1)+".people (stub)"}}),o="sd od ld ad dd pd init Jd Qd qd zd Xd Gc Gd tv Dd ov lv av uv hv dv capture cu getExtension Zd zr Wd Vd calculateEventProperties gv mv register register_once register_for_session unregister unregister_for_session Nd bv getFeatureFlag getFeatureFlagPayload getFeatureFlagResult getAllFeatureFlags isFeatureEnabled reloadFeatureFlags updateFlags updateEarlyAccessFeatureEnrollment getEarlyAccessFeatures on onFeatureFlags onSurveysLoaded onSessionId getSurveys getActiveMatchingSurveys onActiveMatchingSurveysChanged renderSurvey displaySurvey cancelPendingSurvey canRenderSurvey canRenderSurveyAsync jd Hd wv identify setPersonProperties unsetPersonProperties group resetGroups setPersonPropertiesForFlags resetPersonPropertiesForFlags setGroupPropertiesForFlags resetGroupPropertiesForFlags reset Sv shutdown setIdentity clearIdentity get_distinct_id getGroups get_session_id get_session_replay_url alias set_config startSessionRecording stopSessionRecording sessionRecordingStarted captureException addExceptionStep captureLog startExceptionAutocapture stopExceptionAutocapture loadToolbar get_property getSessionProperty fv nv createPersonProfile setInternalOrTestUser pv bd md opt_in_capturing opt_out_capturing yd has_opted_in_capturing has_opted_out_capturing get_explicit_consent_status is_capturing clear_opt_in_out_capturing ev debug Jc Ls getPageViewId captureTraceFeedback captureTraceMetric Od".split(" "),n=0;n<o.length;n++)g(u,o[n]);e._i.push([i,s,a])},e.__SV=1)}(document,window.posthog||[]);
    posthog.init('phc_B4eKbFPDjV4ZvLnGF4GbWgMSN6cX3PoSJRhiHnnyFH4v', {
        api_host: 'https://us.i.posthog.com',
        defaults: '2026-08-30',
        person_profiles: 'identified_only',
        autocapture: true,
        capture_pageview: true,
        capture_pageleave: true,
        disable_session_recording: true
    })
</script>
</head>
<body>
<nav aria-label="Main">
  <div class="nav-in">
    <a class="brand" href="#top" aria-label="Job Radar home">
      <svg width="26" height="26" viewBox="0 0 32 32" aria-hidden="true"><circle cx="16" cy="16" r="14" fill="#0a66c2"/><circle cx="16" cy="16" r="8" fill="none" stroke="white" stroke-width="2"/><circle cx="16" cy="16" r="3" fill="white"/></svg>
      Job Radar
    </a>
    <div class="nav-links">
      <a href="#matcher">Match</a><a href="#jobs">Jobs</a><a href="#insights">Insights</a><a href="feedback.html">Feedback</a><a href="#about">About</a>
      <span class="updated-pill">Updated __UPDATED_SHORT__</span>
    </div>
  </div>
</nav>

<header class="hero" id="top">
  <div class="hero-in">
    <span class="eyebrow">Updated daily &middot; LinkedIn, Indeed + company career pages</span>
    <h1>Entry-level jobs in every field, ranked for fresher fit.</h1>
    <p>Job Radar collects the newest fresher openings across software, data, electronics, mechanical, civil, electrical, marketing, business, content, HR and QA, in Chennai, Bengaluru, Coimbatore and remote India, then scores each one so the best matches surface first.</p>
    <div class="hero-stats">
      <div class="hs"><b id="total">0</b><span>open roles</span></div>
      <div class="hs"><b id="hot">0</b><span>hot matches</span></div>
      <div class="hs"><b id="companies">0</b><span>companies hiring</span></div>
    </div>
    <div class="cta-row">
      <a class="cta" href="#matcher">Match my resume</a>
      <a class="cta ghost" href="#jobs">Browse all jobs</a>
    </div>
  </div>
</header>

<div class="wrap" id="matcher-wrap">
  <section id="matcher" aria-label="Match jobs to your resume">
    <h2>Match jobs to your resume <span class="mmlab">Job Matcher v2</span></h2>
    <p class="sub">Upload your resume and Job Radar scores every job below against it, then shows the closest matches first. It runs in your browser with keyword matching and a fixed skill list: no API, no language model, and the file never leaves your device.</p>
    <div class="mmup" id="mm-up">
      <label class="mmfile" for="mm-file">Upload resume <span>PDF or TXT</span></label>
      <input type="file" id="mm-file" accept=".pdf,.txt,.md,.docx,application/pdf,text/plain">
      <p class="mmfname" id="mm-fname">No file chosen yet</p>
    </div>
    <div class="mmlvl" id="mm-level" role="group" aria-label="What kind of role you are looking for">
      <span class="mmlvlab">I'm looking for</span>
      <button type="button" class="chip active" data-g="level" data-f="all">All</button>
      <button type="button" class="chip" data-g="level" data-f="internship">Internship</button>
      <button type="button" class="chip" data-g="level" data-f="fresher">Fresher full-time</button>
      <button type="button" class="chip" data-g="level" data-f="early">1-2 years</button>
    </div>
    <div class="mmpaste">
      <button type="button" class="mmlink" id="mm-toggle" aria-expanded="false" aria-controls="mm-resume">Or paste the resume text</button>
      <textarea id="mm-resume" hidden placeholder="Paste the resume text here"></textarea>
    </div>
    <div class="row2">
      <button class="primary" id="mm-run" type="button">Find matching jobs</button>
      <button id="mm-clear" type="button" hidden>Clear</button>
    </div>
    <div class="mmwarn" id="mm-warn" hidden></div>
    <div class="mmout" id="mm-out">
      <div class="mmrow">
        <div class="mmstat"><b id="mm-nmatch">0</b><span>Jobs matched</span></div>
        <div class="mmstat"><b id="mm-nskills">0</b><span>Skills found</span></div>
        <div class="mmstat"><b id="mm-words">0</b><span>Words read</span></div>
      </div>
      <h4>Skills found on your resume</h4>
      <p class="mmskills" id="mm-skills"></p>
      <h4>Asked for by your top matches, not on your resume</h4>
      <p class="mmskills" id="mm-gaps"></p>
      <p class="mmnote">Matching is keyword and skill overlap against each job's title, skill tags and short description, checked against a fixed list of skills. It is a way to triage the list faster, not a hiring decision, and no accuracy is claimed.</p>
    </div>
  </section>

  <div class="matchbar" id="matchbar" hidden>
    <span id="matchbar-text"></span>
    <button type="button" id="matchbar-off">Show all jobs</button>
  </div>
</div>

<main class="wrap" id="jobs">
  <div class="toolbar" role="search">
    <input id="search" type="search" placeholder="Search title, company or skill..." aria-label="Search jobs">
    <select id="sort" aria-label="Sort jobs">
      <option value="fit">Best fit first</option>
      <option value="new">Newest first</option>
      <option value="company">Company A-Z</option>
    </select>
  </div>
  <div class="chiprows" id="field-chips" role="group" aria-label="Filter by field"></div>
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
  <div class="morewrap"><button type="button" id="more" hidden>Show more jobs</button></div>
  <section class="feedback" id="feedback" aria-label="Feedback">
    <h2>Tell me what to fix</h2>
    <p>Five short questions on its own page: how useful the list is, whether you found anything worth applying to, and the one thing you would change. About a minute, no account, no email address.</p>
    <p class="fbbtn"><a class="fbgo" href="feedback.html">Open the feedback page &rarr;</a></p>
    <p class="fbsmall">Your answers go straight to Santhosh and nowhere else.</p>
  </section>


  <section class="insights" id="insights" aria-label="Insights">
    <h2>Insights</h2>
    <div class="insight-grid">
      <div class="panel"><h4>Jobs by area</h4><div id="chart"></div></div>
      <div class="panel"><h4>Top companies hiring</h4><div id="topco"></div></div>
    </div>
  </section>

  <section class="about" id="about" aria-label="About">
    <h2>About Job Radar</h2>
    <p>Job Radar is a personal job tracker built and maintained by Santhosh V, a final-year B.E. ECE student. Every morning at 6 AM IST, a GitHub Actions workflow collects the latest postings from LinkedIn, Indeed and companies' own career pages for eleven fields, from electronics to marketing, and rebuilds this page. Nothing here is paid for: free sources, free hosting, and no accounts.</p>
    <p>Scores run from 0 to 99 and are about being fresher-friendly, not about any one field: Hot (80+) means the title or description reads like an entry-level role with recognisable skills; Good (49-79) is worth a look; Maybe covers everything else. Which field suits you is decided by your resume, through the matcher above, not by the score.</p>
    <p>Found a bug, or a field that is missing? <a href="feedback.html">Use the feedback page</a>.</p>
  </section>
</main>

<footer>
  <div class="foot-in">
    <div class="foot-top">
      <a class="foot-brand" href="#top">
        <svg viewBox="0 0 32 32" aria-hidden="true" width="20" height="20"><circle cx="16" cy="16" r="14" fill="#0a66c2"/><circle cx="16" cy="16" r="8" fill="none" stroke="#fff" stroke-width="2"/><circle cx="16" cy="16" r="3" fill="#fff"/></svg>
        <span>Job Radar</span>
      </a>
      <span class="foot-tag">Entry-level jobs in every field, collected daily and ranked for fresher fit.</span>
      <nav class="foot-links" aria-label="Footer">
        <a href="#matcher">Match</a><a href="#jobs">Jobs</a><a href="#insights">Insights</a><a href="feedback.html">Feedback</a><a href="#about">About</a>
      </nav>
    </div>
    Sources: LinkedIn, Indeed, and the public job boards of Greenhouse, Lever, Ashby, SmartRecruiters and Workable that companies publish for their own careers pages. All job listings belong to their original posters - verify the role, salary and company on the source site before applying. Salary and job type are shown only when the listing itself provides them.<br>
    Last refreshed __UPDATED__. Built with Python, JobSpy, pandas and GitHub Actions.<br>
    Anonymous usage analytics with PostHog: page views, clicks, referrer, device type and approximate city. No names or contact details, and a resume you upload is read in your browser and never sent anywhere.
  </div>
</footer>

<script>
const JOBS = __JOBS_JSON__;
const state = { fit: "all", area: "all", date: "any", sort: "fit", q: "", field: "all", level: "all" };
const PAGE = 40;
let shown = PAGE;
const MATCH_MIN = 40;
const match = { on: false, scores: {} };
// Saves made while signed out live in this browser-wide list. Saves made while
// signed in belong to that account alone and never touch this key.
const saved = new Set(JSON.parse(localStorage.getItem("jr-saved") || "[]"));
let accountMode = false;
let accountMine = {};
function isSaved(id){ return accountMode ? !!accountMine[id] : saved.has(id); }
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
  if (accountMode) return;   // signed in: the account client owns the write
  if (saved.has(id)) { saved.delete(id); btn.classList.remove("saved"); btn.textContent = "♡"; btn.setAttribute("aria-label", "Save job"); }
  else { saved.add(id); btn.classList.add("saved"); btn.textContent = "♥"; btn.setAttribute("aria-label", "Unsave job"); }
  localStorage.setItem("jr-saved", JSON.stringify([...saved]));
  if (state.fit === "saved") render();
}
// Which kind of role a posting is, read off its own title, type and snippet.
// The resume decides what suits you; this only lets you say what you are after.
const LVL_LABEL = { all: "any level", internship: "internships",
                    fresher: "fresher full-time roles", early: "roles asking 1-2 years" };
function levelOf(j){
  const title = ((j.title || "") + " " + (j.type || "")).toLowerCase();
  const hay = (title + " " + (j.snippet || "")).toLowerCase();
  if (/(^|\\W)(intern|interns|internship|internships)(\\W|$)/.test(title)) return "internship";
  if (/(^|\\W)(0-1|0 - 1|fresher|freshers)(\\W|$)/.test(hay)) return "fresher";
  if (/(^|\\W)(1-2|1\\+|2\\+|1 - 2|1 to 2|2 years|1 year|engineer i|sde ?1)(\\W|$)/.test(hay)) return "early";
  if (/(^|\\W)(graduate|graduates|entry level|entry-level|campus|trainee|apprentice|junior|associate)(\\W|$)/.test(hay)) return "fresher";
  return "";
}
function filtered(){
  let list = JOBS.filter(j => {
    if (match.on && (match.scores[j.id] || 0) < MATCH_MIN) return false;
    if (state.fit === "saved" && !isSaved(j.id)) return false;
    if (["hot", "good"].includes(state.fit) && j.tier !== state.fit) return false;
    if (state.area !== "all" && j.area !== state.area) return false;
    if (state.field !== "all" && (j.field || "Other") !== state.field) return false;
    if (state.level !== "all" && levelOf(j) !== state.level) return false;
    if (state.date !== "any" && daysAgo(j.date_posted) > parseInt(state.date)) return false;
    if (state.q && !(j.title + " " + j.company + " " + j.skills.join(" ")).toLowerCase().includes(state.q)) return false;
    return true;
  });
  if (state.sort === "match" && match.on) list.sort((a, b) => (match.scores[b.id] || 0) - (match.scores[a.id] || 0));
  else if (state.sort === "new") list.sort((a, b) => daysAgo(a.date_posted) - daysAgo(b.date_posted));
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
        (j.skills.length || j.field ? '<div class="tags">' + (j.field ? '<span class="tag fld">' + esc(j.field) + "</span>" : "") + j.skills.map(s => '<span class="tag">' + esc(s) + "</span>").join("") + '</div>' : "") +
        (j.snippet ? '<p class="snippet" id="snip-' + j.id + '">' + esc(j.snippet) + '…</p>' : "") +
        '<div class="job-actions">' +
          '<a class="apply" href="' + esc(j.url) + '" target="_blank" rel="noopener">Apply</a>' +
          '<button class="save' + (isSaved(j.id) ? " saved" : "") + '" data-id="' + j.id + '" aria-label="' + (isSaved(j.id) ? "Unsave job" : "Save job") + '">' + (isSaved(j.id) ? "♥" : "♡") + "</button>" +
          (j.snippet ? '<button class="more-btn" data-id="' + j.id + '">Details</button>' : "") +
        "</div>" +
      "</div>" +
      '<div class="job-side">' + ring(j.score, j.tier) +
        (match.on ? '<div class="mmatch"><b>' + (match.scores[j.id] || 0) + '%</b><small>match</small></div>' : "") +
      "</div>" +
    "</div></article>";
}
function render(){
  const listEl = el("list");
  if (JOBS.length === 0) {
    el("count").textContent = "";
    listEl.innerHTML = '<div class="empty"><b>No fresh jobs today.</b><br>New postings land every morning - check back after 6 AM IST.</div>';
    el("more").hidden = true;
    return;
  }
  const list = filtered();
  const page = list.slice(0, shown);
  const lvl = state.level !== "all" ? LVL_LABEL[state.level] : "";
  const few = lvl && list.length > 0 && list.length <= 10
    ? " - only " + list.length + " fit " + lvl + " today" : "";
  if (match.on) {
    el("count").textContent = "Showing " + page.length + " of " + list.length + " jobs that match your resume, out of " + JOBS.length + " scored" + (lvl ? " · " + lvl : "") + few;
    el("matchbar").hidden = false;
    el("matchbar-text").textContent = "Sorted by how well each job matches your resume. Jobs under " + MATCH_MIN + "% are hidden.";
  } else {
    el("count").textContent = "Showing " + page.length + " of " + list.length + " jobs" + (lvl ? " · " + lvl : "") + few;
    el("matchbar").hidden = true;
  }
  listEl.innerHTML = page.length ? page.map(card).join("")
    : (lvl ? '<div class="empty"><b>Nothing in ' + esc(lvl) + ' today.</b><br>Switch back to All to see the other ' + JOBS.length + ' jobs.</div>'
           : '<div class="empty">No jobs match these filters. Try widening them.</div>');
  const more = el("more");
  if (more) {
    const left = list.length - page.length;
    more.hidden = left <= 0;
    more.textContent = "Show " + Math.min(PAGE, left) + " more jobs";
  }
}
(function buildFieldChips(){
  const counts = {};
  JOBS.forEach(j => { const f = j.field || "Other"; counts[f] = (counts[f] || 0) + 1; });
  const fields = Object.keys(counts).sort((a, b) => counts[b] - counts[a]);
  const box = el("field-chips");
  if (fields.length < 2) { box.style.display = "none"; return; }
  box.innerHTML = '<button class="chip active" data-g="field" data-f="all">All fields</button>' +
    fields.map(f => '<button class="chip" data-g="field" data-f="' + esc(f) + '">' + esc(f) +
      ' <span class="n">' + counts[f] + '</span></button>').join("");
})();
document.querySelectorAll(".chip").forEach(c => c.onclick = () => {
  document.querySelectorAll('.chip[data-g="' + c.dataset.g + '"]').forEach(x => x.classList.remove("active"));
  c.classList.add("active");
  state[c.dataset.g] = c.dataset.f;
  shown = PAGE;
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
el("search").oninput = e => { state.q = e.target.value.toLowerCase(); shown = PAGE; render(); };
el("sort").onchange = e => { state.sort = e.target.value; shown = PAGE; render(); };
el("more").onclick = () => { shown += PAGE; render(); };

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

function setMatchSort(on){
  const sel = el("sort");
  let o = sel.querySelector('option[value="match"]');
  if (on && !o) { o = document.createElement("option"); o.value = "match"; o.textContent = "Best match to my resume"; sel.insertBefore(o, sel.firstChild); }
  if (!on && o) o.remove();
  sel.value = on ? "match" : "fit";
  state.sort = sel.value;
}
window.JR_MATCH = {
  set(scores){ match.on = true; match.scores = scores || {}; shown = PAGE; setMatchSort(true); render(); },
  clear(){ match.on = false; match.scores = {}; shown = PAGE; setMatchSort(false); render(); }
};
el("matchbar-off").onclick = () => el("mm-clear").click();

render();
</script>
<script id="matcher-script">
(function(){
  var SKILLS = ["python","java","javascript","typescript","c","c++","c#","sql","html","css","react","node","django","flask","fastapi","streamlit","pandas","numpy","matplotlib","scikit-learn","sklearn","tensorflow","keras","pytorch","opencv","mediapipe","nlp","computer vision","deep learning","machine learning","data analysis","statistics","excel","power bi","tableau","git","github","docker","kubernetes","linux","aws","azure","gcp","mongodb","postgresql","mysql","sqlite","rest api","json","verilog","vhdl","fpga","arduino","esp8266","esp32","raspberry pi","pcb design","pcb","kicad","embedded systems","embedded c","microcontroller","microcontrollers","iot","matlab","simulink","autocad","ltspice","multisim","asic","rf","soldering","communication","teamwork","problem solving","leadership","presentation","documentation","testing","debugging","agile","scrum","research","uart","spi","i2c","rtl","cmos","systemverilog","uvm","sta","dft","arm","stm32","altium","cadence","virtuoso","tcl","perl","bash","dsp","signal processing","digital design","analog","firmware","rtos","freertos","mqtt","modbus","instrumentation","plc","scada","power electronics","vlsi","soc","semiconductor","solidworks","ansys","catia","creo","manufacturing","quality control","calibration","labview","smt","inspection","troubleshooting","schematics","circuit design","sensors","robotics","embedded","hardware",
"seo","google analytics","google ads","social media","social media marketing","content writing","copywriting","blogging","wordpress","canva","photoshop","illustrator","premiere pro","after effects","figma","adobe","email marketing","crm","salesforce","hubspot","zoho","market research","branding","campaigns","digital marketing","marketing","sales","lead generation","customer service","customer support","zendesk","cold calling","negotiation","community management","public relations","event management","video editing","graphic design","design thinking",
"recruitment","talent acquisition","sourcing","screening","onboarding","payroll","hrms","human resources","interviewing","employee engagement","performance management",
"accounting","tally","gst","taxation","bookkeeping","financial analysis","financial modelling","sap","audit","invoicing","quickbooks","erp",
"revit","staad pro","etabs","quantity surveying","construction management","surveying","site supervision","estimation","project management","primavera","ms project",
"power systems","switchgear","substation","etap","electrical design","transformer","wiring","energy management",
"fusion 360","nx","mastercam","cnc","gdt","lean","six sigma","thermodynamics","hvac","maintenance","production planning","inventory","supply chain","procurement","logistics","warehouse",
"manual testing","selenium","test cases","api testing","postman","automation testing","regression testing","qa","jira","confluence","bug reporting",
"business analysis","requirement gathering","stakeholder management","wireframing","ux","ui design","product management","forecasting","reporting","ms office","powerpoint","google sheets","vlookup","pivot tables","data visualization","data entry","copy editing","proofreading",
"kotlin","swift","flutter","react native","spring boot","laravel","php","ruby","rust","scala","vba","power query","etl","airflow","spark","hadoop","big data","looker","qlik","cloud","devops","jenkins","terraform","ansible","ci/cd","microservices","graphql","redis","kafka","oop","data structures","algorithms","operating systems","computer networks","dbms","cyber security","penetration testing","networking","ccna","firewall"];
  var STOP = {};
  ("a an the and or of to in for with on at by from as is are was were be been being this that these those it its we you your our their his her they he she i my me our us not no if then than so such can will would should could may might must have has had do does did about into over under between within without across per via using use used more most less least other others same also very just only any all each both few many much some own role job work working experience skills skill year years month months team teams company candidate candidates please apply application position positions looking required require requirements responsibilities responsibility including include includes etc").split(" ");
  for (var i=0;i<STOP.length;i++) STOP[STOP[i]]=1;
  var BOIL="reports report reporting senior junior guidance support team member members including includes strong good excellent ability able knowledge understanding plus preferred must nice join looking candidate applicants".split(" ");
  for (var b2i=0;b2i<BOIL.length;b2i++) STOP[BOIL[b2i]]=1;
  // filler words in a job title; they say nothing about fit
  var GEN = {};
  ("engineer engineering senior junior fresher trainee intern internship lead sr jr experienced immediate urgent hiring opening position role job amp the and for of in at a an").split(" ").forEach(function(w){ GEN[w]=1; });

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
    for (var i=0;i<w.length;i++){ var x=w[i].replace(/\\.+$/,""); if(x.length>0) m[stem(x)]=x; }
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
  // how much of the job title the resume already speaks to, ignoring filler words
  function titleCoverage(title, rset, rlow){
    var w = (title||"").toLowerCase().match(/[a-z0-9+#.]+/g) || [], uniq=[], seen={};
    for (var i=0;i<w.length;i++){
      var x=w[i];
      if (x.length>1 && !GEN[x] && !seen[x]) { seen[x]=1; uniq.push(x); }
    }
    if (!uniq.length) return 0;
    var hit=0;
    for (var j=0;j<uniq.length;j++){
      if (rset[stem(uniq[j])] || rlow.indexOf(" "+uniq[j])>=0) hit++;
    }
    return hit/uniq.length;
  }
  function jobText(j){
    return [j.title, j.company, j.industry, (j.skills||[]).join(" "), j.snippet||""]
      .filter(Boolean).join(". ").replace(/\\*\\*/g,"");
  }
  // score every job: 45% skill overlap, 30% job-title overlap, 25% wording overlap
  function scoreJobs(resume){
    var rset = stemSet(resume), rs = skillsIn(resume),
        rlow = " " + resume.toLowerCase().replace(/\\s+/g," ") + " ";
    var scores = {}, rows = [], gaps = {};
    for (var i=0;i<JOBS.length;i++){
      var j = JOBS[i], txt = jobText(j);
      var word = cosine(resume, txt);
      var askedMap = skillsIn(txt), asked = [], hit = [], missing = [];
      for (var s in askedMap){ asked.push(s); if (rs[s]) hit.push(s); else missing.push(s); }
      var scov = asked.length ? hit.length / Math.max(asked.length, 3) : 0;
      var tcov = titleCoverage(j.title, rset, rlow);
      var score = Math.round(100 * (0.45*scov + 0.30*tcov + 0.25*Math.min(1, word/0.35)));
      scores[j.id] = score;
      rows.push({ id: j.id, score: score, missing: missing });
    }
    rows.sort(function(a,b){ return b.score - a.score; });
    // skills the strongest matches ask for that the resume does not show
    for (var r=0; r<rows.length && r<8; r++){
      for (var m=0; m<rows[r].missing.length; m++){
        gaps[rows[r].missing[m]] = (gaps[rows[r].missing[m]] || 0) + 1;
      }
    }
    var gapList = Object.keys(gaps).sort(function(a,b){ return gaps[b]-gaps[a]; }).slice(0,10);
    return { scores: scores, rows: rows, resumeSkills: Object.keys(rs).sort(), gaps: gapList };
  }

  var PDF_LIB = "https://cdnjs.cloudflare.com/ajax/libs/pdf.js/3.11.174/pdf.min.js";
  var PDF_WORKER = "https://cdnjs.cloudflare.com/ajax/libs/pdf.js/3.11.174/pdf.worker.min.js";
  function loadScript(src){
    return new Promise(function(res, rej){
      var s = document.createElement("script");
      s.src = src; s.async = true;
      s.onload = function(){ res(); };
      s.onerror = function(){ rej(new Error("script " + src)); };
      document.head.appendChild(s);
    });
  }
  function readPdf(file){
    var ready = window.pdfjsLib ? Promise.resolve() : loadScript(PDF_LIB);
    return ready.then(function(){
      if (!window.pdfjsLib) throw new Error("no pdf reader");
      window.pdfjsLib.GlobalWorkerOptions.workerSrc = PDF_WORKER;
      return new Promise(function(res, rej){
        var fr = new FileReader();
        fr.onload = function(){ res(new Uint8Array(fr.result)); };
        fr.onerror = function(){ rej(new Error("read")); };
        fr.readAsArrayBuffer(file);
      });
    }).then(function(bytes){
      return window.pdfjsLib.getDocument({ data: bytes }).promise;
    }).then(function(doc){
      var pages = [];
      function step(n){
        if (n > doc.numPages) return Promise.resolve(pages);
        return doc.getPage(n).then(function(pg){ return pg.getTextContent(); }).then(function(tc){
          var line = [];
          for (var i=0;i<tc.items.length;i++) line.push(tc.items[i].str);
          pages.push(line.join(" "));
          return step(n+1);
        });
      }
      return step(1);
    }).then(function(pages){ return pages.join("\\n"); });
  }
  function readTextFile(file){
    return new Promise(function(res, rej){
      var fr = new FileReader();
      fr.onload = function(){ res(String(fr.result || "")); };
      fr.onerror = function(){ rej(new Error("read")); };
      fr.readAsText(file);
    });
  }
  function escText(s){ var d = document.createElement("div"); d.textContent = s || ""; return d.innerHTML; }

  var fileEl = document.getElementById("mm-file"),
      nameEl = document.getElementById("mm-fname"),
      upEl   = document.getElementById("mm-up"),
      R      = document.getElementById("mm-resume"),
      tog    = document.getElementById("mm-toggle"),
      runBtn = document.getElementById("mm-run"),
      clearBtn = document.getElementById("mm-clear"),
      warn   = document.getElementById("mm-warn"),
      out    = document.getElementById("mm-out");

  var resumeText = "";

  function showWarn(msg){ warn.textContent = msg; warn.hidden = false; }
  function hideWarn(){ warn.hidden = true; }

  tog.addEventListener("click", function(){
    var open = R.hidden;
    R.hidden = !open;
    tog.setAttribute("aria-expanded", open ? "true" : "false");
    tog.textContent = open ? "Hide the paste box" : "Or paste the resume text";
    if (open) R.focus();
  });

  function runMatch(){
    var text = (resumeText || R.value || "").trim();
    hideWarn();
    if (!text){
      showWarn("Upload a resume file, or paste the resume text, then press Find matching jobs.");
      return;
    }
    var words = toks(text).length;
    if (words < 40){
      showWarn("That resume text is only " + words + " readable words. Upload the full PDF or paste the whole resume.");
      return;
    }
    if (typeof JOBS === "undefined" || !JOBS || !JOBS.length){
      showWarn("There are no jobs loaded to match against right now. Try again after the next morning refresh.");
      return;
    }
    var res = scoreJobs(text), matched = 0;
    for (var k in res.scores) if (res.scores[k] >= MATCH_MIN) matched++;
    document.getElementById("mm-nmatch").textContent = matched;
    document.getElementById("mm-nskills").textContent = res.resumeSkills.length;
    document.getElementById("mm-words").textContent = words;
    document.getElementById("mm-skills").innerHTML = res.resumeSkills.length
      ? res.resumeSkills.map(function(s){ return "<span>" + escText(s) + "</span>"; }).join("")
      : "<em>No tracked skills found. Add a skills section listing the tools and languages you actually use.</em>";
    document.getElementById("mm-gaps").innerHTML = res.gaps.length
      ? res.gaps.map(function(s){ return "<span>" + escText(s) + "</span>"; }).join("")
      : "<em>Nothing obvious: the top matches ask for skills your resume already shows.</em>";
    out.className = "mmout on";
    clearBtn.hidden = false;
    if (!matched){
      showWarn("No job today reached " + MATCH_MIN + "% against this resume, so the full list below is unfiltered. Try a fuller version of the resume, or paste the text.");
      if (window.JR_MATCH) window.JR_MATCH.clear();
      return;
    }
    if (window.JR_MATCH) window.JR_MATCH.set(res.scores);
    if (window.posthog && window.posthog.capture) {
      window.posthog.capture("resume_matched", { jobs_matched: matched, skills_found: res.resumeSkills.length, words_read: words });
    }
    var bar = document.getElementById("matchbar");
    if (bar && bar.scrollIntoView) bar.scrollIntoView({ behavior: "smooth", block: "start" });
  }

  fileEl.addEventListener("change", function(){
    var f = fileEl.files && fileEl.files[0];
    resumeText = "";
    hideWarn();
    if (!f){ nameEl.textContent = "No file chosen yet"; return; }
    var name = f.name || "resume";
    var ext = (name.split(".").pop() || "").toLowerCase();
    if (f.size > 5 * 1024 * 1024){
      fileEl.value = ""; nameEl.textContent = "No file chosen yet";
      showWarn("That file is over 5 MB. Upload the PDF or TXT version of the resume.");
      return;
    }
    nameEl.innerHTML = "Chosen: <b>" + escText(name) + "</b>";
    if (ext === "docx" || ext === "doc"){
      showWarn("Word files cannot be read in the browser. Open the file, save it as PDF (or paste the text below), then upload that.");
      return;
    }
    if (ext === "pdf"){
      runBtn.disabled = true;
      nameEl.innerHTML = "Reading " + escText(name) + "...";
      readPdf(f).then(function(t){
        resumeText = t;
        runBtn.disabled = false;
        nameEl.innerHTML = "Chosen: <b>" + escText(name) + "</b>";
        if (toks(t).length < 40){
          showWarn("That PDF gave us almost no text (" + toks(t).length + " words). It is probably a scan of the page, so paste the resume text below instead.");
          return;
        }
        runMatch();
      }).catch(function(){
        resumeText = ""; runBtn.disabled = false;
        nameEl.textContent = "No file chosen yet";
        showWarn("This browser could not read that PDF (the PDF reader did not load). Paste the resume text below instead.");
      });
      return;
    }
    readTextFile(f).then(function(t){
      resumeText = t;
      if (toks(t).length < 40){
        showWarn("That file gave us almost no text. Paste the resume text below instead.");
        return;
      }
      runMatch();
    }).catch(function(){
      resumeText = "";
      showWarn("Could not read that file. Paste the resume text below instead.");
    });
  });

  runBtn.addEventListener("click", runMatch);

  clearBtn.addEventListener("click", function(){
    fileEl.value = ""; R.value = ""; R.hidden = true;
    tog.setAttribute("aria-expanded","false");
    tog.textContent = "Or paste the resume text";
    resumeText = ""; nameEl.textContent = "No file chosen yet";
    hideWarn(); out.className = "mmout"; clearBtn.hidden = true;
    if (window.JR_MATCH) window.JR_MATCH.clear();
  });

  ["dragenter","dragover"].forEach(function(ev){
    upEl.addEventListener(ev, function(e){ e.preventDefault(); upEl.classList.add("hot"); });
  });
  ["dragleave","drop"].forEach(function(ev){
    upEl.addEventListener(ev, function(e){ e.preventDefault(); upEl.classList.remove("hot"); });
  });
  upEl.addEventListener("drop", function(e){
    var f = e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files[0];
    if (!f) return;
    try {
      var dt = new DataTransfer();
      dt.items.add(f);
      fileEl.files = dt.files;
    } catch(err){}
    var evt;
    try { evt = new Event("change"); } catch(err){ evt = document.createEvent("Event"); evt.initEvent("change", true, true); }
    fileEl.dispatchEvent(evt);
  });
})();
</script>

<script id="jr-auth">/* Job Radar accounts: email one-time-code sign-in, saved and applied jobs.
   Self-contained: builds its own UI, so the page markup stays untouched.
   Nothing is stored unless someone signs in. */
(function () {
  var SB_URL = "https://fslwfvmlvvobewqpnodt.supabase.co";
  var SB_KEY = "sb_publishable_zh_hngKiyoTBg-edwGaPTw_PGTW4Smy";
  var SDK = "https://cdn.jsdelivr.net/npm/@supabase/supabase-js@2/dist/umd/supabase.js";
  var configured = SB_URL.indexOf("PLACEHOLDER") < 0 && SB_KEY.indexOf("PLACEHOLDER") < 0;

  var sb = null, user = null, mine = {};   // job_id -> {state, applied_at}
  var byId = function (id) { return document.getElementById(id); };

  var CSS = ""
    + "#jr-auth-wrap{display:flex;gap:10px;align-items:center}"
    + "#jr-auth-wrap button{background:none;border:1px solid var(--line,#e3e7ec);color:var(--ink-2,#5b6470);"
    + "border-radius:9px;padding:7px 13px;font-size:.85rem;font-weight:600;cursor:pointer}"
    + "#jr-auth-wrap button:hover{border-color:var(--accent,#0a66c2);color:var(--accent,#0a66c2)}"
    + "#jr-auth-wrap .who{font-size:.8rem;color:var(--ink-2,#5b6470);max-width:170px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}"
    + "#jr-auth-panel{position:fixed;inset:0;background:#17202b66;display:none;align-items:center;justify-content:center;z-index:200;padding:18px}"
    + "#jr-auth-panel.on{display:flex}"
    + "#jr-auth-card{background:#fff;border-radius:14px;max-width:400px;width:100%;padding:24px;box-shadow:0 18px 50px #17202b33}"
    + "#jr-auth-card h3{font-size:1.1rem;margin-bottom:8px}"
    + "#jr-auth-card p{font-size:.86rem;color:#5b6470;line-height:1.5;margin-bottom:12px}"
    + "#jr-auth-card input{width:100%;border:1px solid #e3e7ec;border-radius:9px;padding:11px 13px;font-size:.92rem;margin-bottom:10px}"
    + "#jr-auth-card .go{width:100%;background:#0a66c2;color:#fff;border:0;border-radius:9px;padding:11px;font-weight:600;font-size:.92rem;cursor:pointer}"
    + "#jr-auth-card .go[disabled]{opacity:.6;cursor:default}"
    + "#jr-auth-card .close{background:none;border:0;color:#8a94a1;font-size:.82rem;cursor:pointer;margin-top:10px;padding:0}"
    + "#jr-auth-msg{font-size:.82rem;color:#b42318;min-height:1em;margin-bottom:8px}"
    + ".jr-state{display:inline-block;font-size:.7rem;font-weight:700;letter-spacing:.4px;text-transform:uppercase;"
    + "padding:3px 9px;border-radius:999px;margin-left:8px}"
    + ".jr-state.saved{background:#eef5fd;color:#084d94}.jr-state.applied{background:#ecfdf3;color:#15803d}"
    + ".jr-apply-btn{background:none;border:0;color:#0a66c2;font-size:.83rem;font-weight:600;cursor:pointer;padding:6px 0 0}"
    + "#jr-my{display:none;margin:26px 0 6px;background:#fff;border:1px solid #e3e7ec;border-radius:14px;padding:20px 22px}"
    + "#jr-my.on{display:block}"
    + "#jr-my h2{font-size:1.1rem;margin-bottom:4px}"
    + "#jr-my p.sub{font-size:.86rem;color:#5b6470;margin-bottom:12px}"
    + ".jr-row{display:flex;gap:10px;align-items:baseline;justify-content:space-between;border-top:1px solid #eef1f4;padding:10px 0}"
    + ".jr-row:first-of-type{border-top:0}"
    + ".jr-row a{color:#17202b;font-weight:600;font-size:.92rem;text-decoration:none}"
    + ".jr-row a:hover{color:#0a66c2;text-decoration:underline}"
    + ".jr-row .co{color:#5b6470;font-size:.82rem}"
    + ".jr-row button{background:none;border:0;color:#8a94a1;font-size:.78rem;cursor:pointer}"
    + ".jr-row button:hover{color:#b42318}";

  function style() {
    var s = document.createElement("style");
    s.textContent = CSS;
    document.head.appendChild(s);
  }

  function nav() {
    var links = document.querySelector(".nav-links");
    if (!links || byId("jr-auth-wrap")) return;
    var wrap = document.createElement("span");
    wrap.id = "jr-auth-wrap";
    wrap.innerHTML = '<button type="button" id="jr-signin">Sign in</button>';
    links.appendChild(wrap);
    var my = document.createElement("a");
    my.href = "#my-jobs"; my.id = "jr-my-link"; my.textContent = "My Jobs"; my.style.display = "none";
    links.insertBefore(my, links.querySelector(".updated-pill") || null);
    byId("jr-signin").onclick = function () { openPanel(); };
  }

  function panel() {
    if (byId("jr-auth-panel")) return;
    var p = document.createElement("div");
    p.id = "jr-auth-panel";
    p.innerHTML = ''
      + '<div id="jr-auth-card" role="dialog" aria-modal="true" aria-label="Sign in to Job Radar">'
      + '<h3>Sign in to Job Radar</h3>'
      + '<p>We email you a sign-in link. No password, no Google account.</p>'
      + '<p>What we store: your email address, and which jobs you save or mark as applied. '
      + 'Your resume is still read in your browser and never uploaded or stored.</p>'
      + '<div id="jr-auth-msg"></div>'
      + '<input id="jr-email" type="email" inputmode="email" autocomplete="email" placeholder="you@example.com" aria-label="Your email address">'
      + '<button type="button" class="go" id="jr-send">Email me a sign-in link</button>'
      + '<button type="button" class="close" id="jr-close">Close</button>'
      + '</div>';
    document.body.appendChild(p);
    byId("jr-close").onclick = function () { p.classList.remove("on"); };
    p.onclick = function (e) { if (e.target === p) p.classList.remove("on"); };
    byId("jr-send").onclick = sendCode;
  }

  function msg(t) { var m = byId("jr-auth-msg"); if (m) m.textContent = t || ""; }

  function openPanel() {
    if (!configured) { alert("Sign-in is not switched on yet."); return; }
    panel();
    byId("jr-auth-panel").classList.add("on");
    byId("jr-email").focus();
  }

  function loadSdk(cb) {
    if (window.supabase && window.supabase.createClient) return cb(null);
    var s = document.createElement("script");
    s.src = SDK;
    s.onload = function () { cb(null); };
    s.onerror = function () { cb(new Error("load")); };
    document.head.appendChild(s);
  }

  function client(cb) {
    if (sb) return cb(null, sb);
    loadSdk(function (err) {
      if (err) { msg("Could not load the sign-in library. Check your connection."); return cb(err); }
      sb = window.supabase.createClient(SB_URL, SB_KEY);
      cb(null, sb);
    });
  }

  function sendCode() {
    var email = (byId("jr-email").value || "").trim();
    if (!/^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(email)) { msg("That does not look like an email address."); return; }
    msg("");
    byId("jr-send").disabled = true;
    client(function (err, c) {
      if (err) { byId("jr-send").disabled = false; return; }
      c.auth.signInWithOtp({
        email: email,
        options: { shouldCreateUser: true, emailRedirectTo: location.origin + location.pathname }
      }).then(function (r) {
        byId("jr-send").disabled = false;
        if (r.error) { msg(r.error.message); return; }
        byId("jr-email").value = "";
        byId("jr-auth-msg").style.color = "#15803d";
        byId("jr-auth-msg").textContent = "Link sent to " + email
          + ". Open it in this browser and you are signed in. It can take a minute, and check spam the first time.";
      });
    });
  }

  function fail(t) {
    var m = byId("jr-my-msg");
    if (m) { m.style.color = "#b91c1c"; m.textContent = t || ""; }
    var a = byId("jr-auth-msg");
    if (a) { a.style.color = "#b91c1c"; a.textContent = t || ""; }
  }
  function clearMsg() {
    var m = byId("jr-my-msg");
    if (m) m.textContent = "";
    var a = byId("jr-auth-msg");
    if (a) { a.style.color = "#15803d"; a.textContent = ""; }
  }

  function guestList() {
    try { var a = JSON.parse(localStorage.getItem("jr-saved") || "[]"); return Array.isArray(a) ? a : []; }
    catch (e) { return []; }
  }
  function pendingGuest() {
    return guestList().filter(function (id) { return !mine[id]; });
  }

  function paintHeart(id, on) {
    document.querySelectorAll('.save[data-id="' + id + '"]').forEach(function (b) {
      b.classList.toggle("saved", on);
      b.textContent = on ? "\u2665" : "\u2661";
      b.setAttribute("aria-label", on ? "Unsave job" : "Save job");
    });
  }

  function signedIn(u) {
    user = u;
    accountMode = !!u;
    importDismissed = false;
    var wrap = byId("jr-auth-wrap");
    var link = byId("jr-my-link");
    if (!u) {
      // sign-out: drop every trace of that account from the page, then fall back
      // to whatever this browser had saved while nobody was signed in
      mine = {};
      accountMine = {};
      saved.clear();
      guestList().forEach(function (id) { saved.add(id); });
    }
    if (!wrap) return;
    if (u) {
      clearMsg();
      wrap.innerHTML = '<span class="who" title="' + u.email + '">' + u.email + '</span>'
        + '<button type="button" id="jr-signout">Sign out</button>';
      byId("jr-signout").onclick = function () { sb.auth.signOut(); };
      if (link) link.style.display = "";
      pull();
    } else {
      wrap.innerHTML = '<button type="button" id="jr-signin">Sign in</button>';
      byId("jr-signin").onclick = openPanel;
      if (link) link.style.display = "none";
      byId("jr-my").classList.remove("on");
      renderImport(); renderMy(); markCards();
    }
  }

  function pull() {
    if (!sb || !user) return;
    sb.from("saved_jobs").select("job_id,state,applied_at").then(function (r) {
      if (r && r.error) { fail("Could not load your saved jobs: " + r.error.message); return; }
      mine = {};
      (r.data || []).forEach(function (row) { mine[row.job_id] = row; });
      accountMine = mine;
      renderImport(); renderMy(); markCards();
    }, function () { fail("Could not reach your account. Check your connection and reload."); });
  }

  // Jobs saved on this device before signing in are offered once, explicitly.
  // Nothing is copied into an account until that user says so.
  var importDismissed = false;
  function renderImport() {
    var box = byId("jr-import");
    if (!box) return;
    var ids = user && !importDismissed ? pendingGuest() : [];
    if (!ids.length) { box.innerHTML = ""; box.style.display = "none"; return; }
    box.style.display = "";
    box.innerHTML = '<p class="sub">This browser has ' + ids.length + ' saved job' + (ids.length === 1 ? "" : "s")
      + ' from before you signed in. Add ' + (ids.length === 1 ? "it" : "them") + ' to your account?</p>'
      + '<p><button type="button" id="jr-import-yes">Add ' + (ids.length === 1 ? "it" : "them") + '</button> '
      + '<button type="button" id="jr-import-no">Not now</button></p>';
    byId("jr-import-yes").onclick = importGuest;
    byId("jr-import-no").onclick = function () { importDismissed = true; renderImport(); };
  }

  function importGuest() {
    var ids = pendingGuest();
    if (!ids.length || !user) return;
    var rows = ids.map(function (id) { return { user_id: user.id, job_id: id, state: "saved" }; });
    sb.from("saved_jobs").upsert(rows, { onConflict: "user_id,job_id" }).then(function (r) {
      if (r && r.error) { fail("Could not add those to your account: " + r.error.message); return; }
      // they live in the account now, so they must leave this browser-wide list
      localStorage.removeItem("jr-saved");
      saved.clear();
      ids.forEach(function (id) { if (!mine[id]) mine[id] = { job_id: id, state: "saved" }; });
      accountMine = mine;
      clearMsg(); renderImport(); renderMy(); markCards();
    }, function () { fail("Could not reach your account, so nothing was added."); });
  }

  function setState(id, state) {
    if (!user) return;
    var row = { user_id: user.id, job_id: id, state: state };
    if (state === "applied") row.applied_at = new Date().toISOString();
    sb.from("saved_jobs").upsert(row, { onConflict: "user_id,job_id" }).then(function (r) {
      if (r && r.error) {
        fail("That did not save to your account: " + r.error.message);
        paintHeart(id, !!mine[id]); markCards();
        return;
      }
      clearMsg();
      mine[id] = row; accountMine = mine;
      paintHeart(id, true); renderMy(); markCards();
    }, function () {
      fail("That did not save to your account. Check your connection and try again.");
      paintHeart(id, !!mine[id]); markCards();
    });
  }

  function drop(id) {
    if (!user) return;
    sb.from("saved_jobs").delete().eq("user_id", user.id).eq("job_id", id).then(function (r) {
      if (r && r.error) {
        fail("That did not remove from your account: " + r.error.message);
        paintHeart(id, !!mine[id]); markCards();
        return;
      }
      clearMsg();
      delete mine[id]; accountMine = mine;
      paintHeart(id, false); renderMy(); markCards();
    }, function () {
      fail("That did not remove from your account. Check your connection and try again.");
      paintHeart(id, !!mine[id]); markCards();
    });
  }

  function jobById(id) {
    if (typeof JOBS === "undefined") return null;
    for (var i = 0; i < JOBS.length; i++) if (JOBS[i].id === id) return JOBS[i];
    return null;
  }

  function mySection() {
    if (byId("jr-my")) return byId("jr-my");
    var s = document.createElement("section");
    s.id = "jr-my";
    s.setAttribute("aria-label", "My jobs");
    s.innerHTML = '<h2>My Jobs</h2><p class="sub">The jobs you saved or marked as applied, kept against your email. '
      + 'Email alerts about these jobs are not switched on yet.</p><div id="jr-import"></div>'
      + '<p id="jr-my-msg" class="sub" role="status"></p><div id="jr-my-list"></div>';
    var list = byId("list");
    if (list && list.parentNode) list.parentNode.insertBefore(s, list);
    return s;
  }

  function renderMy() {
    var box = byId("jr-my-list");
    if (!box) return;
    var ids = Object.keys(mine);
    if (!ids.length) {
      box.innerHTML = '<p class="sub">Nothing yet. Use the heart to save a job, or "I applied" on a job you applied to.</p>';
      return;
    }
    var rows = ids.map(function (id) {
      var j = jobById(id) || {};
      var st = mine[id].state || "saved";
      return '<div class="jr-row"><span><a href="' + (j.url || "#") + '" target="_blank" rel="noopener">'
        + (j.title || id) + '</a><span class="jr-state ' + st + '">' + st + '</span><br>'
        + '<span class="co">' + (j.company || "") + (j.location ? " · " + j.location : "") + '</span></span>'
        + '<button type="button" data-drop="' + id + '">Remove</button></div>';
    });
    box.innerHTML = rows.join("");
    box.querySelectorAll("[data-drop]").forEach(function (b) {
      b.onclick = function () { drop(b.getAttribute("data-drop")); };
    });
  }

  function markCards() {
    document.querySelectorAll("#list .job").forEach(function (card) {
      var heart = card.querySelector(".save");
      if (!heart) return;
      var id = heart.dataset.id;
      var state = mine[id] && mine[id].state;
      var actions = card.querySelector(".job-actions");
      var old = card.querySelector(".jr-apply-btn");
      if (old) old.remove();
      var tag = card.querySelector(".jr-state");
      if (state) {
        if (!tag) {
          tag = document.createElement("span");
          var h3 = card.querySelector("h3");
          if (h3) h3.appendChild(tag);
        }
        tag.className = "jr-state " + state;
        tag.textContent = state;
      } else if (tag) {
        tag.remove();
      }
      if (accountMode) paintHeart(id, !!state);
      if (user && actions && state !== "applied") {
        var b = document.createElement("button");
        b.type = "button"; b.className = "jr-apply-btn"; b.textContent = "I applied";
        b.onclick = function () { setState(id, "applied"); };
        actions.appendChild(b);
      }
    });
  }

  function boot() {
    if (!configured) return;           // no project connected yet: leave the page exactly as it is
    style(); nav(); panel(); mySection();
    client(function (err, c) {
      if (err) return;
      c.auth.getSession().then(function (r) {
        signedIn(r.data && r.data.session ? r.data.session.user : null);
      });
      c.auth.onAuthStateChange(function (ev, session) {
        signedIn(session ? session.user : null);
      });
    });
    // the heart is the page's own save control: when signed in, the account owns it
Job Radar - daily job collector and ranker for freshers in every field.
Runs once a day via GitHub Actions, or manually with: python scrape_jobs.py
Outputs: index.html (dashboard), jobs.csv, data/jobs.json
"""

import hashlib
import json
import os
import re
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone, timedelta

import pandas as pd
from jobspy import scrape_jobs

# ------------------- EDIT YOUR SEARCH HERE -------------------
# Every field the site covers, with the search terms that feed it.
# The field name becomes a filter chip on the page. Add or remove freely.
FIELD_TERMS = {
    "Electronics": ["embedded engineer", "VLSI engineer", "electronics engineer",
                    "hardware engineer fresher", "CAE engineer"],
    "Software": ["software developer fresher", "full stack developer fresher"],
    "Data": ["data analyst fresher"],
    "Mechanical": ["mechanical design engineer fresher"],
    "Civil": ["civil engineer fresher"],
    "Electrical": ["electrical engineer fresher"],
    "Marketing": ["digital marketing fresher"],
    "Business": ["business analyst fresher"],
    "Content": ["content writer fresher"],
    "HR": ["hr recruiter fresher"],
    "QA": ["qa engineer fresher"],
}

# The cities you can work in.
LOCATIONS = ["Chennai", "Bengaluru", "Coimbatore"]

# Job sites to search. "indeed" and "linkedin" work best.
# You can add "naukri", but it sometimes blocks automated searches.
SITES = ["indeed", "linkedin"]

# How many results to pull per search (higher = slower, more jobs)
RESULTS_WANTED = 12

# Only keep jobs posted in the last N hours (168 = 1 week)
HOURS_OLD = 168
# --------------------------------------------------------------

# Points for looking like a fresher job, whatever the field.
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

# No field gets a head start. A job earns points for being fresher-friendly
# and for naming skills we recognise, whichever field it is in. Which field
# suits a person is decided by their resume, not by this score.
BASE_POINTS = 4

# Skills we recognise on a posting (matched against title + description).
SKILL_TAGS = [
    # engineering and electronics
    "Embedded C", "C++", "Python", "Verilog", "VHDL", "SystemVerilog",
    "UVM", "FPGA", "ASIC", "RTL Design", "MATLAB", "Simulink", "ANSYS",
    "HyperMesh", "OptiStruct", "FEA", "CFD", "IoT", "PCB Design",
    "Altium", "KiCad", "RTOS", "FreeRTOS", "Linux", "CAN", "I2C", "SPI",
    "UART", "ARM", "Microcontrollers", "STM32", "Arduino", "LabVIEW",
    "AutoCAD", "SolidWorks", "CREO", "CATIA", "PLC", "SCADA",
    "Signal Processing", "Antenna", "RF", "Power Electronics", "VLSI",
    "Analog Design", "Circuit Design", "Sensors", "Robotics", "Firmware",
    # software and data
    "Java", "JavaScript", "TypeScript", "React", "Node.js", "Django",
    "Flask", "FastAPI", "SQL", "MongoDB", "PostgreSQL", "MySQL",
    "REST API", "Git", "Docker", "Kubernetes", "AWS", "Azure", "GCP",
    "HTML", "CSS", "Pandas", "NumPy", "scikit-learn", "TensorFlow",
    "PyTorch", "OpenCV", "Machine Learning", "Deep Learning", "NLP",
    "Data Analysis", "Power BI", "Tableau", "Excel", "Statistics",
    "Selenium", "Manual Testing", "API Testing", "Postman", "JIRA",
    "Agile", "Scrum", "Data Structures", "OOP", "DBMS", "Networking",
    "Cyber Security", "Flutter", "React Native", "Kotlin", "PHP",
    # mechanical, civil, electrical
    "Fusion 360", "NX CAD", "Mastercam", "CNC", "GD&T", "Six Sigma",
    "Lean Manufacturing", "HVAC", "Thermodynamics", "Production Planning",
    "Quality Control", "Supply Chain", "Procurement", "Inventory",
    "Revit", "STAAD Pro", "ETABS", "Quantity Surveying", "Surveying",
    "Site Supervision", "Construction Management", "Estimation",
    "Project Management", "MS Project", "Primavera", "Power Systems",
    "Switchgear", "Substation", "ETAP", "Electrical Design", "Wiring",
    # marketing, content, business, HR, finance, support
    "SEO", "Google Analytics", "Google Ads", "Social Media Marketing",
    "Content Writing", "Copywriting", "Blogging", "WordPress", "Canva",
    "Photoshop", "Illustrator", "Premiere Pro", "Figma", "Email Marketing",
    "CRM", "Salesforce", "HubSpot", "Market Research", "Branding",
    "Lead Generation", "Digital Marketing", "Customer Service",
    "Customer Support", "Zendesk", "Business Analysis",
    "Requirement Gathering", "Stakeholder Management", "Wireframing",
    "Product Management", "Forecasting", "MS Office", "PowerPoint",
    "Google Sheets", "VLOOKUP", "Pivot Tables", "Data Visualization",
    "Recruitment", "Talent Acquisition", "Sourcing", "Screening",
    "Onboarding", "Payroll", "HRMS", "Employee Engagement",
    "Accounting", "Tally", "GST", "Taxation", "Bookkeeping",
    "Financial Analysis", "SAP", "Audit", "Invoicing", "ERP",
    "Communication", "Teamwork", "Problem Solving", "Leadership",
    "Presentation", "Documentation", "Research", "Negotiation",
]

JOB_TYPES = {
    "fulltime": "Full-time", "parttime": "Part-time",
    "internship": "Internship", "contract": "Contract",
    "temporary": "Temporary",
}


def score_job(title, summary=""):
    """Raw points for fresher fit, in any field. No category bonus, no category penalty."""
    t = str(title).lower()
    s400 = str(summary or "")[:400].lower()
    fresh = sum(p for w, p in FRESHER_KEYWORDS.items() if w in t or w in s400)
    senior = sum(p for w, p in SENIOR_KEYWORDS.items() if w in t)
    skills = len(find_skills(title, summary))
    return BASE_POINTS + fresh + senior + min(12, 3 * skills)


def display_score(raw):
    """Turn raw points into a friendly 0-99 score for the dashboard."""
    if raw <= 0:
        return 5
    return min(99, round(100 * min(1.0, raw / 60) ** 0.7))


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
    """Skills named on a posting. Short names need a real word boundary, so
    'AWS', 'SAP' or 'IoT' do not match inside another word."""
    text = (str(title) + " " + str(summary or "")).lower()
    found = []
    for skill in SKILL_TAGS:
        s = skill.lower()
        if len(s) <= 4:
            if re.search(r"(?<![a-z0-9+#])" + re.escape(s) + r"(?![a-z0-9+#])", text):
                found.append(skill)
        elif s in text:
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



# ---------------------------------------------------------------------------
# Company career pages, straight from the applicant tracking systems.
#
# Most product companies and startups publish their openings on an ATS, and
# every one of those ATSs exposes a public, unauthenticated job-board API that
# its own careers page calls. Those are the endpoints read here - no logins, no
# CAPTCHA or bot-check workarounds, nothing whose terms forbid it. Each job
# keeps the posting's own URL, so Apply goes to the company's posting and never
# to a search page.
#
# Big Indian services firms (TCS, Infosys, Wipro and the like) run their own
# portals with no public feed, so they are not covered here and cannot be.
# ---------------------------------------------------------------------------

ATS_GREENHOUSE = [
    "mongodb", "databricks", "stripe", "sigmoid", "zenoti", "gitlab",
    "hackerrank", "elastic", "twilio", "groww", "airbnb", "coinbase",
    "metropolis", "samsara", "flexport", "earnin", "druva", "figma",
    "brex", "robinhood", "reddit", "lyft", "pinterest", "asana",
    "instacart", "dropbox", "gusto", "clear", "discord", "airtable",
    "slice", "porter", "ramp",
]

ATS_LEVER = [
    "meesho", "zeta", "dozee", "cred", "fampay", "porter",
]

ATS_ASHBY = [
    "sarvam", "kong", "openai", "clickhouse", "vultr", "elevenlabs",
    "cerebras", "atlan", "diagrid", "notion", "temporal", "cartesia",
    "fal-ai", "amplitude", "deepgram", "zapier", "sierra", "ramp",
    "perplexity", "plaid", "baseten", "cohere", "langchain", "rogo",
    "decagon", "n8n", "supabase", "1password", "modal", "suno",
    "vanta", "hex", "tenex", "render", "reducto", "parloa",
    "sentry", "replit", "dust", "linear", "webflow", "openrouter",
    "coder", "workos", "attio", "astronomer", "synthesia", "tavus",
    "merge", "pika", "oyster", "glitch", "miro", "zilliz",
    "posthog", "infisical", "pinecone", "lancedb", "glide", "persona",
    "resend", "influxdata", "railway", "prefect", "materialize", "speakeasy",
    "llamaindex", "navi", "unstructured", "restate", "doppler", "inngest",
    "svix", "runway", "clerk", "checkly", "opsmill", "scaler",
    "weaviate", "stacker", "hightouch", "neon", "unit", "paragon",
    "bunny", "bubble",
]

ATS_SMARTRECRUITERS = [
    "Sutherland", "Continental", "RobertBosch", "Thales",
]

# Workable publishes one cross-company search for its own job board. It returns
# 20 per page and starts refusing above that, so we drive it with the same terms
# the rest of the site uses, one page each.
ATS_WORKABLE_TERMS = ["embedded engineer", "vlsi engineer", "electronics engineer",
                      "hardware engineer", "software developer", "full stack developer",
                      "data analyst", "mechanical design engineer", "civil engineer",
                      "electrical engineer", "digital marketing", "business analyst",
                      "content writer", "hr recruiter", "qa engineer", "graduate trainee"]

ATS_INDIA = ["india", "bengaluru", "bangalore", "hyderabad", "pune", "chennai", "mumbai",
             "gurgaon", "gurugram", "noida", "new delhi", "delhi", "ahmedabad", "kolkata",
             "jaipur", "indore", "coimbatore", "kochi", "cochin", "trivandrum",
             "thiruvananthapuram", "chandigarh", "mysore", "mysuru", "nagpur",
             "visakhapatnam", "bhubaneswar", "thane", "vadodara", "surat", "lucknow",
             "madurai", "trichy", "tiruchirappalli", "salem", "vellore", "tirupati",
             "warangal", "guntur", "nashik", "goa", "dehradun", "jodhpur", "udaipur",
             "raipur", "ranchi", "patna", "bhopal", "kanpur", "agra", "tirunelveli",
             "erode", "hosur", "manipal", "mangalore", "belgaum", "hubli", "aurangabad",
             "kolhapur", "solapur", "amritsar", "ludhiana", "jalandhar", "guwahati",
             "siliguri", "durgapur", "asansol", "cuttack", "rourkela", "tirupur",
             "tiruppur", "pondicherry", "puducherry", "nagercoil", "thoothukudi",
             "dindigul", "karur", "namakkal"]

ATS_FIELD_WORDS = {
    "Electronics": ["embedded", "vlsi", "electronics", "hardware", "asic", "fpga", "pcb", "rf ", "signal integrity", "verilog", "cae"],
    "Software": ["software", "developer", "full stack", "fullstack", "backend", "frontend", "web", "python", "java", "react", "node"],
    "Data": ["data analyst", "data science", "data engineer", "analytics", "machine learning", "business intelligence"],
    "Mechanical": ["mechanical", "design engineer", "cad", "solidworks", "catia", "hvac", "manufacturing"],
    "Civil": ["civil", "structural", "site engineer", "construction", "quantity survey"],
    "Electrical": ["electrical", "power system", "substation", "switchgear", "electric"],
    "Marketing": ["marketing", "seo", "social media", "brand", "growth", "campaign"],
    "Business": ["business analyst", "operations", "strategy", "consultant", "product manager", "sales"],
    "Content": ["content", "writer", "editor", "copywriter", "documentation"],
    "HR": ["hr ", "human resource", "recruit", "talent", "people operations"],
    "QA": ["qa ", "quality assurance", "tester", "testing", "sdet", "automation test"],
}

ATS_TAG_RE = re.compile(r"<[^>]+>")
ATS_UA = ("JobRadarBot/1.0 (personal job board; "
          "+https://github.com/santhoshvijayaragavan07-crypto/Job-radar)")
ATS_COLUMNS = ["title", "company", "location", "job_url", "description", "date_posted",
               "site", "job_type", "is_remote", "search_field", "search_location"]


def ats_is_india(text):
    if not text:
        return False
    low = text.lower()
    if re.search(r"\bindia\b", low):
        return True
    return any(k in low for k in ATS_INDIA)


def ats_clean(html, limit=1200):
    if not html:
        return ""
    text = ATS_TAG_RE.sub(" ", str(html))
    text = (text.replace("&amp;", "&").replace("&nbsp;", " ").replace("&quot;", '"')
                .replace("&#39;", "'").replace("&lt;", "<").replace("&gt;", ">"))
    return re.sub(r"\s+", " ", text).strip()[:limit]


def ats_get(url, timeout=25):
    req = urllib.request.Request(url, headers={"User-Agent": ATS_UA, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


def ats_field_for(title, summary):
    hay = (title + " " + summary).lower()
    best, best_hits = "Other", 0
    for field, words in ATS_FIELD_WORDS.items():
        hits = sum(1 for w in words if w in hay)
        if hits > best_hits:
            best, best_hits = field, hits
    return best


def ats_row(title, company, location, url, summary, date_posted, site, job_type=""):
    return {
        "title": title or "", "company": company or "", "location": location or "",
        "job_url": url or "", "description": summary or "", "date_posted": date_posted or "",
        "site": site, "job_type": job_type or "",
        "is_remote": "remote" in (location or "").lower(),
        "search_field": ats_field_for(title or "", summary or ""),
        "search_location": "India",
    }


def ats_greenhouse(token):
    rows = []
    data = ats_get("https://boards-api.greenhouse.io/v1/boards/%s/jobs?content=true" % token)
    for j in data.get("jobs") or []:
        loc = (j.get("location") or {}).get("name") or ""
        if not ats_is_india(loc):
            continue
        rows.append(ats_row(j.get("title"), j.get("company_name") or token.title(), loc,
                            j.get("absolute_url"), ats_clean(j.get("content")),
                            (j.get("updated_at") or "")[:10], "Greenhouse"))
    return rows


def ats_lever(token):
    rows = []
    for j in ats_get("https://api.lever.co/v0/postings/%s?mode=json" % token) or []:
        cats = j.get("categories") or {}
        loc = cats.get("location") or ""
        if not ats_is_india(loc):
            continue
        rows.append(ats_row(j.get("text"), token.title(), loc, j.get("hostedUrl"),
                            ats_clean(j.get("descriptionPlain") or j.get("description")),
                            time.strftime("%Y-%m-%d", time.gmtime((j.get("createdAt") or 0) / 1000)),
                            "Lever", cats.get("commitment") or ""))
    return rows


def ats_ashby(token):
    rows = []
    for j in ats_get("https://api.ashbyhq.com/posting-api/job-board/%s" % token).get("jobs") or []:
        locs = [j.get("location") or ""] + [(s or {}).get("location", "")
                                            for s in (j.get("secondaryLocations") or [])]
        loc = ", ".join(x for x in locs if x)
        if not ats_is_india(loc):
            continue
        rows.append(ats_row(j.get("title"), token.replace("-", " ").title(), loc, j.get("jobUrl"),
                            ats_clean(j.get("descriptionPlain") or j.get("descriptionHtml")),
                            (j.get("publishedAt") or "")[:10], "Ashby",
                            j.get("employmentType") or ""))
    return rows


def ats_smartrecruiters(token):
    rows, offset = [], 0
    while offset < 600:
        data = ats_get("https://api.smartrecruiters.com/v1/companies/%s/postings"
                       "?limit=100&offset=%d" % (token, offset))
        content = data.get("content") or []
        for j in content:
            loc = j.get("location") or {}
            where = " ".join(str(loc.get(k) or "") for k in ("city", "region", "country"))
            if not ats_is_india(where):
                continue
            url = ""
            try:
                detail = ats_get("https://api.smartrecruiters.com/v1/companies/%s/postings/%s"
                                 % (token, j.get("id")))
                url = detail.get("applyUrl") or detail.get("postingUrl") or ""
            except Exception:
                url = ""
            if not url:
                continue
            rows.append(ats_row(j.get("name"), (j.get("company") or {}).get("name") or token,
                                where.strip(" ,"), url, "",
                                (j.get("releasedDate") or "")[:10], "SmartRecruiters",
                                (j.get("typeOfEmployment") or {}).get("label") or ""))
        offset += 100
        if offset >= (data.get("totalFound") or 0) or not content:
            break
    return rows


def ats_workable(term):
    rows = []
    url = ("https://jobs.workable.com/api/v1/jobs?location=India&limit=20&query="
           + urllib.parse.quote(term))
    for j in ats_get(url).get("jobs") or []:
        loc = j.get("location") or {}
        where = ", ".join(x for x in [loc.get("city"), loc.get("subregion"), loc.get("countryName")]
                          if x) or "India"
        rows.append(ats_row(j.get("title"), (j.get("company") or {}).get("title") or "",
                            where + (" (remote)" if j.get("workplace") == "remote" else ""),
                            j.get("url"), ats_clean(j.get("description")),
                            (j.get("created") or "")[:10], "Workable",
                            j.get("employmentType") or ""))
    return rows


def collect_ats():
    """Every India posting we can read straight from a company's own job board."""
    jobs, failures = [], []
    tasks = ([("greenhouse", t) for t in ATS_GREENHOUSE] + [("lever", t) for t in ATS_LEVER]
             + [("ashby", t) for t in ATS_ASHBY]
             + [("smartrecruiters", t) for t in ATS_SMARTRECRUITERS])
    fns = {"greenhouse": ats_greenhouse, "lever": ats_lever,
           "ashby": ats_ashby, "smartrecruiters": ats_smartrecruiters}

    def one(task):
        ats, token = task
        try:
            return fns[ats](token), None
        except Exception as e:
            return [], "%s:%s:%s" % (ats, token, type(e).__name__)

    with ThreadPoolExecutor(max_workers=8) as pool:
        for rows, err in pool.map(one, tasks):
            jobs.extend(rows)
            if err:
                failures.append(err)

    for term in ATS_WORKABLE_TERMS:
        try:
            jobs.extend(ats_workable(term))
        except Exception as e:
            failures.append("workable:%s:%s" % (term, type(e).__name__))
        time.sleep(0.8)

    seen, unique = set(), []
    for j in jobs:
        key = (j["title"].lower().strip(), j["company"].lower().strip())
        if key in seen or not j["job_url"]:
            continue
        seen.add(key)
        unique.append(j)

    print("  company career pages: %d postings from %d companies (%d boards unreachable)"
          % (len(unique), len({j["company"] for j in unique}), len(failures)))
    if not unique:
        return pd.DataFrame(columns=ATS_COLUMNS)
    return pd.DataFrame(unique, columns=ATS_COLUMNS)


def collect():
    frames = []
    for location in LOCATIONS + ["Remote"]:
        for field, terms in FIELD_TERMS.items():
            for term in terms:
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
                            df["search_field"] = field
                            frames.append(df)
                            print(f"  {site} / {term} / {location}: {len(df)} jobs")
                    except Exception as e:
                        # One failing site or search must not stop the whole run
                        print(f"  skipped {site} / {term} / {location}: {type(e).__name__}")
    ats = collect_ats()
    if ats is not None and len(ats):
        frames.append(ats)
    if not frames:
        return pd.DataFrame()
    all_jobs = pd.concat(frames, ignore_index=True)
    # Remove duplicates (same title + company can appear on several sites/searches)
    all_jobs["dedupe_key"] = all_jobs["title"].map(norm) + "|" + all_jobs["company"].map(norm)
    all_jobs = all_jobs.drop_duplicates(subset="dedupe_key")
    return all_jobs


KEEP_EMPTY = {"id", "title", "company", "location", "url", "date_posted", "score",
              "tier", "field", "site", "skills", "snippet", "remote"}


def build_records(df):
    records = []
    for _, row in df.iterrows():
        title = safe_str(row.get("title"))
        if not title:
            continue
        company = safe_str(row.get("company"))
        area = safe_str(row.get("search_location"))
        field = safe_str(row.get("search_field")) or "Other"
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
        snippet = re.sub(r"\s+", " ", summary).strip()[:200]
        jtype = JOB_TYPES.get(safe_str(row.get("job_type")).lower(), "")
        logo = safe_str(row.get("company_logo"))
        if not logo.startswith("http"):
            logo = ""
        rec = {
            "id": hashlib.md5(norm(title + "|" + company).encode()).hexdigest()[:10],
            "title": title,
            "company": company,
            "location": location,
            "area": area,
            "field": field,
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
        }
        # Keep the page light: leave out the optional keys when they are empty.
        records.append({k: v for k, v in rec.items()
                        if v not in ("", None) or k in KEEP_EMPTY})
    records.sort(key=lambda r: (r["score"], r["date_posted"]), reverse=True)
    return records


DASHBOARD_TEMPLATE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<meta name="description" content="Job Radar - entry-level jobs in every field, in Chennai, Bengaluru, Coimbatore and remote India, collected daily and ranked for fresher fit. Built by Santhosh V.">
<meta name="theme-color" content="#0a66c2">
<title>Job Radar - Entry-level jobs in every field, ranked daily</title>
<link rel="icon" href="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 32 32'%3E%3Ccircle cx='16' cy='16' r='14' fill='%230a66c2'/%3E%3Ccircle cx='16' cy='16' r='8' fill='none' stroke='white' stroke-width='2'/%3E%3Ccircle cx='16' cy='16' r='3' fill='white'/%3E%3C/svg%3E">
<style>
  :root { --accent: #0a66c2; --accent-dark: #084d94; --ink: #17202b; --ink-2: #5b6470; --line: #e3e7ec;
          --bg: #f4f6f8; --card: #ffffff; --hot: #c2410c; --hot-bg: #fff3ec; --good-bg: #eef5fd; }
  * { margin: 0; padding: 0; box-sizing: border-box; }
  body { font-family: 'Segoe UI', system-ui, -apple-system, sans-serif; background: var(--bg); color: var(--ink);
         line-height: 1.6; -webkit-font-smoothing: antialiased; -moz-osx-font-smoothing: grayscale; }
  a:focus-visible, button:focus-visible, input:focus-visible, select:focus-visible, textarea:focus-visible, summary:focus-visible {
    outline: 2px solid var(--accent); outline-offset: 2px; border-radius: 6px; }
  ::selection { background: #cfe3fa; }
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
  footer { border-top: 1px solid var(--line); background: #fff; margin-top: 34px; }
  .foot-top { display: flex; align-items: center; gap: 16px; flex-wrap: wrap; padding-bottom: 16px; margin-bottom: 16px; border-bottom: 1px solid var(--line); }
  .foot-brand { display: inline-flex; align-items: center; gap: 8px; font-weight: 800; letter-spacing: -0.2px; color: var(--ink); text-decoration: none; }
  .foot-tag { color: var(--ink-2); font-size: 0.86rem; }
  .foot-links { margin-left: auto; display: flex; gap: 16px; flex-wrap: wrap; }
  .foot-links a { color: var(--ink-2); text-decoration: none; font-size: 0.86rem; font-weight: 600; }
  .foot-links a:hover { color: var(--accent); }
  .foot-in { max-width: 1020px; margin: 0 auto; padding: 22px 18px; color: #8a94a1; font-size: 0.8rem; line-height: 1.6; }
  .empty { text-align: center; color: var(--ink-2); padding: 60px 20px; background: var(--card); border: 1px solid var(--line); border-radius: 14px; }
</style>
<style id="matcher-style">
#matcher{background:var(--card,#fff);border:1px solid var(--line,#e3e7ec);border-radius:14px;padding:22px 24px;margin:26px 0 6px}
#matcher h2{font-size:1.25rem;margin:0 0 6px}
#matcher h2 .mmlab{font-weight:400;font-size:.78rem;color:var(--ink-2,#5b6470);letter-spacing:.04em;margin-left:6px}
#matcher .sub{color:var(--ink-2,#5b6470);font-size:.92rem;max-width:74ch;margin:0 0 16px;line-height:1.55}
#matcher .mmup{display:flex;flex-wrap:wrap;gap:10px 16px;align-items:center;padding:16px;border:1.5px dashed #c8d2dd;border-radius:12px;background:#fbfcfd}
#matcher .mmup.hot{border-color:var(--accent,#0a66c2);background:#eef5fd}
#matcher .mmfile{display:inline-flex;align-items:center;gap:9px;background:var(--accent,#0a66c2);color:#fff;font-weight:600;font-size:.9rem;padding:10px 18px;border-radius:9px;cursor:pointer}
#matcher .mmfile:hover{background:var(--accent-dark,#084d94)}
#matcher .mmfile span{font-weight:400;font-size:.76rem;opacity:.88}
#matcher .mmlvl{display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin:12px 0 2px}
#matcher .mmlvl .mmlvlab{font-size:.83rem;color:var(--ink-2);margin-right:2px}
#matcher .mmlvl .chip{padding:6px 13px;font-size:.79rem}
#matcher #mm-level .chip.active{background:var(--accent,#0a66c2) !important;border-color:var(--accent,#0a66c2) !important;color:#fff !important;font-weight:600}
#matcher input[type=file]{position:absolute;width:1px;height:1px;opacity:0;pointer-events:none}
#matcher .mmfname{margin:0;color:var(--ink-2,#5b6470);font-size:.85rem}
#matcher .mmfname b{color:var(--ink,#17202b)}
#matcher .mmpaste{margin-top:12px}
#matcher .mmlink{background:none;border:0;padding:0;color:var(--accent,#0a66c2);font:inherit;font-size:.88rem;font-weight:600;cursor:pointer;text-decoration:underline}
#matcher textarea{width:100%;min-height:150px;margin-top:10px;padding:12px;border:1px solid var(--line,#e3e7ec);border-radius:10px;font:inherit;font-size:.92rem;resize:vertical;background:#fff;color:inherit}
#matcher .row2{display:flex;gap:10px;flex-wrap:wrap;align-items:center;margin:14px 0 0}
#matcher button{font:inherit;font-size:.9rem;padding:10px 18px;border-radius:9px;border:1px solid var(--line,#e3e7ec);background:#fff;color:inherit;cursor:pointer}
#matcher button.primary{background:var(--accent,#0a66c2);border-color:var(--accent,#0a66c2);color:#fff;font-weight:600}
#matcher button.primary:hover{background:var(--accent-dark,#084d94)}
#matcher button:disabled{opacity:.55;cursor:not-allowed}
#matcher .mmwarn{color:#b23b1d;font-size:.89rem;margin-top:12px;background:#fff3ec;border:1px solid #f6c9b3;border-radius:9px;padding:10px 14px;line-height:1.5}
#matcher .mmout{margin-top:18px;display:none}
#matcher .mmout.on{display:block}
#matcher .mmrow{display:flex;gap:26px;flex-wrap:wrap;margin-bottom:6px}
#matcher .mmstat{min-width:110px}
#matcher .mmstat b{display:block;font-size:1.5rem;line-height:1.1;color:var(--accent,#0a66c2)}
#matcher .mmstat span{font-size:.7rem;letter-spacing:.1em;text-transform:uppercase;color:var(--ink-2,#5b6470)}
#matcher h4{font-size:.72rem;letter-spacing:.1em;text-transform:uppercase;color:var(--ink-2,#5b6470);margin:16px 0 6px}
#matcher .mmskills{font-size:.88rem;line-height:1.9;color:var(--ink,#17202b)}
#matcher .mmskills span{display:inline-block;background:#eef5fd;color:var(--accent-dark,#084d94);font-weight:600;font-size:.76rem;padding:3px 10px;border-radius:999px;margin:0 6px 4px 0}
#matcher .mmskills em{color:var(--ink-2,#5b6470);font-style:normal;line-height:1.6}
#matcher .mmnote{color:var(--ink-2,#5b6470);font-size:.81rem;max-width:80ch;margin-top:18px;line-height:1.6}
.matchbar{display:flex;flex-wrap:wrap;gap:10px 16px;align-items:center;justify-content:space-between;background:var(--hot-bg,#fff3ec);border:1px solid #f6c9b3;border-radius:12px;padding:12px 16px;margin:14px 0 0;font-size:.86rem;color:#8a3413;line-height:1.5}
.matchbar[hidden]{display:none}
.matchbar button{background:#fff;border:1px solid #f0b79b;color:#8a3413;font:inherit;font-size:.84rem;font-weight:600;padding:7px 14px;border-radius:8px;cursor:pointer}
.matchbar button:hover{background:#fff7f2}
.mmatch{text-align:center;margin-top:4px}
.mmatch b{display:block;font-size:1.02rem;line-height:1.1;color:var(--hot,#c2410c)}
.mmatch small{font-size:.55rem;letter-spacing:.08em;text-transform:uppercase;color:#8a94a1;font-weight:700}
.cta-row{display:flex;gap:12px;flex-wrap:wrap;margin-top:24px}
.cta-row .cta{margin-top:0}
.cta.ghost{background:#fff;color:var(--accent);border:1px solid var(--accent)}
  .morewrap { text-align: center; margin: 4px 0 26px; }
  #more { background: var(--card); border: 1px solid var(--line); color: var(--accent); font-weight: 600; font-size: 0.9rem; padding: 11px 22px; border-radius: 10px; cursor: pointer; }
  #more:hover { border-color: var(--accent); }
  .tag.fld { background: var(--good-bg); color: var(--accent-dark); }
  .chip .n { opacity: .6; font-size: .74rem; margin-left: 2px; }
  .feedback { background: var(--card); border: 1px solid var(--line); border-radius: 14px; padding: 22px 24px; margin: 6px 0 26px; }
  .feedback h2 { font-size: 1.15rem; margin-bottom: 6px; }
  .feedback p { color: var(--ink-2); font-size: 0.9rem; line-height: 1.55; }
  .feedback details { margin-top: 14px; }
  .feedback summary { cursor: pointer; display: inline-block; background: var(--accent); color: #fff; font-weight: 600; font-size: 0.9rem; padding: 10px 20px; border-radius: 9px; list-style: none; }
  .feedback summary::-webkit-details-marker { display: none; }
  .feedback summary:hover { background: var(--accent-dark); }
  .feedback .fbbtn { margin: 16px 0 10px; }
  .feedback a.fbgo { display: inline-block; background: var(--accent); color: #fff; font-weight: 600; font-size: 0.9rem; padding: 11px 20px; border-radius: 9px; text-decoration: none; }
  .feedback a.fbgo:hover { background: var(--accent-dark); }
  .fbsmall { font-size: 0.78rem; color: #8a94a1; margin-top: 10px; }
.cta.ghost:hover{background:var(--good-bg);color:var(--accent-dark)}
</style>
<script>
    !function(t,e){var o,n,p,r;e.__SV||(window.posthog && window.posthog.__loaded)||(window.posthog=e,e._i=[],e.init=function(i,s,a){function g(t,e){var o=e.split(".");2==o.length&&(t=t[o[0]],e=o[1]),t[e]=function(){t.push([e].concat(Array.prototype.slice.call(arguments,0)))}}p||((p=t.createElement("script")).type="text/javascript",p.crossOrigin="anonymous",p.async=!0,p.src=s.api_host.replace(".i.posthog.com","-assets.i.posthog.com")+"/static/array.js",p.onerror=function(){p=null},(r=t.getElementsByTagName("script")[0]).parentNode.insertBefore(p,r));var u=e;for(void 0!==a?u=e[a]=[]:a="posthog",u.people=u.people||[],Object.defineProperty(u,"toString",{configurable:!0,enumerable:!0,writable:!0,value:function(t){var e="posthog";return"posthog"!==a&&(e+="."+a),t||(e+=" (stub)"),e}}),Object.defineProperty(u.people,"toString",{configurable:!0,enumerable:!0,writable:!0,value:function(){return u.toString(1)+".people (stub)"}}),o="sd od ld ad dd pd init Jd Qd qd zd Xd Gc Gd tv Dd ov lv av uv hv dv capture cu getExtension Zd zr Wd Vd calculateEventProperties gv mv register register_once register_for_session unregister unregister_for_session Nd bv getFeatureFlag getFeatureFlagPayload getFeatureFlagResult getAllFeatureFlags isFeatureEnabled reloadFeatureFlags updateFlags updateEarlyAccessFeatureEnrollment getEarlyAccessFeatures on onFeatureFlags onSurveysLoaded onSessionId getSurveys getActiveMatchingSurveys onActiveMatchingSurveysChanged renderSurvey displaySurvey cancelPendingSurvey canRenderSurvey canRenderSurveyAsync jd Hd wv identify setPersonProperties unsetPersonProperties group resetGroups setPersonPropertiesForFlags resetPersonPropertiesForFlags setGroupPropertiesForFlags resetGroupPropertiesForFlags reset Sv shutdown setIdentity clearIdentity get_distinct_id getGroups get_session_id get_session_replay_url alias set_config startSessionRecording stopSessionRecording sessionRecordingStarted captureException addExceptionStep captureLog startExceptionAutocapture stopExceptionAutocapture loadToolbar get_property getSessionProperty fv nv createPersonProfile setInternalOrTestUser pv bd md opt_in_capturing opt_out_capturing yd has_opted_in_capturing has_opted_out_capturing get_explicit_consent_status is_capturing clear_opt_in_out_capturing ev debug Jc Ls getPageViewId captureTraceFeedback captureTraceMetric Od".split(" "),n=0;n<o.length;n++)g(u,o[n]);e._i.push([i,s,a])},e.__SV=1)}(document,window.posthog||[]);
    // Privacy: a magic-link callback carries tokens in the fragment, and the page
    // shows the signed-in email. Neither may ever reach analytics.
    var PH_SECRET = /^(access_token|refresh_token|provider_token|token|token_hash|code|otp|type|state|error|error_code|error_description|expires_in|expires_at|sb)$/i;
    function ph_cleanUrl(u) {
      if (!u || typeof u !== "string") return u;
      try {
        var url = new URL(u, location.href);
        url.hash = "";
        var keep = new URLSearchParams();
        url.searchParams.forEach(function (v, k) {
          if (!PH_SECRET.test(k) && !/token|code|otp|auth/i.test(k)) keep.append(k, v);
        });
        var q = keep.toString();
        return url.origin + url.pathname + (q ? "?" + q : "");
      } catch (e) { return String(u).split("#")[0].split("?")[0]; }
    }
    function ph_scrub(obj, depth) {
      if (!obj || typeof obj !== "object" || (depth || 0) > 4) return obj;
      var out = Array.isArray(obj) ? [] : {};
      for (var k in obj) {
        if (!Object.prototype.hasOwnProperty.call(obj, k)) continue;
        var v = obj[k];
        if (typeof v === "string") {
          if (/url|referrer|href|path/i.test(k)) out[k] = ph_cleanUrl(v);
          else out[k] = v.replace(/[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+[.][A-Za-z]{2,}/g, "[email]");
        } else if (v && typeof v === "object") {
          out[k] = ph_scrub(v, (depth || 0) + 1);
        } else {
          out[k] = v;
        }
      }
      return out;
    }
    posthog.init('phc_B4eKbFPDjV4ZvLnGF4GbWgMSN6cX3PoSJRhiHnnyFH4v', {
        api_host: 'https://us.i.posthog.com',
        defaults: '2026-08-30',
        person_profiles: 'identified_only',
        autocapture: true,
        capture_pageview: true,
        capture_pageleave: true,
        disable_session_recording: true,
        mask_all_text: false,
        sanitize_properties: function (props) { return ph_scrub(props, 0); },
        before_send: function (ev) {
          if (!ev) return ev;
          if (ev.properties) {
            ev.properties = ph_scrub(ev.properties, 0);
            if (ev.properties.$current_url) ev.properties.$current_url = ph_cleanUrl(ev.properties.$current_url);
            if (ev.properties.$referrer) ev.properties.$referrer = ph_cleanUrl(ev.properties.$referrer);
          }
          return ev;
        }
    })
</script>
</head>
<body>
<nav aria-label="Main">
  <div class="nav-in">
    <a class="brand" href="#top" aria-label="Job Radar home">
      <svg width="26" height="26" viewBox="0 0 32 32" aria-hidden="true"><circle cx="16" cy="16" r="14" fill="#0a66c2"/><circle cx="16" cy="16" r="8" fill="none" stroke="white" stroke-width="2"/><circle cx="16" cy="16" r="3" fill="white"/></svg>
      Job Radar
    </a>
    <div class="nav-links">
      <a href="#matcher">Match</a><a href="#jobs">Jobs</a><a href="#insights">Insights</a><a href="feedback.html">Feedback</a><a href="#about">About</a>
      <span class="updated-pill">Updated __UPDATED_SHORT__</span>
    </div>
  </div>
</nav>

<header class="hero" id="top">
  <div class="hero-in">
    <span class="eyebrow">Updated daily &middot; LinkedIn, Indeed + company career pages</span>
    <h1>Entry-level jobs in every field, ranked for fresher fit.</h1>
    <p>Job Radar collects the newest fresher openings across software, data, electronics, mechanical, civil, electrical, marketing, business, content, HR and QA, in Chennai, Bengaluru, Coimbatore and remote India, then scores each one so the best matches surface first.</p>
    <div class="hero-stats">
      <div class="hs"><b id="total">0</b><span>open roles</span></div>
      <div class="hs"><b id="hot">0</b><span>hot matches</span></div>
      <div class="hs"><b id="companies">0</b><span>companies hiring</span></div>
    </div>
    <div class="cta-row">
      <a class="cta" href="#matcher">Match my resume</a>
      <a class="cta ghost" href="#jobs">Browse all jobs</a>
    </div>
  </div>
</header>

<div class="wrap" id="matcher-wrap">
  <section id="matcher" aria-label="Match jobs to your resume">
    <h2>Match jobs to your resume <span class="mmlab">Job Matcher v2</span></h2>
    <p class="sub">Upload your resume and Job Radar scores every job below against it, then shows the closest matches first. It runs in your browser with keyword matching and a fixed skill list: no API, no language model, and the file never leaves your device.</p>
    <div class="mmup" id="mm-up">
      <label class="mmfile" for="mm-file">Upload resume <span>PDF or TXT</span></label>
      <input type="file" id="mm-file" accept=".pdf,.txt,.md,.docx,application/pdf,text/plain">
      <p class="mmfname" id="mm-fname">No file chosen yet</p>
    </div>
    <div class="mmlvl" id="mm-level" role="group" aria-label="What kind of role you are looking for">
      <span class="mmlvlab">I'm looking for</span>
      <button type="button" class="chip active" data-g="level" data-f="all">All</button>
      <button type="button" class="chip" data-g="level" data-f="internship">Internship</button>
      <button type="button" class="chip" data-g="level" data-f="fresher">Fresher full-time</button>
      <button type="button" class="chip" data-g="level" data-f="early">1-2 years</button>
    </div>
    <div class="mmpaste">
      <button type="button" class="mmlink" id="mm-toggle" aria-expanded="false" aria-controls="mm-resume">Or paste the resume text</button>
      <textarea id="mm-resume" hidden placeholder="Paste the resume text here"></textarea>
    </div>
    <div class="row2">
      <button class="primary" id="mm-run" type="button">Find matching jobs</button>
      <button id="mm-clear" type="button" hidden>Clear</button>
    </div>
    <div class="mmwarn" id="mm-warn" hidden></div>
    <div class="mmout" id="mm-out">
      <div class="mmrow">
        <div class="mmstat"><b id="mm-nmatch">0</b><span>Jobs matched</span></div>
        <div class="mmstat"><b id="mm-nskills">0</b><span>Skills found</span></div>
        <div class="mmstat"><b id="mm-words">0</b><span>Words read</span></div>
      </div>
      <h4>Skills found on your resume</h4>
      <p class="mmskills" id="mm-skills"></p>
      <h4>Asked for by your top matches, not on your resume</h4>
      <p class="mmskills" id="mm-gaps"></p>
      <p class="mmnote">Matching is keyword and skill overlap against each job's title, skill tags and short description, checked against a fixed list of skills. It is a way to triage the list faster, not a hiring decision, and no accuracy is claimed.</p>
    </div>
  </section>

  <div class="matchbar" id="matchbar" hidden>
    <span id="matchbar-text"></span>
    <button type="button" id="matchbar-off">Show all jobs</button>
  </div>
</div>

<main class="wrap" id="jobs">
  <div class="toolbar" role="search">
    <input id="search" type="search" placeholder="Search title, company or skill..." aria-label="Search jobs">
    <select id="sort" aria-label="Sort jobs">
      <option value="fit">Best fit first</option>
      <option value="new">Newest first</option>
      <option value="company">Company A-Z</option>
    </select>
  </div>
  <div class="chiprows" id="field-chips" role="group" aria-label="Filter by field"></div>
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
  <div class="morewrap"><button type="button" id="more" hidden>Show more jobs</button></div>
  <section class="feedback" id="feedback" aria-label="Feedback">
    <h2>Tell me what to fix</h2>
    <p>Five short questions on its own page: how useful the list is, whether you found anything worth applying to, and the one thing you would change. About a minute, no account, no email address.</p>
    <p class="fbbtn"><a class="fbgo" href="feedback.html">Open the feedback page &rarr;</a></p>
    <p class="fbsmall">Your answers go straight to Santhosh and nowhere else.</p>
  </section>


  <section class="insights" id="insights" aria-label="Insights">
    <h2>Insights</h2>
    <div class="insight-grid">
      <div class="panel"><h4>Jobs by area</h4><div id="chart"></div></div>
      <div class="panel"><h4>Top companies hiring</h4><div id="topco"></div></div>
    </div>
  </section>

  <section class="about" id="about" aria-label="About">
    <h2>About Job Radar</h2>
    <p>Job Radar is a personal job tracker built and maintained by Santhosh V, a final-year B.E. ECE student. Every morning at 6 AM IST, a GitHub Actions workflow collects the latest postings from LinkedIn, Indeed and companies' own career pages for eleven fields, from electronics to marketing, and rebuilds this page. Nothing here is paid for: free sources, free hosting, and no accounts.</p>
    <p>Scores run from 0 to 99 and are about being fresher-friendly, not about any one field: Hot (80+) means the title or description reads like an entry-level role with recognisable skills; Good (49-79) is worth a look; Maybe covers everything else. Which field suits you is decided by your resume, through the matcher above, not by the score.</p>
    <p>Found a bug, or a field that is missing? <a href="feedback.html">Use the feedback page</a>.</p>
  </section>
</main>

<footer>
  <div class="foot-in">
    <div class="foot-top">
      <a class="foot-brand" href="#top">
        <svg viewBox="0 0 32 32" aria-hidden="true" width="20" height="20"><circle cx="16" cy="16" r="14" fill="#0a66c2"/><circle cx="16" cy="16" r="8" fill="none" stroke="#fff" stroke-width="2"/><circle cx="16" cy="16" r="3" fill="#fff"/></svg>
        <span>Job Radar</span>
      </a>
      <span class="foot-tag">Entry-level jobs in every field, collected daily and ranked for fresher fit.</span>
      <nav class="foot-links" aria-label="Footer">
        <a href="#matcher">Match</a><a href="#jobs">Jobs</a><a href="#insights">Insights</a><a href="feedback.html">Feedback</a><a href="#about">About</a>
      </nav>
    </div>
    Sources: LinkedIn, Indeed, and the public job boards of Greenhouse, Lever, Ashby, SmartRecruiters and Workable that companies publish for their own careers pages. All job listings belong to their original posters - verify the role, salary and company on the source site before applying. Salary and job type are shown only when the listing itself provides them.<br>
    Last refreshed __UPDATED__. Built with Python, JobSpy, pandas and GitHub Actions.<br>
    Anonymous usage analytics with PostHog: page views, clicks, referrer, device type and approximate city. No names or contact details, and a resume you upload is read in your browser and never sent anywhere.
  </div>
</footer>

<script>
const JOBS = __JOBS_JSON__;
const state = { fit: "all", area: "all", date: "any", sort: "fit", q: "", field: "all", level: "all" };
const PAGE = 40;
let shown = PAGE;
const MATCH_MIN = 40;
const match = { on: false, scores: {} };
// Saves made while signed out live in this browser-wide list. Saves made while
// signed in belong to that account alone and never touch this key.
const saved = new Set(JSON.parse(localStorage.getItem("jr-saved") || "[]"));
let accountMode = false;
let accountMine = {};
function isSaved(id){ return accountMode ? !!accountMine[id] : saved.has(id); }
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
  if (accountMode) return;   // signed in: the account client owns the write
  if (saved.has(id)) { saved.delete(id); btn.classList.remove("saved"); btn.textContent = "♡"; btn.setAttribute("aria-label", "Save job"); }
  else { saved.add(id); btn.classList.add("saved"); btn.textContent = "♥"; btn.setAttribute("aria-label", "Unsave job"); }
  localStorage.setItem("jr-saved", JSON.stringify([...saved]));
  if (state.fit === "saved") render();
}
// Which kind of role a posting is, read off its own title, type and snippet.
// The resume decides what suits you; this only lets you say what you are after.
const LVL_LABEL = { all: "any level", internship: "internships",
                    fresher: "fresher full-time roles", early: "roles asking 1-2 years" };
function levelOf(j){
  const title = ((j.title || "") + " " + (j.type || "")).toLowerCase();
  const hay = (title + " " + (j.snippet || "")).toLowerCase();
  if (/(^|\\W)(intern|interns|internship|internships)(\\W|$)/.test(title)) return "internship";
  if (/(^|\\W)(0-1|0 - 1|fresher|freshers)(\\W|$)/.test(hay)) return "fresher";
  if (/(^|\\W)(1-2|1\\+|2\\+|1 - 2|1 to 2|2 years|1 year|engineer i|sde ?1)(\\W|$)/.test(hay)) return "early";
  if (/(^|\\W)(graduate|graduates|entry level|entry-level|campus|trainee|apprentice|junior|associate)(\\W|$)/.test(hay)) return "fresher";
  return "";
}
function filtered(){
  let list = JOBS.filter(j => {
    if (match.on && (match.scores[j.id] || 0) < MATCH_MIN) return false;
    if (state.fit === "saved" && !isSaved(j.id)) return false;
    if (["hot", "good"].includes(state.fit) && j.tier !== state.fit) return false;
    if (state.area !== "all" && j.area !== state.area) return false;
    if (state.field !== "all" && (j.field || "Other") !== state.field) return false;
    if (state.level !== "all" && levelOf(j) !== state.level) return false;
    if (state.date !== "any" && daysAgo(j.date_posted) > parseInt(state.date)) return false;
    if (state.q && !(j.title + " " + j.company + " " + j.skills.join(" ")).toLowerCase().includes(state.q)) return false;
    return true;
  });
  if (state.sort === "match" && match.on) list.sort((a, b) => (match.scores[b.id] || 0) - (match.scores[a.id] || 0));
  else if (state.sort === "new") list.sort((a, b) => daysAgo(a.date_posted) - daysAgo(b.date_posted));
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
        (j.skills.length || j.field ? '<div class="tags">' + (j.field ? '<span class="tag fld">' + esc(j.field) + "</span>" : "") + j.skills.map(s => '<span class="tag">' + esc(s) + "</span>").join("") + '</div>' : "") +
        (j.snippet ? '<p class="snippet" id="snip-' + j.id + '">' + esc(j.snippet) + '…</p>' : "") +
        '<div class="job-actions">' +
          '<a class="apply" href="' + esc(j.url) + '" target="_blank" rel="noopener">Apply</a>' +
          '<button class="save' + (isSaved(j.id) ? " saved" : "") + '" data-id="' + j.id + '" aria-label="' + (isSaved(j.id) ? "Unsave job" : "Save job") + '">' + (isSaved(j.id) ? "♥" : "♡") + "</button>" +
          (j.snippet ? '<button class="more-btn" data-id="' + j.id + '">Details</button>' : "") +
        "</div>" +
      "</div>" +
      '<div class="job-side">' + ring(j.score, j.tier) +
        (match.on ? '<div class="mmatch"><b>' + (match.scores[j.id] || 0) + '%</b><small>match</small></div>' : "") +
      "</div>" +
    "</div></article>";
}
function render(){
  const listEl = el("list");
  if (JOBS.length === 0) {
    el("count").textContent = "";
    listEl.innerHTML = '<div class="empty"><b>No fresh jobs today.</b><br>New postings land every morning - check back after 6 AM IST.</div>';
    el("more").hidden = true;
    return;
  }
  const list = filtered();
  const page = list.slice(0, shown);
  const lvl = state.level !== "all" ? LVL_LABEL[state.level] : "";
  const few = lvl && list.length > 0 && list.length <= 10
    ? " - only " + list.length + " fit " + lvl + " today" : "";
  if (match.on) {
    el("count").textContent = "Showing " + page.length + " of " + list.length + " jobs that match your resume, out of " + JOBS.length + " scored" + (lvl ? " · " + lvl : "") + few;
    el("matchbar").hidden = false;
    el("matchbar-text").textContent = "Sorted by how well each job matches your resume. Jobs under " + MATCH_MIN + "% are hidden.";
  } else {
    el("count").textContent = "Showing " + page.length + " of " + list.length + " jobs" + (lvl ? " · " + lvl : "") + few;
    el("matchbar").hidden = true;
  }
  listEl.innerHTML = page.length ? page.map(card).join("")
    : (lvl ? '<div class="empty"><b>Nothing in ' + esc(lvl) + ' today.</b><br>Switch back to All to see the other ' + JOBS.length + ' jobs.</div>'
           : '<div class="empty">No jobs match these filters. Try widening them.</div>');
  const more = el("more");
  if (more) {
    const left = list.length - page.length;
    more.hidden = left <= 0;
    more.textContent = "Show " + Math.min(PAGE, left) + " more jobs";
  }
}
(function buildFieldChips(){
  const counts = {};
  JOBS.forEach(j => { const f = j.field || "Other"; counts[f] = (counts[f] || 0) + 1; });
  const fields = Object.keys(counts).sort((a, b) => counts[b] - counts[a]);
  const box = el("field-chips");
  if (fields.length < 2) { box.style.display = "none"; return; }
  box.innerHTML = '<button class="chip active" data-g="field" data-f="all">All fields</button>' +
    fields.map(f => '<button class="chip" data-g="field" data-f="' + esc(f) + '">' + esc(f) +
      ' <span class="n">' + counts[f] + '</span></button>').join("");
})();
document.querySelectorAll(".chip").forEach(c => c.onclick = () => {
  document.querySelectorAll('.chip[data-g="' + c.dataset.g + '"]').forEach(x => x.classList.remove("active"));
  c.classList.add("active");
  state[c.dataset.g] = c.dataset.f;
  shown = PAGE;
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
el("search").oninput = e => { state.q = e.target.value.toLowerCase(); shown = PAGE; render(); };
el("sort").onchange = e => { state.sort = e.target.value; shown = PAGE; render(); };
el("more").onclick = () => { shown += PAGE; render(); };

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

function setMatchSort(on){
  const sel = el("sort");
  let o = sel.querySelector('option[value="match"]');
  if (on && !o) { o = document.createElement("option"); o.value = "match"; o.textContent = "Best match to my resume"; sel.insertBefore(o, sel.firstChild); }
  if (!on && o) o.remove();
  sel.value = on ? "match" : "fit";
  state.sort = sel.value;
}
window.JR_MATCH = {
  set(scores){ match.on = true; match.scores = scores || {}; shown = PAGE; setMatchSort(true); render(); },
  clear(){ match.on = false; match.scores = {}; shown = PAGE; setMatchSort(false); render(); }
};
el("matchbar-off").onclick = () => el("mm-clear").click();

render();
</script>
<script id="matcher-script">
(function(){
  var SKILLS = ["python","java","javascript","typescript","c","c++","c#","sql","html","css","react","node","django","flask","fastapi","streamlit","pandas","numpy","matplotlib","scikit-learn","sklearn","tensorflow","keras","pytorch","opencv","mediapipe","nlp","computer vision","deep learning","machine learning","data analysis","statistics","excel","power bi","tableau","git","github","docker","kubernetes","linux","aws","azure","gcp","mongodb","postgresql","mysql","sqlite","rest api","json","verilog","vhdl","fpga","arduino","esp8266","esp32","raspberry pi","pcb design","pcb","kicad","embedded systems","embedded c","microcontroller","microcontrollers","iot","matlab","simulink","autocad","ltspice","multisim","asic","rf","soldering","communication","teamwork","problem solving","leadership","presentation","documentation","testing","debugging","agile","scrum","research","uart","spi","i2c","rtl","cmos","systemverilog","uvm","sta","dft","arm","stm32","altium","cadence","virtuoso","tcl","perl","bash","dsp","signal processing","digital design","analog","firmware","rtos","freertos","mqtt","modbus","instrumentation","plc","scada","power electronics","vlsi","soc","semiconductor","solidworks","ansys","catia","creo","manufacturing","quality control","calibration","labview","smt","inspection","troubleshooting","schematics","circuit design","sensors","robotics","embedded","hardware",
"seo","google analytics","google ads","social media","social media marketing","content writing","copywriting","blogging","wordpress","canva","photoshop","illustrator","premiere pro","after effects","figma","adobe","email marketing","crm","salesforce","hubspot","zoho","market research","branding","campaigns","digital marketing","marketing","sales","lead generation","customer service","customer support","zendesk","cold calling","negotiation","community management","public relations","event management","video editing","graphic design","design thinking",
"recruitment","talent acquisition","sourcing","screening","onboarding","payroll","hrms","human resources","interviewing","employee engagement","performance management",
"accounting","tally","gst","taxation","bookkeeping","financial analysis","financial modelling","sap","audit","invoicing","quickbooks","erp",
"revit","staad pro","etabs","quantity surveying","construction management","surveying","site supervision","estimation","project management","primavera","ms project",
"power systems","switchgear","substation","etap","electrical design","transformer","wiring","energy management",
"fusion 360","nx","mastercam","cnc","gdt","lean","six sigma","thermodynamics","hvac","maintenance","production planning","inventory","supply chain","procurement","logistics","warehouse",
"manual testing","selenium","test cases","api testing","postman","automation testing","regression testing","qa","jira","confluence","bug reporting",
"business analysis","requirement gathering","stakeholder management","wireframing","ux","ui design","product management","forecasting","reporting","ms office","powerpoint","google sheets","vlookup","pivot tables","data visualization","data entry","copy editing","proofreading",
"kotlin","swift","flutter","react native","spring boot","laravel","php","ruby","rust","scala","vba","power query","etl","airflow","spark","hadoop","big data","looker","qlik","cloud","devops","jenkins","terraform","ansible","ci/cd","microservices","graphql","redis","kafka","oop","data structures","algorithms","operating systems","computer networks","dbms","cyber security","penetration testing","networking","ccna","firewall"];
  var STOP = {};
  ("a an the and or of to in for with on at by from as is are was were be been being this that these those it its we you your our their his her they he she i my me our us not no if then than so such can will would should could may might must have has had do does did about into over under between within without across per via using use used more most less least other others same also very just only any all each both few many much some own role job work working experience skills skill year years month months team teams company candidate candidates please apply application position positions looking required require requirements responsibilities responsibility including include includes etc").split(" ");
  for (var i=0;i<STOP.length;i++) STOP[STOP[i]]=1;
  var BOIL="reports report reporting senior junior guidance support team member members including includes strong good excellent ability able knowledge understanding plus preferred must nice join looking candidate applicants".split(" ");
  for (var b2i=0;b2i<BOIL.length;b2i++) STOP[BOIL[b2i]]=1;
  // filler words in a job title; they say nothing about fit
  var GEN = {};
  ("engineer engineering senior junior fresher trainee intern internship lead sr jr experienced immediate urgent hiring opening position role job amp the and for of in at a an").split(" ").forEach(function(w){ GEN[w]=1; });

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
    for (var i=0;i<w.length;i++){ var x=w[i].replace(/\\.+$/,""); if(x.length>0) m[stem(x)]=x; }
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
  // how much of the job title the resume already speaks to, ignoring filler words
  function titleCoverage(title, rset, rlow){
    var w = (title||"").toLowerCase().match(/[a-z0-9+#.]+/g) || [], uniq=[], seen={};
    for (var i=0;i<w.length;i++){
      var x=w[i];
      if (x.length>1 && !GEN[x] && !seen[x]) { seen[x]=1; uniq.push(x); }
    }
    if (!uniq.length) return 0;
    var hit=0;
    for (var j=0;j<uniq.length;j++){
      if (rset[stem(uniq[j])] || rlow.indexOf(" "+uniq[j])>=0) hit++;
    }
    return hit/uniq.length;
  }
  function jobText(j){
    return [j.title, j.company, j.industry, (j.skills||[]).join(" "), j.snippet||""]
      .filter(Boolean).join(". ").replace(/\\*\\*/g,"");
  }
  // score every job: 45% skill overlap, 30% job-title overlap, 25% wording overlap
  function scoreJobs(resume){
    var rset = stemSet(resume), rs = skillsIn(resume),
        rlow = " " + resume.toLowerCase().replace(/\\s+/g," ") + " ";
    var scores = {}, rows = [], gaps = {};
    for (var i=0;i<JOBS.length;i++){
      var j = JOBS[i], txt = jobText(j);
      var word = cosine(resume, txt);
      var askedMap = skillsIn(txt), asked = [], hit = [], missing = [];
      for (var s in askedMap){ asked.push(s); if (rs[s]) hit.push(s); else missing.push(s); }
      var scov = asked.length ? hit.length / Math.max(asked.length, 3) : 0;
      var tcov = titleCoverage(j.title, rset, rlow);
      var score = Math.round(100 * (0.45*scov + 0.30*tcov + 0.25*Math.min(1, word/0.35)));
      scores[j.id] = score;
      rows.push({ id: j.id, score: score, missing: missing });
    }
    rows.sort(function(a,b){ return b.score - a.score; });
    // skills the strongest matches ask for that the resume does not show
    for (var r=0; r<rows.length && r<8; r++){
      for (var m=0; m<rows[r].missing.length; m++){
        gaps[rows[r].missing[m]] = (gaps[rows[r].missing[m]] || 0) + 1;
      }
    }
    var gapList = Object.keys(gaps).sort(function(a,b){ return gaps[b]-gaps[a]; }).slice(0,10);
    return { scores: scores, rows: rows, resumeSkills: Object.keys(rs).sort(), gaps: gapList };
  }

  var PDF_LIB = "https://cdnjs.cloudflare.com/ajax/libs/pdf.js/3.11.174/pdf.min.js";
  var PDF_WORKER = "https://cdnjs.cloudflare.com/ajax/libs/pdf.js/3.11.174/pdf.worker.min.js";
  function loadScript(src){
    return new Promise(function(res, rej){
      var s = document.createElement("script");
      s.src = src; s.async = true;
      s.onload = function(){ res(); };
      s.onerror = function(){ rej(new Error("script " + src)); };
      document.head.appendChild(s);
    });
  }
  function readPdf(file){
    var ready = window.pdfjsLib ? Promise.resolve() : loadScript(PDF_LIB);
    return ready.then(function(){
      if (!window.pdfjsLib) throw new Error("no pdf reader");
      window.pdfjsLib.GlobalWorkerOptions.workerSrc = PDF_WORKER;
      return new Promise(function(res, rej){
        var fr = new FileReader();
        fr.onload = function(){ res(new Uint8Array(fr.result)); };
        fr.onerror = function(){ rej(new Error("read")); };
        fr.readAsArrayBuffer(file);
      });
    }).then(function(bytes){
      return window.pdfjsLib.getDocument({ data: bytes }).promise;
    }).then(function(doc){
      var pages = [];
      function step(n){
        if (n > doc.numPages) return Promise.resolve(pages);
        return doc.getPage(n).then(function(pg){ return pg.getTextContent(); }).then(function(tc){
          var line = [];
          for (var i=0;i<tc.items.length;i++) line.push(tc.items[i].str);
          pages.push(line.join(" "));
          return step(n+1);
        });
      }
      return step(1);
    }).then(function(pages){ return pages.join("\\n"); });
  }
  function readTextFile(file){
    return new Promise(function(res, rej){
      var fr = new FileReader();
      fr.onload = function(){ res(String(fr.result || "")); };
      fr.onerror = function(){ rej(new Error("read")); };
      fr.readAsText(file);
    });
  }
  function escText(s){ var d = document.createElement("div"); d.textContent = s || ""; return d.innerHTML; }

  var fileEl = document.getElementById("mm-file"),
      nameEl = document.getElementById("mm-fname"),
      upEl   = document.getElementById("mm-up"),
      R      = document.getElementById("mm-resume"),
      tog    = document.getElementById("mm-toggle"),
      runBtn = document.getElementById("mm-run"),
      clearBtn = document.getElementById("mm-clear"),
      warn   = document.getElementById("mm-warn"),
      out    = document.getElementById("mm-out");

  var resumeText = "";

  function showWarn(msg){ warn.textContent = msg; warn.hidden = false; }
  function hideWarn(){ warn.hidden = true; }

  tog.addEventListener("click", function(){
    var open = R.hidden;
    R.hidden = !open;
    tog.setAttribute("aria-expanded", open ? "true" : "false");
    tog.textContent = open ? "Hide the paste box" : "Or paste the resume text";
    if (open) R.focus();
  });

  function runMatch(){
    var text = (resumeText || R.value || "").trim();
    hideWarn();
    if (!text){
      showWarn("Upload a resume file, or paste the resume text, then press Find matching jobs.");
      return;
    }
    var words = toks(text).length;
    if (words < 40){
      showWarn("That resume text is only " + words + " readable words. Upload the full PDF or paste the whole resume.");
      return;
    }
    if (typeof JOBS === "undefined" || !JOBS || !JOBS.length){
      showWarn("There are no jobs loaded to match against right now. Try again after the next morning refresh.");
      return;
    }
    var res = scoreJobs(text), matched = 0;
    for (var k in res.scores) if (res.scores[k] >= MATCH_MIN) matched++;
    document.getElementById("mm-nmatch").textContent = matched;
    document.getElementById("mm-nskills").textContent = res.resumeSkills.length;
    document.getElementById("mm-words").textContent = words;
    document.getElementById("mm-skills").innerHTML = res.resumeSkills.length
      ? res.resumeSkills.map(function(s){ return "<span>" + escText(s) + "</span>"; }).join("")
      : "<em>No tracked skills found. Add a skills section listing the tools and languages you actually use.</em>";
    document.getElementById("mm-gaps").innerHTML = res.gaps.length
      ? res.gaps.map(function(s){ return "<span>" + escText(s) + "</span>"; }).join("")
      : "<em>Nothing obvious: the top matches ask for skills your resume already shows.</em>";
    out.className = "mmout on";
    clearBtn.hidden = false;
    if (!matched){
      showWarn("No job today reached " + MATCH_MIN + "% against this resume, so the full list below is unfiltered. Try a fuller version of the resume, or paste the text.");
      if (window.JR_MATCH) window.JR_MATCH.clear();
      return;
    }
    if (window.JR_MATCH) window.JR_MATCH.set(res.scores);
    if (window.posthog && window.posthog.capture) {
      window.posthog.capture("resume_matched", { jobs_matched: matched, skills_found: res.resumeSkills.length, words_read: words });
    }
    var bar = document.getElementById("matchbar");
    if (bar && bar.scrollIntoView) bar.scrollIntoView({ behavior: "smooth", block: "start" });
  }

  fileEl.addEventListener("change", function(){
    var f = fileEl.files && fileEl.files[0];
    resumeText = "";
    hideWarn();
    if (!f){ nameEl.textContent = "No file chosen yet"; return; }
    var name = f.name || "resume";
    var ext = (name.split(".").pop() || "").toLowerCase();
    if (f.size > 5 * 1024 * 1024){
      fileEl.value = ""; nameEl.textContent = "No file chosen yet";
      showWarn("That file is over 5 MB. Upload the PDF or TXT version of the resume.");
      return;
    }
    nameEl.innerHTML = "Chosen: <b>" + escText(name) + "</b>";
    if (ext === "docx" || ext === "doc"){
      showWarn("Word files cannot be read in the browser. Open the file, save it as PDF (or paste the text below), then upload that.");
      return;
    }
    if (ext === "pdf"){
      runBtn.disabled = true;
      nameEl.innerHTML = "Reading " + escText(name) + "...";
      readPdf(f).then(function(t){
        resumeText = t;
        runBtn.disabled = false;
        nameEl.innerHTML = "Chosen: <b>" + escText(name) + "</b>";
        if (toks(t).length < 40){
          showWarn("That PDF gave us almost no text (" + toks(t).length + " words). It is probably a scan of the page, so paste the resume text below instead.");
          return;
        }
        runMatch();
      }).catch(function(){
        resumeText = ""; runBtn.disabled = false;
        nameEl.textContent = "No file chosen yet";
        showWarn("This browser could not read that PDF (the PDF reader did not load). Paste the resume text below instead.");
      });
      return;
    }
    readTextFile(f).then(function(t){
      resumeText = t;
      if (toks(t).length < 40){
        showWarn("That file gave us almost no text. Paste the resume text below instead.");
        return;
      }
      runMatch();
    }).catch(function(){
      resumeText = "";
      showWarn("Could not read that file. Paste the resume text below instead.");
    });
  });

  runBtn.addEventListener("click", runMatch);

  clearBtn.addEventListener("click", function(){
    fileEl.value = ""; R.value = ""; R.hidden = true;
    tog.setAttribute("aria-expanded","false");
    tog.textContent = "Or paste the resume text";
    resumeText = ""; nameEl.textContent = "No file chosen yet";
    hideWarn(); out.className = "mmout"; clearBtn.hidden = true;
    if (window.JR_MATCH) window.JR_MATCH.clear();
  });

  ["dragenter","dragover"].forEach(function(ev){
    upEl.addEventListener(ev, function(e){ e.preventDefault(); upEl.classList.add("hot"); });
  });
  ["dragleave","drop"].forEach(function(ev){
    upEl.addEventListener(ev, function(e){ e.preventDefault(); upEl.classList.remove("hot"); });
  });
  upEl.addEventListener("drop", function(e){
    var f = e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files[0];
    if (!f) return;
    try {
      var dt = new DataTransfer();
      dt.items.add(f);
      fileEl.files = dt.files;
    } catch(err){}
    var evt;
    try { evt = new Event("change"); } catch(err){ evt = document.createEvent("Event"); evt.initEvent("change", true, true); }
    fileEl.dispatchEvent(evt);
  });
})();
</script>

<script id="jr-auth">/* Job Radar accounts: email one-time-code sign-in, saved and applied jobs.
   Self-contained: builds its own UI, so the page markup stays untouched.
   Nothing is stored unless someone signs in. */
(function () {
  var SB_URL = "https://fslwfvmlvvobewqpnodt.supabase.co";
  var SB_KEY = "sb_publishable_zh_hngKiyoTBg-edwGaPTw_PGTW4Smy";
  var SDK = "https://cdn.jsdelivr.net/npm/@supabase/supabase-js@2/dist/umd/supabase.js";
  var configured = SB_URL.indexOf("PLACEHOLDER") < 0 && SB_KEY.indexOf("PLACEHOLDER") < 0;

  var sb = null, user = null, mine = {};   // job_id -> {state, applied_at}
  var byId = function (id) { return document.getElementById(id); };

  var CSS = ""
    + "#jr-auth-wrap{display:flex;gap:10px;align-items:center}"
    + "#jr-auth-wrap button{background:none;border:1px solid var(--line,#e3e7ec);color:var(--ink-2,#5b6470);"
    + "border-radius:9px;padding:7px 13px;font-size:.85rem;font-weight:600;cursor:pointer}"
    + "#jr-auth-wrap button:hover{border-color:var(--accent,#0a66c2);color:var(--accent,#0a66c2)}"
    + "#jr-auth-wrap .who{font-size:.8rem;color:var(--ink-2,#5b6470);max-width:170px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}"
    + "#jr-auth-panel{position:fixed;inset:0;background:#17202b66;display:none;align-items:center;justify-content:center;z-index:200;padding:18px}"
    + "#jr-auth-panel.on{display:flex}"
    + "#jr-auth-card{background:#fff;border-radius:14px;max-width:400px;width:100%;padding:24px;box-shadow:0 18px 50px #17202b33}"
    + "#jr-auth-card h3{font-size:1.1rem;margin-bottom:8px}"
    + "#jr-auth-card p{font-size:.86rem;color:#5b6470;line-height:1.5;margin-bottom:12px}"
    + "#jr-auth-card input{width:100%;border:1px solid #e3e7ec;border-radius:9px;padding:11px 13px;font-size:.92rem;margin-bottom:10px}"
    + "#jr-auth-card .go{width:100%;background:#0a66c2;color:#fff;border:0;border-radius:9px;padding:11px;font-weight:600;font-size:.92rem;cursor:pointer}"
    + "#jr-auth-card .go[disabled]{opacity:.6;cursor:default}"
    + "#jr-auth-card .close{background:none;border:0;color:#8a94a1;font-size:.82rem;cursor:pointer;margin-top:10px;padding:0}"
    + "#jr-auth-msg{font-size:.82rem;color:#b42318;min-height:1em;margin-bottom:8px}"
    + ".jr-state{display:inline-block;font-size:.7rem;font-weight:700;letter-spacing:.4px;text-transform:uppercase;"
    + "padding:3px 9px;border-radius:999px;margin-left:8px}"
    + ".jr-state.saved{background:#eef5fd;color:#084d94}.jr-state.applied{background:#ecfdf3;color:#15803d}"
    + ".jr-apply-btn{background:none;border:0;color:#0a66c2;font-size:.83rem;font-weight:600;cursor:pointer;padding:6px 0 0}"
    + "#jr-my{display:none;margin:26px 0 6px;background:#fff;border:1px solid #e3e7ec;border-radius:14px;padding:20px 22px}"
    + "#jr-my.on{display:block}"
    + "#jr-my h2{font-size:1.1rem;margin-bottom:4px}"
    + "#jr-my p.sub{font-size:.86rem;color:#5b6470;margin-bottom:12px}"
    + ".jr-row{display:flex;gap:10px;align-items:baseline;justify-content:space-between;border-top:1px solid #eef1f4;padding:10px 0}"
    + ".jr-row:first-of-type{border-top:0}"
    + ".jr-row a{color:#17202b;font-weight:600;font-size:.92rem;text-decoration:none}"
    + ".jr-row a:hover{color:#0a66c2;text-decoration:underline}"
    + ".jr-row .co{color:#5b6470;font-size:.82rem}"
    + ".jr-row button{background:none;border:0;color:#8a94a1;font-size:.78rem;cursor:pointer}"
    + ".jr-row button:hover{color:#b42318}";

  function style() {
    var s = document.createElement("style");
    s.textContent = CSS;
    document.head.appendChild(s);
  }

  function nav() {
    var links = document.querySelector(".nav-links");
    if (!links || byId("jr-auth-wrap")) return;
    var wrap = document.createElement("span");
    wrap.id = "jr-auth-wrap";
    wrap.className = "ph-no-capture";   // holds the signed-in email: never autocapture it
    wrap.innerHTML = '<button type="button" id="jr-signin">Sign in</button>';
    links.appendChild(wrap);
    var my = document.createElement("a");
    my.href = "#my-jobs"; my.id = "jr-my-link"; my.textContent = "My Jobs"; my.style.display = "none";
    links.insertBefore(my, links.querySelector(".updated-pill") || null);
    byId("jr-signin").onclick = function () { openPanel(); };
  }

  function panel() {
    if (byId("jr-auth-panel")) return;
    var p = document.createElement("div");
    p.id = "jr-auth-panel";
    p.className = "ph-no-capture";      // the sign-in widget is never autocaptured
    p.innerHTML = ''
      + '<div id="jr-auth-card" role="dialog" aria-modal="true" aria-label="Sign in to Job Radar">'
      + '<h3>Sign in to Job Radar</h3>'
      + '<p>We email you a sign-in link. No password, no Google account.</p>'
      + '<p>What we store: your email address, and which jobs you save or mark as applied. '
      + 'Your resume is still read in your browser and never uploaded or stored.</p>'
      + '<div id="jr-auth-msg"></div>'
      + '<input id="jr-email" type="email" inputmode="email" autocomplete="email" placeholder="you@example.com" aria-label="Your email address">'
      + '<button type="button" class="go" id="jr-send">Email me a sign-in link</button>'
      + '<button type="button" class="close" id="jr-close">Close</button>'
      + '</div>';
    document.body.appendChild(p);
    byId("jr-close").onclick = function () { p.classList.remove("on"); };
    p.onclick = function (e) { if (e.target === p) p.classList.remove("on"); };
    byId("jr-send").onclick = sendCode;
  }

  function msg(t) { var m = byId("jr-auth-msg"); if (m) m.textContent = t || ""; }

  function openPanel() {
    if (!configured) { alert("Sign-in is not switched on yet."); return; }
    panel();
    byId("jr-auth-panel").classList.add("on");
    byId("jr-email").focus();
  }

  function loadSdk(cb) {
    if (window.supabase && window.supabase.createClient) return cb(null);
    var s = document.createElement("script");
    s.src = SDK;
    s.onload = function () { cb(null); };
    s.onerror = function () { cb(new Error("load")); };
    document.head.appendChild(s);
  }

  function client(cb) {
    if (sb) return cb(null, sb);
    loadSdk(function (err) {
      if (err) { msg("Could not load the sign-in library. Check your connection."); return cb(err); }
      sb = window.supabase.createClient(SB_URL, SB_KEY);
      cb(null, sb);
    });
  }

  function sendCode() {
    var email = (byId("jr-email").value || "").trim();
    if (!/^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(email)) { msg("That does not look like an email address."); return; }
    msg("");
    byId("jr-send").disabled = true;
    client(function (err, c) {
      if (err) { byId("jr-send").disabled = false; return; }
      c.auth.signInWithOtp({
        email: email,
        options: { shouldCreateUser: true, emailRedirectTo: location.origin + location.pathname }
      }).then(function (r) {
        byId("jr-send").disabled = false;
        if (r.error) { msg(r.error.message); return; }
        byId("jr-email").value = "";
        byId("jr-auth-msg").style.color = "#15803d";
        byId("jr-auth-msg").textContent = "Link sent to " + email
          + ". Open it in this browser and you are signed in. It can take a minute, and check spam the first time.";
      });
    });
  }

  function fail(t) {
    var m = byId("jr-my-msg");
    if (m) { m.style.color = "#b91c1c"; m.textContent = t || ""; }
    var a = byId("jr-auth-msg");
    if (a) { a.style.color = "#b91c1c"; a.textContent = t || ""; }
  }
  function clearMsg() {
    var m = byId("jr-my-msg");
    if (m) m.textContent = "";
    var a = byId("jr-auth-msg");
    if (a) { a.style.color = "#15803d"; a.textContent = ""; }
  }

  function guestList() {
    try { var a = JSON.parse(localStorage.getItem("jr-saved") || "[]"); return Array.isArray(a) ? a : []; }
    catch (e) { return []; }
  }
  function pendingGuest() {
    return guestList().filter(function (id) { return !mine[id]; });
  }

  function paintHeart(id, on) {
    document.querySelectorAll('.save[data-id="' + id + '"]').forEach(function (b) {
      b.classList.toggle("saved", on);
      b.textContent = on ? "\u2665" : "\u2661";
      b.setAttribute("aria-label", on ? "Unsave job" : "Save job");
    });
  }

  function signedIn(u) {
    user = u;
    accountMode = !!u;
    importDismissed = false;
    var wrap = byId("jr-auth-wrap");
    var link = byId("jr-my-link");
    if (!u) {
      // sign-out: drop every trace of that account from the page, then fall back
      // to whatever this browser had saved while nobody was signed in
      mine = {};
      accountMine = {};
      saved.clear();
      guestList().forEach(function (id) { saved.add(id); });
    }
    if (!wrap) return;
    if (u) {
      clearMsg();
      wrap.innerHTML = '<span class="who" title="' + u.email + '">' + u.email + '</span>'
        + '<button type="button" id="jr-signout">Sign out</button>';
      byId("jr-signout").onclick = function () { sb.auth.signOut(); };
      if (link) link.style.display = "";
      pull();
    } else {
      wrap.innerHTML = '<button type="button" id="jr-signin">Sign in</button>';
      byId("jr-signin").onclick = openPanel;
      if (link) link.style.display = "none";
      byId("jr-my").classList.remove("on");
      renderImport(); renderMy(); markCards();
    }
  }

  function pull() {
    if (!sb || !user) return;
    sb.from("saved_jobs").select("job_id,state,applied_at").then(function (r) {
      if (r && r.error) { fail("Could not load your saved jobs: " + r.error.message); return; }
      mine = {};
      (r.data || []).forEach(function (row) { mine[row.job_id] = row; });
      accountMine = mine;
      renderImport(); renderMy(); markCards();
    }, function () { fail("Could not reach your account. Check your connection and reload."); });
  }

  // Jobs saved on this device before signing in are offered once, explicitly.
  // Nothing is copied into an account until that user says so.
  var importDismissed = false;
  function renderImport() {
    var box = byId("jr-import");
    if (!box) return;
    var ids = user && !importDismissed ? pendingGuest() : [];
    if (!ids.length) { box.innerHTML = ""; box.style.display = "none"; return; }
    box.style.display = "";
    box.innerHTML = '<p class="sub">This browser has ' + ids.length + ' saved job' + (ids.length === 1 ? "" : "s")
      + ' from before you signed in. Add ' + (ids.length === 1 ? "it" : "them") + ' to your account?</p>'
      + '<p><button type="button" id="jr-import-yes">Add ' + (ids.length === 1 ? "it" : "them") + '</button> '
      + '<button type="button" id="jr-import-no">Not now</button></p>';
    byId("jr-import-yes").onclick = importGuest;
    byId("jr-import-no").onclick = function () { importDismissed = true; renderImport(); };
  }

  function importGuest() {
    var ids = pendingGuest();
    if (!ids.length || !user) return;
    var rows = ids.map(function (id) { return { user_id: user.id, job_id: id, state: "saved" }; });
    sb.from("saved_jobs").upsert(rows, { onConflict: "user_id,job_id" }).then(function (r) {
      if (r && r.error) { fail("Could not add those to your account: " + r.error.message); return; }
      // they live in the account now, so they must leave this browser-wide list
      localStorage.removeItem("jr-saved");
      saved.clear();
      ids.forEach(function (id) { if (!mine[id]) mine[id] = { job_id: id, state: "saved" }; });
      accountMine = mine;
      clearMsg(); renderImport(); renderMy(); markCards();
    }, function () { fail("Could not reach your account, so nothing was added."); });
  }

  function setState(id, state) {
    if (!user) return;
    var row = { user_id: user.id, job_id: id, state: state };
    if (state === "applied") row.applied_at = new Date().toISOString();
    sb.from("saved_jobs").upsert(row, { onConflict: "user_id,job_id" }).then(function (r) {
      if (r && r.error) {
        fail("That did not save to your account: " + r.error.message);
        paintHeart(id, !!mine[id]); markCards();
        return;
      }
      clearMsg();
      mine[id] = row; accountMine = mine;
      if (window.posthog && window.posthog.capture) {
        window.posthog.capture(state === "applied" ? "job_applied" : "job_saved", { source: "account" });
      }
      paintHeart(id, true); renderMy(); markCards();
    }, function () {
      fail("That did not save to your account. Check your connection and try again.");
      paintHeart(id, !!mine[id]); markCards();
    });
  }

  function drop(id) {
    if (!user) return;
    sb.from("saved_jobs").delete().eq("user_id", user.id).eq("job_id", id).then(function (r) {
      if (r && r.error) {
        fail("That did not remove from your account: " + r.error.message);
        paintHeart(id, !!mine[id]); markCards();
        return;
      }
      clearMsg();
      delete mine[id]; accountMine = mine;
      if (window.posthog && window.posthog.capture) {
        window.posthog.capture("job_removed", { source: "account" });
      }
      paintHeart(id, false); renderMy(); markCards();
    }, function () {
      fail("That did not remove from your account. Check your connection and try again.");
      paintHeart(id, !!mine[id]); markCards();
    });
  }

  function jobById(id) {
    if (typeof JOBS === "undefined") return null;
    for (var i = 0; i < JOBS.length; i++) if (JOBS[i].id === id) return JOBS[i];
    return null;
  }

  function mySection() {
    if (byId("jr-my")) return byId("jr-my");
    var s = document.createElement("section");
    s.id = "jr-my";
    s.setAttribute("aria-label", "My jobs");
    s.innerHTML = '<h2>My Jobs</h2><p class="sub">The jobs you saved or marked as applied, kept against your email. '
      + 'Email alerts about these jobs are not switched on yet.</p><div id="jr-import"></div>'
      + '<p id="jr-my-msg" class="sub" role="status"></p><div id="jr-my-list"></div>';
    var list = byId("list");
    if (list && list.parentNode) list.parentNode.insertBefore(s, list);
    return s;
  }

  function renderMy() {
    var box = byId("jr-my-list");
    if (!box) return;
    var ids = Object.keys(mine);
    if (!ids.length) {
      box.innerHTML = '<p class="sub">Nothing yet. Use the heart to save a job, or "I applied" on a job you applied to.</p>';
      return;
    }
    var rows = ids.map(function (id) {
      var j = jobById(id) || {};
      var st = mine[id].state || "saved";
      return '<div class="jr-row"><span><a href="' + (j.url || "#") + '" target="_blank" rel="noopener">'
        + (j.title || id) + '</a><span class="jr-state ' + st + '">' + st + '</span><br>'
        + '<span class="co">' + (j.company || "") + (j.location ? " · " + j.location : "") + '</span></span>'
        + '<button type="button" data-drop="' + id + '">Remove</button></div>';
    });
    box.innerHTML = rows.join("");
    box.querySelectorAll("[data-drop]").forEach(function (b) {
      b.onclick = function () { drop(b.getAttribute("data-drop")); };
    });
  }

  function markCards() {
    document.querySelectorAll("#list .job").forEach(function (card) {
      var heart = card.querySelector(".save");
      if (!heart) return;
      var id = heart.dataset.id;
      var state = mine[id] && mine[id].state;
      var actions = card.querySelector(".job-actions");
      var old = card.querySelector(".jr-apply-btn");
      if (old) old.remove();
      var tag = card.querySelector(".jr-state");
      if (state) {
        if (!tag) {
          tag = document.createElement("span");
          var h3 = card.querySelector("h3");
          if (h3) h3.appendChild(tag);
        }
        tag.className = "jr-state " + state;
        tag.textContent = state;
      } else if (tag) {
        tag.remove();
      }
      if (accountMode) paintHeart(id, !!state);
      if (user && actions && state !== "applied") {
        var b = document.createElement("button");
        b.type = "button"; b.className = "jr-apply-btn"; b.textContent = "I applied";
        b.onclick = function () { setState(id, "applied"); };
        actions.appendChild(b);
      }
    });
  }

  function boot() {
    if (!configured) return;           // no project connected yet: leave the page exactly as it is
    style(); nav(); panel(); mySection();
    client(function (err, c) {
      if (err) return;
      c.auth.getSession().then(function (r) {
        // the magic-link return puts tokens in the fragment: take them out of the address bar
        if (location.hash && /(access_token|refresh_token|token_hash|error_description)/.test(location.hash)) {
          try { history.replaceState(null, "", location.pathname + location.search); } catch (e) {}
        }
        signedIn(r.data && r.data.session ? r.data.session.user : null);
      });
      c.auth.onAuthStateChange(function (ev, session) {
        signedIn(session ? session.user : null);
      });
    });
    // the heart is the page's own save control: when signed in, the account owns it
    document.addEventListener("click", function (e) {
      var sv = e.target.closest && e.target.closest(".save");
      if (!sv || !user || !accountMode) return;
      var id = sv.dataset.id;
      if (mine[id]) drop(id); else setState(id, "saved");
    });
    document.addEventListener("click", function (e) {
      var a = e.target.closest && e.target.closest('a[href="#my-jobs"]');
      if (!a) return;
      byId("jr-my").classList.add("on");
      renderMy();
      byId("jr-my").scrollIntoView({ block: "start" });
    });
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", boot);
  else boot();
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
