"""The live log: one line per thing the agent does, and where it is in the flow right now.

Lines hold resume and job text, so they are deleted after KEEP. Logging never stops the agent's work."""
import logging
import time
from contextlib import contextmanager
from datetime import timedelta

from django.conf import settings
from django.db.models.functions import Length
from django.utils import timezone

from pydantic_core import from_json

from agent.models import Activity, Application, Config, Job

log = logging.getLogger(__name__)
S = Application.Status
KEEP = timedelta(days=30)
STALE = timedelta(minutes=20)
is_worker = False  # set by the worker, so long steps also count as a sign of life

# The whole flow in order: key, name, what it does, and how it reads while running.
FLOW = [
    ("Find jobs", [
        ("companies", "companies", "Once a week, looks for companies missing from the list", "Looking for new companies"),
        ("search", "search", "Looks for new posts on your job boards and lists", "Searching for jobs"),
        ("titles", "read titles", "AI picks out related job titles and keeps the ones that fit you best", "Reading job titles"),
        ("filter", "filter", "Drops jobs that miss your roles, places or visa rule", "Filtering jobs"),
        ("score", "score", "AI rates how well each job fits you, 0 to 100", "Scoring the fit"),
        ("queue", "queue", "Good matches join the queue, best fit first", "Adding jobs to the queue"),
    ]),
    ("Prepare one job", [
        ("pick", "pick", "Takes the next job from the queue", "Picking the next job"),
        ("check_form", "read form", "Opens the application and reads its questions", "Reading the application form"),
        ("write_resume", "resume", "AI writes a resume for this job from your facts", "Writing the resume"),
        ("write_letter", "letter", "AI writes the cover letter and open answers", "Writing the cover letter"),
        ("fact_check", "fact check", "Checks every line against your confirmed facts", "Checking the facts"),
        ("make_documents", "make PDFs", "Turns the resume and letter into files", "Making the PDFs"),
        ("fill_form", "fill form", "Fills in the form without sending it", "Filling in the application"),
    ]),
    ("You decide", [("review", "review", "You read it and approve or decline", "Waiting for your review")]),
    ("Send", [("submit", "submit", "Fills the form again, presses Submit once, waits for a confirmation", "Sending the application")]),
]
STAGES = {key: {"group": g, "name": name, "doing": doing} for g, rows in FLOW for key, name, _, doing in rows}
STAGES["read_resume"] = {"group": "", "name": "read resume", "doing": "Reading your resume"}
AI_STAGE = {"titles": "titles", "best_titles": "titles", "score": "score", "resume": "write_resume", "letter": "write_letter", "match": "check_form", "parse_resume": "read_resume"}


def _save(row):
    try:
        for k in ("text", "sent", "got", "thinking"):
            setattr(row, k, getattr(row, k).replace("\x00", ""))
        row.save()
        if is_worker:
            Config.objects.filter(pk=1).update(heartbeat=timezone.now())
    except Exception:
        log.exception("Could not write to the activity log")


@contextmanager
def doing(stage, text="", job=None, application=None, sent=""):
    """A line that shows as running until the block ends. Set row.text to say how it went."""
    start = time.monotonic()
    row = Activity(stage=stage, text=text, sent=sent, job=job or (application.job if application else None), application=application)
    _save(row)
    try:
        yield row
    except BaseException as e:
        # Blocked errors carry a kind: an expected stop, not a fault.
        row.state, row.text = "stopped" if getattr(e, "kind", "") else "failed", row.text or str(e)
        raise
    else:
        if row.state == "running":
            row.state = "done"
    finally:
        row.seconds = round(time.monotonic() - start, 1)
        _save(row)


def show(row):
    """Put progress, or a half-written AI answer, on the page."""
    try:
        Activity.objects.filter(pk=row.pk).update(seen_at=timezone.now(), text=row.text, cost=row.cost, sent=row.sent.replace("\x00", ""), thinking=row.thinking.replace("\x00", ""), got=row.got.replace("\x00", ""))
        if is_worker:
            Config.objects.filter(pk=1).update(heartbeat=timezone.now())
    except Exception:
        log.exception("Could not write to the activity log")


def note(stage, text, state="done", job=None, application=None):
    _save(Activity(stage=stage, text=text, state=state, job=job or (application.job if application else None), application=application))


def interrupted():
    """The worker just started, so nothing it was doing before is still running."""
    Activity.objects.filter(state="running").exclude(stage="read_resume").update(state="failed", text="Interrupted: the agent restarted")


