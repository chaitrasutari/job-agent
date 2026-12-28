"""Jobs found through Jobright and foorilla, traced to the employer's own form.

Jobright: the lists it publishes on GitHub. foorilla: its paid API. Neither website is scraped.
A job whose form is not on Greenhouse, Lever or Ashby is kept as a link for the user to apply to.
"""
import re
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import date, timedelta

import httpx
from django.conf import settings
from django.utils import timezone
from django.utils.dateparse import parse_date, parse_datetime

from agent.models import CompanyBoard, Job

from . import activity, feeds, sponsorship, titles
from .places import country_of

RAW = "https://raw.githubusercontent.com/jobright-ai/{}/HEAD/README.md"
H1B_LIST = "Daily-H1B-Jobs-In-Tech"
FOORILLA = "https://foorilla.com/api/v1/hiring/job/"
FRESH, RECHECK = timedelta(days=30), timedelta(days=14)
LOOKUPS = 40  # new companies looked up per search, to go easy on the job systems
ERRORS = (httpx.HTTPError, ValueError, KeyError, TypeError)


@dataclass
class Lead:
    company: str
    title: str
    location: str
    url: str
    posted: date | None = None
    website: str = ""
    h1b: str = ""        # "stated" or "history", from Jobright's H1B list
    ext: str = ""

    def as_job(self, source):
        return Job(source=source, board="lead", external_id=self.ext, company=self.company[:200], title=self.title[:300],
                   location=self.location[:300], country=country_of(self.location), remote="remote" in self.location.lower(),
                   url=self.url, apply_url=self.url)


# ---- Jobright ------------------------------------------------------------

def _day(text, today):
    """'2026-05-06' or 'Dec 28', which has no year."""
    if d := parse_date(text):
        return d
    m = re.fullmatch(r"([A-Z][a-z]{2}) (\d{1,2})", text)
    months = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()
    if not m or m[1] not in months:
        return None
    for year in (today.year, today.year - 1):
        try:
            d = date(year, months.index(m[1]) + 1, int(m[2]))
        except ValueError:
            continue
        if d <= today + timedelta(days=1):
            return d
    return None


def parse_list(text, today):
    """Rows of one Jobright table. An arrow in the company column repeats the company above."""
    out, cols, company, site = [], None, "", ""
    for line in text.splitlines():
        if not line.startswith("|"):
            continue
        cells = [c.strip() for c in re.split(r"(?<!\\)\|", line.strip())[1:-1]]
        if "Company" in cells and "Job Title" in cells:
            cols = cells
            continue
        if not cols or len(cells) != len(cols) or set(line) <= set("|- :"):
            continue
        row = dict(zip(cols, cells))
        link = lambda s: re.search(r"\[(.+)\]\((\S+?)\)", s)
        if m := link(row["Company"]):
            company, site = m[1], m[2]
        elif not row["Company"].startswith("↳"):
            company, site = row["Company"].strip("* "), ""
        job = link(row.get("Link") or row["Job Title"])
        title = (link(row["Job Title"]) or [0, row["Job Title"]])[1].replace("\\|", "|").strip("* ")
        ext = job and re.search(r"jobright\.ai/jobs/info/(\w+)", job[2])
        if not (company and title and ext):
            continue
        mark = row.get("H1B status", "")
        out.append(Lead(company=company, title=title, location=row.get("Location", ""), url=f"https://jobright.ai/jobs/info/{ext[1]}",
                        posted=_day(row.get("Date Posted", ""), today), website=site, ext=ext[1],
                        h1b="stated" if "🏅" in mark else "history" if "🥈" in mark else ""))
    return out


