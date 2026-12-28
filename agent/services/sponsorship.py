"""Does this job sponsor visas? Plain rules and saved evidence, so checking costs nothing. No evidence means unknown."""
import re

from agent.models import Sponsor

from .places import countries_in

VISA = (r"visas?\b|h-?1-?b\b|h1-?b\b|immigration|work (authori[sz]ation|permit)s?|green card|employment|sponsorship|"
        r"candidates?|applicants?|relocat")
NEVER = re.compile(
    r"\b(not|cannot|can't|won't|don't|doesn't|isn't|aren't|unable|no|never|without|neither|nor)\b.{0,90}\bsponsor"
    r"|\bsponsor(ship|ing|ed)?\b.{0,60}\b(not|isn't|cannot|can't|unavailable|no longer)\b|\bsponsorship\s*[:?-]\s*(no|none)\b"
    r"|\bmust be (an? )?(us|united states) (citizen|person)|\b(us|united states) citizens? only|\b(us|united states) citizenship (is )?(required|needed)"
    r"|\bcitizenship\s*[:-]?\s*required", re.I)
SOFT = re.compile(r"\b(every|all|always|guarantee|some|certain|each)\b", re.I)
OFFERS = re.compile(
    r"\b(we|will|do|can|able to|offers?|offering|provides?|providing|happy to|willing to|open to|supports?|includ(es|ing)|eligible for)\b.{0,60}\bsponsor"
    r"|\bsponsor(ship|s)?\b.{0,40}\b(available|offered|provided|possible|supported|included)\b|\bsponsorship\s*[:?-]\s*(yes|available)\b"
    r"|\b(sponsor|sponsors|sponsoring) .{0,30}(visa|h-?1-?b|green card)", re.I)
# "Will you need sponsorship?" and "if you need sponsorship" ask; they do not offer.
ASKS = re.compile(r"\?\s*$|\b(if|whether|do you|will you|would you|are you)\b.{0,60}\b(need|require|requiring)", re.I)


def key(company):
    """'Acme, Inc.' and 'ACME' are the same company."""
    low = re.sub(r"[^\w\s&]", " ", (company or "").lower())
    low = re.sub(r"\b(inc|llc|ltd|limited|corp|corporation|co|company|gmbh|plc|lp|llp|ag|bv|the)\b", " ", low)
    return re.sub(r"[\W_]+", "", low)[:200]


def _sentences(text):
    text = re.sub(r"\bU\.\s?S\.(A\.)?", "US", (text or "").replace("’", "'"))
    return [s.strip() for s in re.split(r"(?<=[.!?;])\s+|\n+", text) if s.strip()]


def read_post(text):
    """-> ('yes' | 'no' | '', the sentence that says so)"""
    if not re.search("sponsor|citizen|person", text or "", re.I):  # most posts, and the check below is slow
        return "", ""
    yes = no = ""
    for s in _sentences(text):
        if NEVER.search(s) and (re.search(VISA, s, re.I) or "citizen" in s.lower()):
            if not (yes and SOFT.search(s)):  # "We do sponsor visas. We cannot do it for every role."
                no = no or s
        elif re.search(r"\bsponsor", s, re.I) and re.search(r"visa|h-?1-?b|immigration|work permit|green card|sponsorship", s, re.I) and not ASKS.search(s):
            short = len(s.split()) <= 6 and re.search(r"visa sponsorship|h-?1-?b sponsorship", s, re.I)  # a benefits bullet
            if short or OFFERS.search(s):
                yes = yes or s
    return ("no", no) if no else ("yes", yes) if yes else ("", "")


def assess(job, cfg):
    """-> (status, note). The post itself beats what the company did before."""
    said, line = read_post(job.description)
    if said:
        return said, f"The post says: {line}"[:300]
    k = key(job.company)
    if k and k in {key(x) for x in cfg.lines(cfg.sponsor_companies)}:
        return "likely", "On your list of companies that sponsor"
    # A job open in several countries counts when the company sponsors in one of them.
    where = {job.country} if job.country else countries_in(job.location)
    if not (k and where):
        return "", ""
    if known := getattr(cfg, "known_sponsors", None):
        note = next((known[k, c] for c in sorted(where) if (k, c) in known), "")
    else:
        note = Sponsor.objects.filter(key=k, country__in=where).order_by("country").values_list("note", flat=True).first()
    return ("likely", note) if note else ("", "")


def block(job, cfg):
    """Why the sponsorship filter drops this job, or ''. Records what was found on the job."""
    job.sponsorship, job.sponsorship_note = assess(job, cfg)
    if cfg.sponsor_filter == "any" or job.sponsorship == "yes":
        return ""
    if job.sponsorship == "no":
        return "The post says no visa sponsorship"
    if job.sponsorship == "likely" and cfg.sponsor_filter == "history":
        return ""
    return "No sign of visa sponsorship"


def remember(rows):
    """rows: (company, country, note, date). Newest evidence wins."""
    best = {}
    for company, country, note, day in rows:
        if (k := key(company)) and country:
            old = best.get((k, country))
            if not old or (day and (not old.seen_at or day > old.seen_at)):
                best[k, country] = Sponsor(key=k, country=country, note=note, seen_at=day)
    Sponsor.objects.bulk_create(best.values(), update_conflicts=True, unique_fields=["key", "country"],
                                update_fields=["note", "seen_at"])
    return len(best)