def purge():
    Activity.objects.filter(created_at__lt=timezone.now() - KEEP).delete()


def now():
    """What is happening right now: stage, job and start time, or None."""
    recent = timezone.now() - STALE
    running = list(Activity.objects.filter(state="running", seen_at__gte=recent).select_related("job").order_by("-id")[:20])
    row = next((r for r in running if r.stage != "read_resume"), None)
    if not row:  # between two steps of the same job
        app = Application.objects.filter(status__in=[S.WORKING, S.SUBMITTING], claimed_at__gte=recent).order_by("-claimed_at").first()
        row = app and app.activity.select_related("job").order_by("-id").first() or next(iter(running), None)
    if not row:
        return None
    return {**STAGES.get(row.stage, STAGES["pick"]), "stage": row.stage, "job": row.job, "text": row.text, "since": row.created_at}


def idle(cfg, alive, missing):
    """Why nothing is happening."""
    if not settings.AGENT_HERE:
        return "Idle. Find jobs now runs every step under Find jobs. The steps after that need the agent, which is off on this server."
    if missing:
        return "Waiting for setup: " + ", ".join(m[0].lower() + m[1:] for m in missing) + "."
    if cfg.paused:
        return "Paused. Press Start above to begin."
    if not alive:
        return "The worker is not running."
    if not cfg.last_search:
        return "Idle. The first search starts in a few seconds."
    return f"Idle. The next search is at {timezone.localtime(cfg.last_search + timedelta(hours=cfg.search_hours)):%H:%M}."


def flow(current):
    """The flow with each stage marked done, now or blank. Marks cover the current group only."""
    count = lambda *s: Application.objects.filter(status__in=s).count()
    kept = 0 if current and current["stage"] in ("companies", "search", "titles", "filter") else Job.objects.filter(status__in=["new", "matched"]).count()
    waiting = {"filter": (kept, "kept", ""), "queue": (count(S.QUEUED), "in queue", ""), "review": (count(S.READY), "for you", "warn"),
               "submit": (count(S.APPROVED), "approved", "")}
    out = []
    for group, rows in FLOW:
        keys = [r[0] for r in rows]
        at = keys.index(current["stage"]) if current and current["stage"] in keys else -1
        out.append({"name": group, "rows": [
            {"key": k, "name": name, "about": about, "mark": "now" if i == at else "done" if i < at else "",
             "n": waiting.get(k)} for i, (k, name, about, _) in enumerate(rows)]})
    return out


# ---- the AI chat ---------------------------------------------------------

ASKED = {"titles": "Which of these job titles fit my roles and background?", "companies": "Search the web for companies hiring for my roles.",
         "score": "How well does this job fit my facts?", "write_resume": "Write a resume for this job, using only my facts.",
         "write_letter": "Write the cover letter and answer the form's open questions.",
         "check_form": "Which of my saved answers do these questions ask for?", "read_resume": "Read this resume and list its facts."}
IDS = ("numbers", "fact_ids", "skill_ids", "experience_id")


def chat():
    """The latest AI conversations, oldest first, with a half-written answer shown as far as it got."""
    rows = list(Activity.objects.exclude(sent="").annotate(size=Length("sent")).defer("sent").select_related("job", "call")[:8])[::-1]
    fresh = timezone.now() - STALE
    for r in rows:
        r.what, r.asked = STAGES.get(r.stage, {"name": r.stage}), ASKED.get(r.stage, "")
        r.answer, r.live = readable(r.got), r.state == "running" and r.seen_at > fresh
    return rows


def readable(text):
    """The AI answers in JSON. Turn it, finished or not, into plain lines."""
    try:
        data = from_json(text, allow_partial="trailing-strings")
    except ValueError:
        return text
    return "\n".join(_lines(data)) if isinstance(data, dict) else text


def _lines(d):
    out = []
    for key, v in d.items():
        name = key.replace("_", " ")
        if key in IDS or v in ("", [], {}, None):
            continue
        if isinstance(v, dict):
            v = [v]
        if not isinstance(v, list):
            out.append(f"{name}: {v}")
            continue
        out.append(f"{name}:")
        for x in v:
            if not isinstance(x, dict):
                out.append(f"  - {x}")
            elif "text" in x:
                out.append(f"  - {x['text']}" + (f" ({x['kind']})" if x.get("kind") else ""))
            else:
                out += [f"  {y}" for y in _lines(x)]
    return out
