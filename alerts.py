#!/usr/bin/env python3
"""Job Radar alerts.

Runs after scrape_jobs.py in the daily workflow. Compares yesterday's
data/jobs_prev.json with today's data/jobs.json, records what changed for the
jobs people saved or marked as applied, and emails them about it.

Nothing is sent unless the mail settings exist. With no Supabase service key
the script exits cleanly and the daily job carries on.

Environment:
  SUPABASE_URL          https://<ref>.supabase.co
  SUPABASE_SERVICE_KEY  service_role key (never the publishable key)
  SMTP_HOST             default smtp.gmail.com (smtp-relay.brevo.com now)
  SMTP_PORT             default 587
  SMTP_USER             the relay SMTP login
  SMTP_PASS             the relay SMTP key
  ALERTS_FROM_EMAIL     verified sender address, defaults to SMTP_USER
  ALERTS_FROM_NAME      default "Job Radar"
"""

import json
import os
import smtplib
import ssl
import sys
import urllib.error
import urllib.parse
import urllib.request
from email.message import EmailMessage

PUBLISHABLE = "sb_publishable_zh_hngKiyoTBg-edwGaPTw_PGTW4Smy"

PREV = "data/jobs_prev.json"
CUR = "data/jobs.json"
SITE = "https://job-radar-3k11.vercel.app/"

# fields worth telling someone about, and the change kind each maps to
WATCH = {
    "title": "title",
    "company": "company",
    "salary": "salary",
    "date_posted": "reposted",
}


def load(path):
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        return None
    if isinstance(data, dict):
        data = data.get("jobs", [])
    return {j["id"]: j for j in data if j.get("id")}


def diff(prev, cur, watched_ids):
    """Changes for the jobs someone is tracking. Returns list of dicts."""
    out = []
    for job_id in sorted(watched_ids):
        before = prev.get(job_id)
        after = cur.get(job_id)
        if before and not after:
            out.append({
                "job_id": job_id,
                "kind": "gone",
                "detail": before.get("title", "") + " at " + before.get("company", ""),
            })
            continue
        if not before or not after:
            continue
        for field, kind in WATCH.items():
            old = (before.get(field) or "").strip()
            new = (after.get(field) or "").strip()
            if old and new and old != new:
                out.append({
                    "job_id": job_id,
                    "kind": kind,
                    "detail": "%s -> %s" % (old[:120], new[:120]),
                })
    return out


def api(path, method="GET", body=None, key=None, base=None, prefer=None):
    url = (base or os.environ["SUPABASE_URL"]).rstrip("/") + path
    # New-style secret keys go in Authorization; the apikey header carries the
    # publishable key (it is public and already shipped in the page).
    headers = {
        "apikey": os.environ.get("SUPABASE_PUBLISHABLE_KEY", PUBLISHABLE),
        "Authorization": "Bearer " + key,
        "Content-Type": "application/json",
    }
    if prefer:
        headers["Prefer"] = prefer
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=45) as r:
            raw = r.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:400]
        raise RuntimeError("%s %s -> HTTP %s: %s" % (method, path, exc.code, detail)) from None
    return json.loads(raw) if raw.strip() else None


def _scrub(text):
    """Never let the SMTP login or password reach a log line."""
    for key in ("SMTP_PASS", "SMTP_USER"):
        val = os.environ.get(key) or ""
        if val and val in text:
            text = text.replace(val, "***")
    return text


def send_mail(to_addr, lines):
    host = os.environ.get("SMTP_HOST", "smtp.gmail.com")
    port = int(os.environ.get("SMTP_PORT", "587"))
    user = os.environ["SMTP_USER"]
    password = os.environ["SMTP_PASS"]
    name = os.environ.get("ALERTS_FROM_NAME", "Job Radar")
    # A relay logs in with its own SMTP login but only lets a verified sender
    # address appear in From, so the two are separate values.
    from_addr = os.environ.get("ALERTS_FROM_EMAIL") or user

    msg = EmailMessage()
    msg["Subject"] = lines[0]
    msg["From"] = "%s <%s>" % (name, from_addr)
    msg["To"] = to_addr
    msg.set_content("\n".join(lines[1:]))

    ctx = ssl.create_default_context()
    with smtplib.SMTP(host, port, timeout=45) as s:
        s.starttls(context=ctx)
        s.login(user, password)
        s.send_message(msg)


