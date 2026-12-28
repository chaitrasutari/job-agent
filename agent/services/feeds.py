"""Public job feeds for Greenhouse, Lever and Ashby, and the free filters. No login, no scraping."""
import ctypes
import gc
import html
import logging
import re
import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone as tz
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import quote

import httpx
from django.conf import settings
from django.db import DatabaseError, transaction
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from agent.models import Application, Board, CompanyBoard, Config, Job

from . import activity, sponsorship, titles
from .places import country_of

log = logging.getLogger(__name__)
# Companies whose public boards had open jobs in December 2026, on the job systems the agent can fill in.
ALL_BOARDS = (Path(__file__).parent.parent / "boards.txt").read_text().splitlines()
READERS = 4  # boards read at once
LONG_LIST = threading.Lock()  # lists with every job's full text are large, so only one is held at a time
OTHER_ROLE = "Title is not one of your target roles"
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


def _get(client, url, params=None):
    """Tries again, slower, when a job system is busy."""
    for wait in (2, 6, 15, None):
        try:
            r = client.get(url, params=params)
            busy = r.status_code == 429 or r.status_code >= 500
        except (httpx.TimeoutException, httpx.NetworkError, httpx.RemoteProtocolError):
            r, busy = None, True
            if wait is None:
                raise
        if not busy or wait is None:
            r.raise_for_status()
            return r
        after = r.headers.get("retry-after", "") if r is not None else ""
        time.sleep(min(int(after), 30) if after.isdigit() else wait)


def greenhouse(client, board, short=False):
    """`short` reads the small list and fetches a job's text only when it is asked for."""
    base = f"https://boards-api.greenhouse.io/v1/boards/{quote(board)}/jobs"
    r = _get(client, base, params={} if short else {"content": "true"})

    def text(j):
        if "content" not in j:
            one = _get(client, f"{base}/{j['id']}")
            j = one.json()
        return to_text(html.unescape(j.get("content") or ""))

    for j in r.json()["jobs"]:
        page = f"https://job-boards.greenhouse.io/{quote(board)}/jobs/{j['id']}"
        # Employers with their own careers site redirect that page; Greenhouse's embed address shows its form directly.
        own = "greenhouse.io" not in (j.get("absolute_url") or "greenhouse.io")
        form = f"https://job-boards.greenhouse.io/embed/job_app?for={quote(board)}&token={j['id']}" if own else page
        yield dict(external_id=str(j["id"]), company=j.get("company_name") or pretty(board), title=j["title"].strip(),
                   location=(j.get("location") or {}).get("name") or "", description=lambda j=j: text(j),
                   url=j.get("absolute_url") or page, apply_url=form, posted_at=parse_datetime(j.get("first_published") or j.get("updated_at") or ""))


def _lever_pages(client, board, size=250):
    """Some boards list thousands of jobs with full texts, too much to hold at once."""
    for skip in range(0, 10_000, size):
        r = _get(client, f"https://api.lever.co/v0/postings/{quote(board)}", params={"mode": "json", "limit": size, "skip": skip})
        page = r.json()
        yield from page
        if len(page) < size:
            return


def _lever_text(j):
    parts = [j.get("descriptionPlain") or ""]
    parts += [f"{x['text']}\n{to_text(x['content'])}" for x in j.get("lists") or []]
    return "\n\n".join(p for p in [*parts, j.get("additionalPlain") or ""] if p)


def text_of(row):
    """Readers leave the long text for later: most jobs are dropped by title, and cleaning HTML is slow."""
    d = row.get("description", "")
    return d() if callable(d) else d


def lever(client, board):
    for j in _lever_pages(client, board):
        pay = j.get("salaryRange") or {}
        yield dict(external_id=j["id"], company=pretty(board), title=j["text"].strip(),
                   location=(j.get("categories") or {}).get("location") or "", country=(j.get("country") or "")[:2],
                   remote=j.get("workplaceType") == "remote", description=lambda j=j: _lever_text(j),
                   url=j["hostedUrl"], apply_url=j["applyUrl"],
                   salary=f"{pay['currency']} {pay['min']:,}–{pay['max']:,}" if pay.get("max") and pay.get("min") else "",
                   salary_max=_yearly(pay.get("max"), pay.get("interval")),
                   posted_at=datetime.fromtimestamp(j["createdAt"] / 1000, tz.utc) if j.get("createdAt") else None)


