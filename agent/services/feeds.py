"""Public job feeds for Greenhouse, Lever and Ashby, and the free filters. No login, no scraping."""
import html
import re
from datetime import datetime, timezone as tz
from html.parser import HTMLParser
from urllib.parse import quote

import httpx
from django.conf import settings
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from agent.models import Application, Config, Job

from . import activity, sponsorship
from .places import country_of

BLOCK = {"p", "div", "li", "br", "h1", "h2", "h3", "h4", "ul", "ol", "tr"}


class _Text(HTMLParser):
    def __init__(self):
        super().__init__()
        self.out, self.skip = [], 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self.skip += 1
        elif tag in BLOCK:
            self.out.append("\n- " if tag == "li" else "\n")

    def handle_endtag(self, tag):
        if tag in ("script", "style") and self.skip:
            self.skip -= 1

    def handle_data(self, data):
        if not self.skip:
            self.out.append(data)


def to_text(markup):
    p = _Text()
    p.feed(markup or "")
    return re.sub(r"\n\s*\n+", "\n\n", re.sub(r"[ \t\xa0]+", " ", "".join(p.out))).strip()


def pretty(board):
    return re.sub(r"[-_]+", " ", board).title()


def greenhouse(client, board):
    r = client.get(f"https://boards-api.greenhouse.io/v1/boards/{quote(board)}/jobs", params={"content": "true"})
    r.raise_for_status()
    for j in r.json()["jobs"]:
        page = f"https://job-boards.greenhouse.io/{quote(board)}/jobs/{j['id']}"
        # Employers with their own careers site redirect that page; Greenhouse's embed address shows its form directly.
        own = "greenhouse.io" not in (j.get("absolute_url") or "greenhouse.io")
        form = f"https://job-boards.greenhouse.io/embed/job_app?for={quote(board)}&token={j['id']}" if own else page
        yield dict(external_id=str(j["id"]), company=j.get("company_name") or pretty(board), title=j["title"].strip(),
                   location=(j.get("location") or {}).get("name") or "", description=to_text(html.unescape(j.get("content") or "")),
                   url=j.get("absolute_url") or page, apply_url=form, posted_at=parse_datetime(j.get("first_published") or j.get("updated_at") or ""))


def lever(client, board):
    r = client.get(f"https://api.lever.co/v0/postings/{quote(board)}", params={"mode": "json"})
    r.raise_for_status()
    for j in r.json():
        parts = [j.get("descriptionPlain") or ""]
        parts += [f"{x['text']}\n{to_text(x['content'])}" for x in j.get("lists") or []]
        parts.append(j.get("additionalPlain") or "")
        pay = j.get("salaryRange") or {}
        yield dict(external_id=j["id"], company=pretty(board), title=j["text"].strip(),
                   location=(j.get("categories") or {}).get("location") or "", country=(j.get("country") or "")[:2],
                   remote=j.get("workplaceType") == "remote", description="\n\n".join(p for p in parts if p),
                   url=j["hostedUrl"], apply_url=j["applyUrl"],
                   salary=f"{pay['currency']} {pay['min']:,}–{pay['max']:,}" if pay.get("max") and pay.get("min") else "",
                   salary_max=_yearly(pay.get("max"), pay.get("interval")),
                   posted_at=datetime.fromtimestamp(j["createdAt"] / 1000, tz.utc) if j.get("createdAt") else None)


def ashby(client, board):
    r = client.get(f"https://api.ashbyhq.com/posting-api/job-board/{quote(board)}", params={"includeCompensation": "true"})
    r.raise_for_status()
    for j in r.json()["jobs"]:
        if not j.get("isListed", True):
            continue
        comp = j.get("compensation") or {}
        pay = [c for t in comp.get("compensationTiers") or [] for c in t.get("components") or []
               if c.get("compensationType") == "Salary" and c.get("maxValue")]
        yield dict(external_id=j["id"], company=pretty(board), title=j["title"].strip(), location=j.get("location") or "",
                   remote=bool(j.get("isRemote")), description=j.get("descriptionPlain") or to_text(j.get("descriptionHtml")),
                   url=j["jobUrl"], apply_url=j.get("applyUrl") or j["jobUrl"],
                   salary=comp.get("compensationTierSummary") or "",
                   salary_max=max((_yearly(c["maxValue"], c.get("interval")) or 0 for c in pay), default=0) or None,
                   posted_at=parse_datetime(j.get("publishedAt") or ""))


def demo(client, board):
    r = client.get(f"{settings.DEMO_SITE}/jobs.json")
    r.raise_for_status()
    for j in r.json():
        yield j | {"url": settings.DEMO_SITE + j["path"], "apply_url": settings.DEMO_SITE + j["path"]}


def _yearly(amount, interval):
    # Only yearly pay can be compared with the user's minimum salary.
    if not amount or not re.search("year", str(interval or ""), re.I):
        return None
    return int(amount)