def jobright(client, cfg):
    problems, leads, today = [], {}, timezone.localdate()
    for name in dict.fromkeys([H1B_LIST, *cfg.lines(cfg.jobright_lists)]):
        try:
            r = client.get(RAW.format(name))
            r.raise_for_status()
            rows = parse_list(r.text, today)
            if not rows:
                raise ValueError("no jobs could be read from this list")
        except ERRORS as e:
            problems.append(f"Jobright {name}: {e}")
            continue
        # The H1B list covers the United States only.
        sponsorship.remember((x.company, "US", ("Listed a job that sponsors H-1B" if x.h1b == "stated" else "Has sponsored H-1B for similar roles")
                              + f", according to Jobright{x.posted.strftime(' (%B %Y)') if x.posted else ''}", x.posted) for x in rows if x.h1b)
        leads.update({x.ext: x for x in rows if x.posted and x.posted >= today - FRESH})
    return trace(client, cfg, list(leads.values()), "jobright", "Jobright") + problems


# ---- foorilla ------------------------------------------------------------

def foorilla(client, cfg):
    leads, by_board, sponsors, today = {}, {}, [], timezone.localdate()
    asks = {"history": ["visa_stated", "visa_job_country"], "stated": ["visa_stated"], "any": [None]}[cfg.sponsor_filter]
    for title in cfg.lines(cfg.target_titles)[:10]:
        for only in asks:
            params = {"title": title, "order": "-published", "page_size": 100, "published_after": (timezone.now() - FRESH).strftime("%Y-%m-%dT%H:%M:%SZ")}
            try:
                r = client.get(FOORILLA, params=params | ({only: "true"} if only else {}), headers={"Api-Key": settings.FOORILLA_API_KEY})
                if r.status_code in (401, 402, 403):
                    return ["foorilla: the API key was refused. Full access needs its PRO+ plan."]
                r.raise_for_status()
                rows = r.json()["results"]
                for j in rows:
                    x = Lead(company=(j.get("company") or {}).get("name") or "", title=j["title"].strip(), location=j.get("location") or "",
                             url=j["apply_url"], ext=str(j["id"]), posted=getattr(parse_datetime(j.get("published") or ""), "date", lambda: None)())
                    if not x.company or not re.match(r"https?://", x.url):
                        continue
                    leads[x.ext] = x
                    if only == "visa_job_country":
                        sponsors.append((x.company, country_of(x.location), "Sponsors work visas in this country, according to foorilla", x.posted or today))
            except ERRORS as e:
                return [f"foorilla: {e}"]
    sponsorship.remember(sponsors)
    # foorilla gives the employer's own link, so there is no need to look for the company's board.
    rest = []
    for x in leads.values():
        try:
            by_board.setdefault(feeds.parse_board(x.url), []).append(x)
        except ValueError:
            rest.append(x)
    problems = _read_titles(leads.values(), cfg, "foorilla")
    for (source, board), found in by_board.items():
        found = [x for x in found if not feeds.basic_filter(x.as_job("foorilla"), cfg)]
        if not found or source not in feeds.SOURCES:
            continue
        try:
            rows = list(feeds.SOURCES[source](client, board))
        except ERRORS as e:
            problems.append(f"{source}:{board}: {e}")
            continue
        feeds.save_rows(source, board, rows, via="foorilla", keep=lambda r: any(str(r["external_id"]) in x.url for x in found))
    save_links(rest, cfg, "foorilla", "foorilla")
    return problems


# ---- from a lead to the employer's own form ------------------------------

def _plain(title):
    return re.sub(r"[\W_]+", " ", title.lower()).strip()


