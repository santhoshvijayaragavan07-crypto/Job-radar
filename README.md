# Job-radar# Job Radar - Santhosh V

A job radar for freshers in every field. Every morning it collects fresh
entry-level jobs across eleven fields (electronics, software, data, mechanical,
civil, electrical, marketing, business, content, HR, QA) in Chennai, Bengaluru,
Coimbatore and remote, scores them for fresher-fit, and updates the live
dashboard. Anyone can upload their own resume and get the jobs that match it.

## How it works

- `scrape_jobs.py` collects jobs from Indeed and LinkedIn (via JobSpy) for the
  search terms listed under `FIELD_TERMS`, removes duplicates, drops senior
  roles, and scores each job for fresher-fit. The score is field-neutral: it
  rewards fresher-friendly wording and recognisable skills, and gives no field
  a head start. A full run makes about 128 searches and takes roughly 20-40
  minutes on GitHub Actions.
- `.github/workflows/daily.yml` runs the script every day at 6 AM IST
  (GitHub Actions) and saves the new dashboard.
- `index.html` is the dashboard. It is a plain static page, so any static
  host (Vercel, GitHub Pages, Netlify) can serve it.

## Setup (about 10 minutes, no coding needed)

1. On github.com, create a new **public** repository called `job-radar`.
2. Upload these files (Add file -> Upload files). Keep the folder structure:
   - `scrape_jobs.py`
   - `requirements.txt`
   - `.github/workflows/daily.yml` (create with "Add file -> Create new file"
     and type the full path as the name)
3. Go to the **Actions** tab, enable workflows, select "Daily Job Radar" and
   click **Run workflow** once. Wait for the green tick (2-5 minutes).
4. On vercel.com, sign up with GitHub, choose **Add New -> Project**, import
   `job-radar`, leave all settings at default (Framework: Other), and Deploy.
5. Done. Your dashboard is live at your Vercel link, and it refreshes itself
   every morning.

## Matching jobs to a resume

The dashboard opens with **Match jobs to your resume**. Upload a resume (PDF or
TXT, or paste the text) and every listed job is scored against it, then shown
sorted by how well it matches, with the skills found on the resume and the
skills the top matches ask for that the resume does not show.

Matching runs entirely in the browser: keyword and skill overlap against each
job's title, skill tags and short description, checked against a fixed skill
list. No API, no language model, and the file is never uploaded anywhere. PDF
text is read with pdf.js from a CDN, so the page needs to reach
cdnjs.cloudflare.com for PDF uploads (a paste works offline).

## Make it yours

Edit the marked section at the top of `scrape_jobs.py` to change fields,
search terms, cities, sites or how many jobs it pulls. `FIELD_TERMS` maps a
field name to the search terms that feed it, and the field name becomes a
filter chip on the page. Commit the change and the next daily run uses it.

## Feedback

The page has a short feedback form at the bottom: what someone was looking for
and what the site got wrong. It needs no account and asks for no email
address. Answers go to a Google Form owned by Santhosh, and a linked Google
Sheet holds the responses.

## Note

Job sites sometimes block automated requests, so some days a source may
return fewer jobs. The script uses whatever succeeds, so the dashboard
always stays up.