def ashby(client, board):
    r = _get(client, f"https://api.ashbyhq.com/posting-api/job-board/{quote(board)}", params={"includeCompensation": "true"})
    for j in r.json()["jobs"]:
        if not j.get("isListed", True):
            continue
        comp = j.get("compensation") or {}
        pay = [c for t in comp.get("compensationTiers") or [] for c in t.get("components") or []
               if c.get("compensationType") == "Salary" and c.get("maxValue")]
        yield dict(external_id=j["id"], company=pretty(board), title=j["title"].strip(), location=j.get("location") or "",
                   remote=bool(j.get("isRemote")), description=lambda j=j: j.get("descriptionPlain") or to_text(j.get("descriptionHtml")),
                   url=j["jobUrl"], apply_url=j.get("applyUrl") or j["jobUrl"],
                   salary=comp.get("compensationTierSummary") or "",
                   salary_max=max((_yearly(c["maxValue"], c.get("interval")) or 0 for c in pay), default=0) or None,
                   posted_at=parse_datetime(j.get("publishedAt") or ""))


def demo(client, board):
    r = _get(client, f"{settings.DEMO_SITE}/jobs.json")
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


def read_short(client, source, board):
    """A board's jobs, with the long texts left out where the job system allows it. `text_of` fetches them."""
    if source == "greenhouse":
        return greenhouse(client, board, short=True)
    return demo(client, board) if source == "demo" else SOURCES[source](client, board)


def free_memory():
    """Hand memory back after a step that read a lot. Python keeps it otherwise, and small servers have little."""
    gc.collect()
    try:
        ctypes.CDLL("libc.so.6").malloc_trim(0)
    except (OSError, AttributeError):  # not Linux with glibc
        pass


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
        if row.get("dropped") or keep and ext not in old and not keep(row):
            continue
        vals = {k: row[k] for k in FIELDS if k in row}
        if "description" in vals:
            vals["description"] = text_of(row)
        vals["country"] = (vals.get("country") or country_of(vals["location"])).upper()
        vals["remote"] = bool(vals.get("remote")) or "remote" in vals["location"].lower()
        if company:
            vals["company"] = company
        for k, v in vals.items():
            if isinstance(v, str):
                vals[k] = v.replace("\x00", "")[:Job._meta.get_field(k).max_length]
        _, made = Job.objects.update_or_create(source=source, board=board, external_id=ext, defaults=vals, create_defaults=vals | {"found_via": via})
        new += made
    if rows:  # an empty reply may be a hiccup, so do not close everything over it
        gone = Job.objects.filter(source=source, board=board).exclude(external_id__in=seen).exclude(status=Job.Status.CLOSED)
        Application.objects.filter(job__in=gone, status__in=["queued", "ready", "approved", "needs_you"]).update(
            status="failed", block_kind="closed", block_reason="The employer closed this posting.")
        gone.update(status=Job.Status.CLOSED, skip_reason="Posting closed")
    return new


def _as_job(r):
    return Job(company=r["company"], title=r["title"], location=r["location"], salary=r.get("salary", ""), salary_max=r.get("salary_max"),
               remote=bool(r.get("remote")) or "remote" in r["location"].lower())


def read_board(client, line, cfg, known=frozenset()):
    """One company's open jobs. Those that miss the user's roles, places or pay keep only their id, so many boards fit in memory."""
    source, board = parse_board(line)
    is_known = lambda r: (source, board, str(r["external_id"])) in known

    def keep(rows):
        """Goes through the jobs one at a time and lets go of the long texts of those that are dropped."""
        for r in rows:
            if reason := basic_filter(_as_job(r), cfg):
                unread = reason == OTHER_ROLE and not titles.verdict(r["title"], cfg)
                yield {"external_id": r["external_id"], "dropped": True} | ({"unread": r["title"]} if unread else {})
            elif is_known(r):
                yield {k: v for k, v in r.items() if k != "description"}  # its text is saved already
            else:
                try:
                    yield {**r, "description": text_of(r)}
                except httpx.HTTPError:  # its text did not load; try again next time
                    yield {"external_id": r["external_id"], "dropped": True}

    rows = read_short(client, source, board)
    if source == "greenhouse":
        rows = list(rows)
        if len(rows) < 1500 and sum(not is_known(r) and not basic_filter(_as_job(r), cfg) for r in rows) > 5:
            with LONG_LIST:
                return source, board, list(keep(greenhouse(client, board)))  # one longer list instead of a request for each job
    out = list(keep(rows))
    return source, board, out