def probe(client, leads):
    """Find this company's own board. A matching name is not enough: it must also list the same job."""
    x = leads[0]
    base, titles = sponsorship.key(x.company), {_plain(y.title) for y in leads}
    words = re.sub(r"[^\w\s-]", "", x.company.lower()).split()
    host = re.search(r"https?://(?:www\.)?([\w-]+)\.", x.website or "")
    for slug in dict.fromkeys(s for s in (base, "-".join(words), host and host[1]) if s and len(s) > 1):
        for source in feeds.SOURCES:
            try:
                # Many boards are looked up at once, so keep texts only for the jobs that were asked for.
                rows = [{**r, "description": feeds.text_of(r)} if _plain(r["title"]) in titles else {k: v for k, v in r.items() if k != "description"}
                        for r in feeds.read_short(client, source, slug)]
            except ERRORS:
                continue
            # The job's own text (or Greenhouse's company name) must name the company: "Software Engineer" exists everywhere.
            if any(_plain(r["title"]) in titles and (sponsorship.key(r["company"]) == base and source == "greenhouse"
                   or base in re.sub(r"[\W_]+", "", feeds.text_of(r).lower())) for r in rows):
                return source, slug, rows
    return "", "", []


def _read_titles(leads, cfg, source):
    """Titles that pass every other filter go to the AI before they are dropped."""
    return titles.judge([x.title for x in leads if feeds.basic_filter(x.as_job(source), cfg) == feeds.OTHER_ROLE], cfg)


def trace(client, cfg, leads, source, via):
    problems = _read_titles(leads, cfg, source)
    groups = defaultdict(list)
    for x in leads:
        if not feeds.basic_filter(x.as_job(source), cfg):
            groups[sponsorship.key(x.company)].append(x)
    saved = {b.key: b for b in CompanyBoard.objects.filter(key__in=groups, checked_at__gte=timezone.now() - RECHECK)}
    known = {feeds.parse_board(line) for line in feeds.all_boards(cfg)}
    # Companies already known to sponsor are looked up first.
    likely = lambda k: not sponsorship.assess(groups[k][0].as_job(source), cfg)[0]
    todo = sorted((k for k in groups if k and k not in saved), key=likely)[:LOOKUPS]
    with ThreadPoolExecutor(3) as pool:
        found = dict(zip(todo, pool.map(lambda k: probe(client, groups[k]), todo)))
    for k, xs in groups.items():
        if k in found:
            system, board, rows = found[k]
            CompanyBoard.objects.update_or_create(key=k, defaults={"source": system, "board": board, "checked_at": timezone.now()})
        elif k in saved:
            system, board, rows = saved[k].source, saved[k].board, None
        else:
            continue  # over this search's limit, so next time
        titles = {_plain(x.title) for x in xs}
        if system and (system, board) not in known:
            try:
                rows = rows if rows is not None else [
                    {**r, "description": feeds.text_of(r)} if _plain(r["title"]) in titles else r for r in feeds.read_short(client, system, board)]
            except ERRORS as e:
                problems.append(f"{system}:{board}: {e}")
                continue
            feeds.save_rows(system, board, rows, via=via, company=xs[0].company, keep=lambda r: _plain(r["title"]) in titles)
        if system:
            here = {_plain(r["title"]) for r in rows or []} if (system, board) not in known else titles
            xs = [x for x in xs if _plain(x.title) not in here]
        save_links(xs, cfg, source, via)
    return problems


def save_links(leads, cfg, source, via):
    """Jobs the agent cannot fill in. They are kept, with the reason, so the user can open them."""
    for x in leads:
        job = x.as_job(source)
        reason = feeds.hard_filter(job, cfg)
        Job.objects.get_or_create(source=source, board="lead", external_id=x.ext, defaults=dict(
            company=job.company, title=job.title, location=job.location, country=job.country, remote=job.remote, url=x.url, apply_url=x.url,
            found_via=via, status=Job.Status.SKIPPED, skip_reason=reason, sponsorship=job.sponsorship, sponsorship_note=job.sponsorship_note))


def search(client, cfg):
    problems = []
    for name, site, on in (("Jobright", jobright, cfg.use_jobright), ("foorilla", foorilla, cfg.use_foorilla and settings.FOORILLA_API_KEY)):
        if on:
            with activity.doing("search", name) as line:
                before = Job.objects.count()
                bad = site(client, cfg)
                line.text = f"{name}: {Job.objects.count() - before} new" + (f", {len(bad)} problems" if bad else "")
                problems += bad
    return problems
