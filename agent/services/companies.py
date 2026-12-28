"""Finds companies missing from the built-in list, once a week.

First the public job lists on GitHub, which are free; then a few web searches by the cheapest model. Whatever is
found counts only if the company's own board answers and has open jobs."""
import logging
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import httpx
from django.utils import timezone

from agent.models import Activity, Board, CompanyBoard, Config

from . import activity, feeds, titles
from .llm import AIError, search_web

log = logging.getLogger(__name__)
EVERY = timedelta(days=7)
SEARCHES = 5     # one web search costs a cent
LOOKUPS = 300    # new names checked per run, to go easy on the job systems
LISTS = [f"https://raw.githubusercontent.com/{x}/dev/.github/scripts/listings.json" for x in
         ("SimplifyJobs/New-Grad-Positions", "SimplifyJobs/Summer2027-Internships", "vanshb03/New-Grad-2027", "vanshb03/Summer2027-Internships")]
SITES = ["jobs.ashbyhq.com", "jobs.lever.co", "boards.greenhouse.io", "job-boards.greenhouse.io"]
LINK = re.compile(r"https?://(?:(?:job-)?boards\.greenhouse\.io|jobs\.lever\.co|jobs\.ashbyhq\.com)/[^\s\"'<>\\]+")

PROMPT = f"""You find companies that are hiring, by searching the web. Search only these job sites: {', '.join(SITES)}. \
Make {SEARCHES} searches, each different: vary the role wording, the industry and the place, so that each brings companies \
the others did not. Prefer smaller and less known companies. Do not repeat the earlier searches you are shown. The links are \
collected from the results by code, so do not list or describe them. When the searches are done, reply only: done"""


def boards_in(text):
    out = []
    for url in LINK.findall(text):
        try:
            source, board = feeds.parse_board(url)
        except ValueError:
            continue
        if board != "embed":
            out.append(f"{source}:{board}")
    return out


def from_lists(client):
    """The lists are large, so they are read a piece at a time."""
    found, problems = {}, []
    for url in LISTS:
        try:
            with client.stream("GET", url) as r:
                r.raise_for_status()
                tail = ""
                for piece in r.iter_text(1 << 18):
                    text = tail + piece
                    cut = text.rfind('"') + 1  # never in the middle of a link
                    found.update(dict.fromkeys(boards_in(text[:cut])))
                    tail = text[cut:]
                found.update(dict.fromkeys(boards_in(tail)))
        except httpx.HTTPError as e:
            problems.append(f"Company list {url.split('/')[3]}/{url.split('/')[4]}: {e}")
    return list(found), problems


def from_web(cfg, line):
    if titles.left_today(cfg) <= 0:
        return []
    before = "\n".join(Activity.objects.filter(stage="companies").exclude(got="").values_list("got", flat=True)[:4])
    user = (f"Roles:\n{cfg.target_titles or 'any'}\n\nPlaces:\n{cfg.locations or 'anywhere'}"
            f"\n\nEarlier searches:\n{before or 'none'}")
    return boards_in("\n".join(search_web("companies", PROMPT, user, line, model=titles.MODEL, searches=SEARCHES, sites=SITES)))


def add(client, lines, via):
    """Check each new name against its job system. Dead ones are remembered too, so they are not asked again."""
    known = {x.lower() for x in (*feeds.ALL_BOARDS, *Board.objects.values_list("line", flat=True),
                                 *(f"{s}:{b}" for s, b in CompanyBoard.objects.exclude(source="").values_list("source", "board")))}
    todo = list({x.lower(): x for x in lines if x.lower() not in known and len(x) <= 120}.values())[:LOOKUPS]

    def live(line):
        source, board = feeds.parse_board(line)
        try:
            return any(True for _ in feeds.read_short(client, source, board))
        except httpx.HTTPStatusError as e:
            return False if e.response.status_code == 404 else None
        except (httpx.HTTPError, ValueError, KeyError, TypeError):
            return None  # unclear, so try again next time

    with ThreadPoolExecutor(feeds.READERS) as pool:
        rows = [Board(line=x, live=ok, via=via) for x, ok in zip(todo, pool.map(live, todo)) if ok is not None]
    Board.objects.bulk_create(rows, ignore_conflicts=True)
    return sum(r.live for r in rows)


def refresh(client, cfg):
    if not (cfg.all_companies and cfg.find_companies):
        return []
    if cfg.companies_checked and cfg.companies_checked > timezone.now() - EVERY:
        activity.note("companies", f"Skipped: already done, next on {timezone.localtime(cfg.companies_checked + EVERY):%B %-d}")
        return []
    checked = timezone.now()
    with activity.doing("companies", "Reading public job lists") as line:
        found, problems = from_lists(client)
        listed = add(client, found, "GitHub lists")
        line.text = f"{listed} new from public job lists. Searching the web"
        activity.show(line)
        try:
            web = f"{add(client, from_web(cfg, line), 'web search')} from web search"
        except AIError as e:
            web, checked = "the web was not searched", checked - EVERY + timedelta(days=1)  # try again tomorrow
            problems.append(f"The web was not searched for new companies: {e}")
        line.text = f"{listed} new companies from public job lists, {web}"
    cfg.companies_checked = checked
    Config.objects.filter(pk=cfg.pk).update(companies_checked=checked)
    return problems