SOURCES = {"greenhouse": greenhouse, "lever": lever, "ashby": ashby}
FIELDS = ("company", "title", "location", "country", "remote", "salary", "salary_max", "description", "url",
          "apply_url", "posted_at")


def parse_board(line):
    """'greenhouse:acme' or a pasted careers link -> (source, board)."""
    line = line.strip()
    m = re.search(r"(greenhouse)\.io/(?:embed/job_(?:board|app)\?for=)?([\w-]+)|jobs\.(lever)\.co/([\w.-]+)|jobs\.(ashbyhq)\.com/([^/?#\s]+)", line)
    if m:
        name, board = [g for g in m.groups() if g]
        return ("ashby" if name == "ashbyhq" else name), board
    source, _, board = line.partition(":")
    source, board = source.strip().lower(), board.strip()
    known = source in SOURCES or (source == "demo" and settings.ALLOW_DEMO_SITE)
    if not known or not re.fullmatch(r"[\w. %-]+", board):
        raise ValueError(f"'{line}' is not a job board. Use a careers link or greenhouse:company.")
    return source, board


def save_rows(source, board, rows, via="", company="", keep=None):
    """Update one board's jobs; `keep` picks which unknown ones to add. Returns how many are new."""
    new, seen = 0, {str(r["external_id"]) for r in rows}
    old = set(Job.objects.filter(source=source, board=board).values_list("external_id", flat=True))
    for row in rows:
        ext = str(row["external_id"])
        if keep and ext not in old and not keep(row):
            continue
        vals = {k: row[k] for k in FIELDS if k in row}
        vals["country"] = (vals.get("country") or country_of(vals["location"])).upper()
        vals["remote"] = bool(vals.get("remote")) or "remote" in vals["location"].lower()
        if company:
            vals["company"] = company
        _, made = Job.objects.update_or_create(source=source, board=board, external_id=ext, defaults=vals, create_defaults=vals | {"found_via": via})
        new += made
    if rows:  # an empty reply may be a hiccup, so do not close everything over it
        gone = Job.objects.filter(source=source, board=board).exclude(external_id__in=seen).exclude(status=Job.Status.CLOSED)
        Application.objects.filter(job__in=gone, status__in=["queued", "ready", "approved", "needs_you"]).update(
            status="failed", block_kind="closed", block_reason="The employer closed this posting.")
        gone.update(status=Job.Status.CLOSED, skip_reason="Posting closed")
    return new


def discover():
    """Refresh every board and job site. Returns (new job count, problems)."""
    from . import leads
    activity.purge()
    cfg, problems, before = Config.load(), [], Job.objects.count()
    with httpx.Client(timeout=60, headers={"User-Agent": "job-agent-poc"}) as client:
        for line in cfg.lines(cfg.boards):
            with activity.doing("search", line) as row:
                try:
                    source, board = parse_board(line)
                    rows = list((demo if source == "demo" else SOURCES[source])(client, board))
                except (ValueError, KeyError, TypeError, httpx.HTTPError) as e:
                    problems.append(f"{line}: {e}")
                    row.state, row.text = "failed", f"{line}: {e}"
                    continue
                row.text = f"{line}: {len(rows)} open, {save_rows(source, board, rows)} new"
        problems += leads.search(client, cfg)
    cfg.last_search = timezone.now()
    cfg.save(update_fields=["last_search"])
    return Job.objects.count() - before, problems


def basic_filter(job, cfg):
    """Company, title, place and pay: what can be checked before the full post is known."""
    title, loc = job.title.lower(), job.location.lower()
    has = lambda words, text: next((w for w in words if re.search(rf"(?<!\w){re.escape(w.lower())}(?!\w)", text)), None)
    if hit := has(cfg.lines(cfg.blocked_companies), job.company.lower()):
        return f"Company on your avoid list: {hit}"
    if hit := has(cfg.lines(cfg.exclude_titles), title):
        return f"Title has an excluded word: {hit}"
    wanted = cfg.lines(cfg.target_titles)
    if wanted and not has(wanted, title):
        return "Title is not one of your target roles"
    places = cfg.lines(cfg.locations)
    if places and not has(places, loc) and not (cfg.remote_ok and job.remote):
        return "Location does not match"
    if cfg.min_salary and job.salary_max and job.salary_max < cfg.min_salary:
        return f"Top salary is below your minimum ({job.salary})"
    return ""


def hard_filter(job, cfg):
    """Free checks before any AI is paid for. Returns a reason to skip, or ''."""
    if reason := basic_filter(job, cfg) or sponsorship.block(job, cfg):
        return reason
    if job.source in ("jobright", "foorilla"):
        return "Apply yourself: the agent cannot fill this employer's form"
    twin = Job.objects.filter(company__iexact=job.company, title__iexact=job.title, location=job.location,
                              status=Job.Status.MATCHED).exclude(pk=job.pk).first()
    if twin:
        return "Same role already matched from another posting"
    return ""
