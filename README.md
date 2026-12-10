# Job Radar - Santhosh V

A job radar for freshers in every field. Every morning it collects fresh
entry-level jobs across sixteen fields (electronics, software, data, mechanical,
civil, electrical, marketing, business, content, HR, QA, finance, sales,
design, operations, support) in Chennai, Bengaluru, Coimbatore and remote,
scores them for fresher-fit, and updates the live
dashboard. Anyone can upload their own resume and get the jobs that match it.

## How it works

- `scrape_jobs.py` collects jobs from Indeed and LinkedIn (via JobSpy) for the
 search terms listed under `FIELD_TERMS`, removes duplicates, drops senior
 roles, and scores each job for fresher-fit. The score is field-neutral: it
 rewards fresher-friendly wording and recognisable skills, and gives no field
 a head start. A full run makes about 128 searches and takes roughly 20-40
 minutes on GitHub Actions.
- `.github/workflows/daily.yml` runs the script every day at 6 AM IST
 (GitHub Actions) and saves the new dashboard to `dashboard.html`.
- `data/jobs.json` is the job list the pages read. The pages fetch it in the
 browser, so the site stays a set of plain static files: any static host
 (Vercel, GitHub Pages, Netlify) can serve it, with no server and no build step.

## Pages and routes

`vercel.json` maps the clean routes to the files. Each page is standalone and
reads `data/jobs.json` in the browser.

| Route | File | What it is |
| --- | --- | --- |
| `/` | `index.html` | Landing page: live counts, the newest roles, how the matching works, and the feedback link |
| `/jobs` | `jobs.html` | The board: search, filters for source, role family, location, job type, posted date and work mode, sort, and 30 more per tap |
| `/jobs/<id>` | `job.html` | One role: the listing text that was collected, the facts, similar roles, and the apply button that goes to the original posting |
| `/match` | `dashboard.html` | The resume matcher, unchanged: upload a resume and every role is scored against it in the browser |
| `/dashboard` | `dashboard.html` | The dashboard on its own URL, the same page the daily run writes |
| `/insights` | `insights.html` | Counts by area, role family, company and source, taken from the same list the board shows |
| `/about` | `about.html` | What the site collects, what it does not, and where the numbers come from |
| `/report` | `report.html` | Usage numbers with the time they were read |
| `/feedback` | `feedback.html` | The feedback form |

Two honest limits worth knowing before reading the numbers: the job list has no
experience or salary field, so the type filter says "Not stated" for listings
that do not declare one, and companies that run their own portals with no public
feed (the large IT services firms) are not covered at all.

The same files are also served by GitHub Pages, where there are no rewrites, so
`404.html` maps the clean routes to their `.html` files and passes
`/jobs/<id>` through as `job.html?id=<id>`.

## Setup (about 10 minutes, no coding needed)

1. On github.com, create a new **public** repository called `Job-radar`.
2. Upload these files (Add file -> Upload files). Keep the folder structure:
 - `scrape_jobs.py`
 - `requirements.txt`
 - `.github/workflows/daily.yml` (create with "Add file -> Create new file"
 and type the full path as the name)
3. Go to the **Actions** tab, enable workflows, select "Daily Job Radar" and
 click **Run workflow** once. Wait for the green tick (2-5 minutes).
4. On vercel.com, sign up with GitHub, choose **Add New -> Project**, import
 `Job-radar`, leave all settings at default (Framework: Other), and Deploy.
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