def describe(row):
    kind = row["kind"]
    detail = row.get("detail") or ""
    if kind == "gone":
        return "This posting is no longer listed: " + detail
    if kind == "reposted":
        return "It was reposted with a new date: " + detail
    if kind == "salary":
        return "The pay changed: " + detail
    if kind == "title":
        return "The title changed: " + detail
    if kind == "company":
        return "The company name changed: " + detail
    return detail


def main():
    cur = load(CUR)
    if cur is None:
        print("alerts: no data/jobs.json, nothing to do")
        return 0
    prev = load(PREV)
    if prev is None:
        print("alerts: no previous snapshot yet, first run does nothing")
        return 0

    key = os.environ.get("SUPABASE_SERVICE_KEY")
    if not key or not os.environ.get("SUPABASE_URL"):
        print("alerts: no Supabase service key set, skipping (nothing sent)")
        return 0

    saved = api("/rest/v1/saved_jobs?select=user_id,job_id,state", key=key) or []
    watched = {row["job_id"] for row in saved}
    if not watched:
        print("alerts: nobody is tracking a job yet")
        return 0

    changes = diff(prev, cur, watched)
    if changes:
        # unique (job_id, kind, detected_on) makes a re-run harmless
        api("/rest/v1/job_changes", method="POST", body=changes, key=key,
            prefer="resolution=ignore-duplicates,return=minimal")
    print("alerts: %d change(s) across %d tracked job(s)" % (len(changes), len(watched)))

    if not (os.environ.get("SMTP_USER") and os.environ.get("SMTP_PASS")):
        print("alerts: mail is not configured, changes recorded but nothing sent")
        return 0

    pending = api("/rest/v1/pending_alerts?select=user_id,job_id,state,change_id,kind,detail", key=key) or []
    if not pending:
        print("alerts: nothing pending to send")
        return 0

    users = api("/auth/v1/admin/users?per_page=200", key=key) or {}
    emails = {u["id"]: u.get("email") for u in users.get("users", [])}

    by_user = {}
    for row in pending:
        by_user.setdefault(row["user_id"], []).append(row)

    sent, failed = 0, 0
    for user_id, rows in by_user.items():
        to_addr = emails.get(user_id)
        if not to_addr:
            print("alerts: no address for user %s, skipping" % user_id)
            failed += len(rows)
            continue
        lines = ["Your Job Radar jobs changed"]
        lines.append("")
        lines.append("You asked Job Radar to watch these, and something moved today.")
        lines.append("")
        for row in rows:
            lines.append("- " + describe(row))
            lines.append("  " + SITE)
        lines.append("")
        lines.append("You are getting this because you saved or marked these jobs as applied on Job Radar.")
        lines.append("Sign in with the same email to change or remove them.")
        try:
            send_mail(to_addr, lines)
        except Exception as exc:  # noqa: BLE001 - one bad address must not stop the rest
            print("alerts: send failed for %s: %s" % (to_addr, _scrub(str(exc))))
            failed += len(rows)
            continue
        api("/rest/v1/alerts_sent", method="POST", key=key, prefer="return=minimal",
            body=[{"user_id": user_id, "job_id": r["job_id"], "change_id": r["change_id"]} for r in rows])
        sent += len(rows)
        print("alerts: sent %d item(s) to %s" % (len(rows), to_addr))

    print("alerts: done, %d sent, %d not sent" % (sent, failed))
    return 0


if __name__ == "__main__":
    sys.exit(main())