def read_boards(client, lines, cfg, known=frozenset()):
    """A few at a time, to stay within a small server's memory, handing over each board as soon as it is read."""
    def go(line):
        try:
            return line, read_board(client, line, cfg, known), ""
        except (ValueError, KeyError, TypeError, httpx.HTTPError) as e:
            return line, None, str(e)

    with ThreadPoolExecutor(READERS) as pool:
        waiting = deque()
        for line in lines:
            waiting.append(pool.submit(go, line))
            if len(waiting) >= READERS * 2:
                yield waiting.popleft().result()
        while waiting:
            yield waiting.popleft().result()


def all_boards(cfg):
    """The user's own boards, then the built-in list and the companies found since."""
    lines = cfg.lines(cfg.boards)
    if cfg.all_companies:
        lines += ALL_BOARDS
        lines += Board.objects.filter(live=True).values_list("line", flat=True)
        lines += [f"{s}:{b}" for s, b in CompanyBoard.objects.exclude(source="").values_list("source", "board")]
    return list({x.lower(): x for x in reversed(lines)}.values())[::-1]


def _sweep(client, boards, cfg, problems, related=False):
    """Read these boards and save the matching jobs. Returns {title the AI has not read: boards that have it}."""
    known, own, unread = set(Job.objects.values_list("source", "board", "external_id")), set(cfg.lines(cfg.boards)), {}
    busy = {k[:2] for k in known}
    with activity.doing("search", f"0 of {len(boards):,} companies") as row:
        seen = match = new = quiet = shown = 0
        for n, (line, got, why) in enumerate(read_boards(client, boards, cfg, known), 1):
            if got:
                source, board, rows = got
                hits = sum("dropped" not in r for r in rows)
                seen, match = seen + len(rows), match + hits
                for r in rows:
                    if "unread" in r:
                        unread.setdefault(r["unread"], set()).add(line)
                if hits or (source, board) in busy:
                    try:
                        with transaction.atomic():
                            new += save_rows(source, board, rows)
                    except DatabaseError as e:  # one odd board must not stop the rest
                        log.warning("Could not save %s: %s", line, e)
                        quiet += 1
            elif line in own:
                problems.append(f"{line}: {why}")
            else:
                log.warning("%s did not answer: %s", line, why)
                quiet += 1
            row.text = (f"{n:,} of {len(boards):,} companies with related roles: {new:,} new" if related else
                        f"{n:,} of {len(boards):,} companies: {seen:,} open jobs, {match:,} match your roles and places, {new:,} new")
            if time.monotonic() - shown > 1:
                activity.show(row)
                shown = time.monotonic()
        row.text += f". {quiet} companies did not answer" if quiet else ""
        if len(problems) + quiet == len(boards):
            row.state = "failed"
    free_memory()
    return unread


def discover():
    """Refresh every board and job site. Returns (new job count, problems)."""
    from . import companies, leads
    activity.purge()
    cfg, before = Config.load(), Job.objects.count()
    with httpx.Client(timeout=60, headers={"User-Agent": "job-agent-poc"}) as client:
        problems = companies.refresh(client, cfg)
        titles.table(cfg)  # loaded here, before the readers' threads start
        if boards := all_boards(cfg):
            dead = []
            unread = _sweep(client, boards, cfg, dead)
            problems += dead + titles.judge(unread, cfg)
            # The boards that turned out to have related roles are read once more, now to keep those jobs.
            again = {line for title, lines in unread.items() if titles.verdict(title, cfg) == "yes" for line in lines}
            if again:
                _sweep(client, [x for x in boards if x in again], cfg, [], related=True)
            again = [j.pk for j in Job.objects.filter(status=Job.Status.SKIPPED, skip_reason=OTHER_ROLE, fit_score=None).only("title")
                     if titles.verdict(j.title, cfg) == "yes"]
            Job.objects.filter(pk__in=again).update(status=Job.Status.NEW, skip_reason="")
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
    places = cfg.lines(cfg.locations)
    if places and not has(places, loc) and not (cfg.remote_ok and job.remote):
        return "Location does not match"
    if cfg.min_salary and job.salary_max and job.salary_max < cfg.min_salary:
        return f"Top salary is below your minimum ({job.salary})"
    # Last, so that only titles that pass everything else are read by the AI.
    if cfg.lines(cfg.target_titles) and not titles.exact(title, cfg) and titles.verdict(title, cfg) != "yes":
        return OTHER_ROLE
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
