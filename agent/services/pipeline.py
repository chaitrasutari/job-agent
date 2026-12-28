"""Moves one application through the steps, and guards the one step that cannot be undone."""
import logging
import threading
import time
from collections import defaultdict
from contextlib import contextmanager
from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.db.models import F, Q
from django.utils import timezone

from agent.models import Application, Config, Fact, Job, Sponsor, StepLog

from . import activity
from . import answers as qa
from . import browser as web
from . import documents, sponsorship, titles, writing
from .feeds import discover, hard_filter, place_ok
from .llm import AIError, AIUnavailable

log = logging.getLogger(__name__)
S = Application.Status
DRY_RUN_BATCH = 30
BROKEN = ("site", "network", "form", "error", "unclear", "crash")
STALE = timedelta(minutes=20)
CHANGED = "Your details or saved answers changed after this was prepared"


@contextmanager
def step(app, name):
    """Log a step with its duration, whether it works or not."""
    app.step = name
    app.save(update_fields=["step", "updated_at"])
    row, start = StepLog(application=app, step=name), time.monotonic()
    with activity.doing(name, application=app) as line:
        try:
            yield row
        except Exception as e:
            row.ok, row.detail = False, row.detail or str(e)
            raise
        finally:
            row.seconds = round(time.monotonic() - start, 1)
            row.save()
            line.text = row.detail
            if not row.ok:
                line.state = "stopped"


def set_status(app, status, kind="", reason="", pending=None):
    app.status, app.block_kind, app.block_reason = status, kind, reason
    app.pending = pending or []
    app.claimed_at = None
    app.save()


# ---- finding and scoring -------------------------------------------------

def filter_new(cfg):
    """Skip new jobs that miss the user's filters. Returns the ones kept, target roles first, then newest."""
    kept, results, fresh = [], defaultdict(list), Job.objects.filter(status=Job.Status.NEW).order_by("-posted_at", "-id")
    if n := fresh.count():
        # Read once, and jobs with the same result are saved together: a query or two per job is slow on a small server.
        cfg.known_sponsors = {(k, c): note for k, c, note in Sponsor.objects.values_list("key", "country", "note")}
        with activity.doing("filter") as line:
            for job in fresh.iterator(chunk_size=200):
                if reason := hard_filter(job, cfg):
                    job.status, job.skip_reason = Job.Status.SKIPPED, reason[:300]
                else:
                    kept.append(job)
                results[job.status, job.skip_reason, job.sponsorship, job.sponsorship_note].append(job.pk)
            with transaction.atomic():
                for (status, reason, sponsors, note), pks in results.items():
                    Job.objects.filter(pk__in=pks).update(status=status, skip_reason=reason, sponsorship=sponsors, sponsorship_note=note)
            del cfg.known_sponsors
            line.text = f"{n:,} checked, {len(kept):,} kept"
    # Scoring costs more than searching, so titles the user wrote go before related ones.
    return sorted(kept, key=lambda j: not titles.exact(j.title, cfg))


finding = threading.Lock()


def find_jobs():
    """Search, filter, score and queue. No application is prepared or sent here. Returns False if a search is already running."""
    if not finding.acquire(blocking=False):
        return False
    try:
        _, _, problems = search_and_score()
        queue_matches()
        Config.objects.filter(pk=1).update(notice="\n".join(problems)[:2000])
    except Exception as e:
        log.exception("The search stopped")
        Config.objects.filter(pk=1).update(notice=f"The search stopped: {e}"[:2000])
    finally:
        finding.release()
    return True


def search_and_score():
    new, problems = discover()
    cfg = Config.load()
    kept, facts = filter_new(cfg), writing.confirmed_facts()
    if not facts:
        activity.note("score", "Not scored: confirm your resume facts in Settings first", state="stopped")
        return new, 0, problems + ["Confirm your resume facts before jobs can be scored."]
    scored = good = 0
    for job in kept:
        if scored >= cfg.score_batch:
            break
        try:
            good += writing.score_job(job, facts) >= cfg.min_score
        except AIUnavailable:
            raise
        except AIError as e:
            log.warning("Could not score %s: %s", job, e)
            continue
        scored += 1
    if kept:
        left = len(kept) - scored
        activity.note("score", f"{scored} scored, {good} good matches" + (f". {left:,} wait for the next search" if left else ""))
    return new, scored, problems


def queue_matches():
    """Queue the best matches: one day's worth when live, a full review batch in dry run."""
    cfg = Config.load()
    # The sponsorship and location settings may have changed since these were scored.
    for j in Job.objects.filter(status=Job.Status.MATCHED, application__isnull=True):
        if reason := sponsorship.block(j, cfg) or ("" if place_ok(j, cfg) else "Location does not match"):
            j.status, j.skip_reason = Job.Status.SKIPPED, reason
        j.save(update_fields=["status", "skip_reason", "sponsorship", "sponsorship_note"])
    room = (cfg.daily_limit if cfg.live_mode else DRY_RUN_BATCH) - Application.objects.filter(status__in=[S.QUEUED, S.WORKING, S.READY, S.APPROVED]).count()
    jobs = Job.objects.filter(status=Job.Status.MATCHED, application__isnull=True).order_by("-fit_score")[:max(room, 0)]
    for j in jobs:
        Application.objects.get_or_create(job=j)
        activity.note("queue", f"Added, fit {j.fit_score}", job=j)
    return len(jobs)


# ---- preparing (steps 3 to 6: nothing is sent) ---------------------------

def prepare(app, browser):
    try:
        _prepare(app, browser)
    except web.Blocked as b:
        if b.kind == "closed":
            Job.objects.filter(pk=app.job_id).update(status=Job.Status.CLOSED, skip_reason=b.reason)
        set_status(app, S.FAILED if b.kind in ("closed", "network", "site", "offsite") else S.NEEDS_YOU, b.kind, b.reason, app.pending)
    except AIUnavailable:
        set_status(app, S.QUEUED)
        raise
    except AIError as e:
        set_status(app, S.FAILED, "ai", str(e))


def _prepare(app, browser):
    app.block_reason, app.pending = "", []
    app.answers_rev = Config.load().answers_rev
    with step(app, "check_form") as row:
        page = web.open_form(browser, app.job)
        try:
            fields = web.scan(page)
            captcha = web.challenge(page)
            app.questions = web.public(fields)
            found, pending, open_qs = qa.resolve(app, app.questions)
            row.detail = f"{len(fields)} questions, {len(open_qs)} to write, {len(pending)} for you"
            if pending:
                app.answers = found
                app.pending = pending
                raise web.Blocked("question", "This form asks something only you can answer.")
            if captcha and not app.user_answers.get("__anyway__"):
                raise web.Blocked("captcha", "The form shows a CAPTCHA, so you would need to send this one yourself.")
        finally:
            page.context.close()

    written = app.resume.get("answers", {}) if app.resume else {}
    if not (app.resume and app.fact_check.get("ok") and all(q["key"] in written for q in open_qs)):
        current = {}

        def on_step(name):
            now = time.monotonic()
            if current:
                StepLog.objects.create(application=app, step=current["name"], seconds=round(now - current["t"], 1))
            current.update(name=name, t=now)
            app.step = name
            app.save(update_fields=["step", "updated_at"])

        ok = writing.write_documents(app, open_qs, on_step)
        n = len(app.fact_check["problems"])
        StepLog.objects.create(application=app, step="fact_check", ok=ok, detail=(
            f"{app.fact_check['checked']} lines checked" + ("" if ok else f", {n} problems left after one rewrite")))
        if not ok:
            raise web.Blocked("facts", "The fact check still finds claims your facts do not support.")
    for q in open_qs:
        lines = app.resume["answers"].get(q["key"])
        if not lines:
            app.pending = [{**q, "why": "The AI did not produce an answer."}]
            raise web.Blocked("question", "This form asks something only you can answer.")
        found[q["key"]] = {"value": " ".join(x["text"] for x in lines), "source": "Written by AI, fact checked"}
    app.answers = found
    app.save()

    with step(app, "make_documents"):
        documents.make_pdfs(browser, app)
    if captcha:
        raise web.Blocked("captcha", "Your documents are ready. The form shows a CAPTCHA, so please send this one yourself.")
    with step(app, "fill_form") as row:
        page = _fill(app, browser, row)
        page.context.close()
    cfg = Config.load()
    set_status(app, S.APPROVED if cfg.live_mode and not cfg.require_approval else S.READY)


def _fill(app, browser, row, final=False):
    """Fill the live form from saved answers. The caller closes the page."""
    page = web.open_form(browser, app.job)
    try:
        fields = web.scan(page)
        missing = [q for q in web.public(fields) if q["required"] and q["key"] not in app.answers]
        if missing:
            app.pending = [{**q, "why": "This question is new since the form was checked."} for q in missing]
            raise web.Blocked("question", "The form changed and has a new required question.")
        failed = web.fill(page, fields, app.answers, {"resume": app.resume_file, "letter": app.letter_file}, app.cover_letter)
        app.screenshot = row.screenshot = documents.shot(page, app, "before-submit" if final else "filled")
        app.save()
        required = {f["label"] for f in fields if f["required"]}
        bad = [x for x in failed if any(x.startswith(r) for r in required)]
        row.detail = f"{len(app.answers) - len(failed)} of {len(app.answers)} fields filled" + (f". Not filled: {', '.join(failed)}" if failed else "")
        if bad:
            raise web.Blocked("form", "Could not fill: " + ", ".join(bad))
        if web.challenge(page):
            raise web.Blocked("captcha", "A CAPTCHA appeared while filling the form.")
        return page
    except BaseException:
        page.context.close()
        raise


# ---- submitting ----------------------------------------------------------

def sent_today():
    start = timezone.localtime().replace(hour=0, minute=0, second=0, microsecond=0)
    return Application.objects.filter(intent_at__gte=start).count()


def cooldown_clash(app):
    cfg = Config.load()
    since = timezone.now() - timedelta(days=cfg.cooldown_days)
    return (Application.objects.filter(job__company__iexact=app.job.company)
            .filter(Q(intent_at__gte=since) | Q(submitted_at__gte=since)).exclude(pk=app.pk).first())


def why_not_send(app):
    """Every reason this must not be sent right now, or ''."""
    cfg = Config.load()
    if not cfg.live_mode:
        return "Dry-run mode is on"
    if cfg.paused:
        return "The agent is paused"
    if app.intent_at:
        return "Submit was already pressed for this job"
    if app.answers_rev != cfg.answers_rev:
        return CHANGED
    if reason := sponsorship.block(app.job, cfg):
        return f"{reason}. You can change this under Job filters in Settings"
    if not app.fact_check.get("ok"):
        return "The fact check has not passed"
    if sent_today() >= cfg.daily_limit:
        return f"Daily limit of {cfg.daily_limit} reached"
    if other := cooldown_clash(app):
        return f"You applied to {other.job.company} less than {cfg.cooldown_days} days ago"
    return ""


def _claim_submit(app):
    """Record the intent before the click. Only one caller can ever win, even after a crash."""
    with transaction.atomic():
        # Lock the settings row so two workers cannot both pass the daily limit.
        Config.objects.select_for_update().get(pk=1)
        if reason := why_not_send(app):
            raise web.Blocked("limit", reason)
        won = Application.objects.filter(pk=app.pk, intent_at__isnull=True, status=S.WORKING).update(
            intent_at=timezone.now(), status=S.SUBMITTING)
    if not won:
        raise web.Blocked("limit", "Submit was already pressed for this job")
    app.refresh_from_db()


def submit(app, browser):
    if reason := why_not_send(app):
        if reason == CHANGED:
            return set_status(app, S.QUEUED)
        hold = reason.startswith(("Daily limit", "Dry-run", "The agent is paused"))
        return set_status(app, S.APPROVED if hold else S.READY, "limit", reason)
    try:
        with step(app, "submit") as row:
            page = _fill(app, browser, row, final=True)
            try:
                outcome, text = web.press_submit(page, lambda: _claim_submit(app))
                row.detail, row.ok = text, outcome == "confirmed"
                row.screenshot = app.screenshot = documents.shot(page, app, "after-submit")
            finally:
                page.context.close()
    except web.Blocked as b:
        app.refresh_from_db()
        if app.intent_at:
            return set_status(app, S.UNCONFIRMED, b.kind, b.reason)
        if b.kind == "limit":
            if b.reason == CHANGED:
                return set_status(app, S.QUEUED)
            return set_status(app, S.READY, "limit", b.reason)
        return set_status(app, S.FAILED if b.kind in ("closed", "network", "site", "offsite") else S.NEEDS_YOU, b.kind, b.reason, app.pending)
    except Exception as e:
        # After the click, any failure means "maybe sent". Never send again.
        app.refresh_from_db()
        if not app.intent_at:
            raise
        log.exception("Lost track of application %s after Submit", app.pk)
        return set_status(app, S.UNCONFIRMED, "crash", f"The browser failed after Submit was pressed: {e}")
    app.confirmation = text
    if outcome == "confirmed":
        app.submitted_at = timezone.now()
        set_status(app, S.CONFIRMED)
    elif outcome in ("captcha", "invalid"):
        set_status(app, S.NEEDS_YOU, "captcha" if outcome == "captcha" else "form", text + " Please check and finish it yourself.")
    else:
        set_status(app, S.UNCONFIRMED, "unclear", text)


# ---- worker --------------------------------------------------------------

def recover():
    """After a crash: work that never reached Submit starts again; anything past it is never resent."""
    old = Application.objects.filter(claimed_at__lt=timezone.now() - STALE)
    old.filter(status=S.SUBMITTING).update(status=S.UNCONFIRMED, block_kind="crash", claimed_at=None,
                                           block_reason="The agent stopped right after pressing Submit. Check your email for a confirmation.")
    old.filter(status=S.WORKING, intent_at__isnull=True).update(status=S.QUEUED, claimed_at=None)


def stopped_sources():
    """Job systems whose last three applications in a day all broke: stop until the user looks."""
    out = []
    for source in Job.objects.filter(application__isnull=False).order_by().values_list("source", flat=True).distinct():
        last = (Application.objects.filter(job__source=source, updated_at__gte=timezone.now() - timedelta(days=1))
                .exclude(status__in=[S.QUEUED, S.WORKING, S.SUBMITTING, S.DECLINED]).exclude(block_kind="closed")
                .order_by("-updated_at").values_list("block_kind", flat=True)[:3])
        if len(last) == 3 and all(k in BROKEN for k in last):
            out.append(source)
    return out


def claim():
    cfg = Config.load()
    stopped = stopped_sources()
    if stopped:
        Config.objects.filter(pk=1).update(notice=(
            f"Stopped using {', '.join(stopped)}: the last three applications there failed. Check them, then choose Try again on one."))
    ready_to_send = cfg.live_mode and sent_today() < cfg.daily_limit
    with transaction.atomic():
        q = Q(status=S.QUEUED) | (Q(status=S.APPROVED, intent_at__isnull=True) if ready_to_send else Q(pk__in=[]))
        app = Application.objects.select_for_update(skip_locked=True, of=("self",)).filter(q).exclude(job__source__in=stopped).order_by("status", "created_at").first()
        if not app:
            return None, None
        was, app.status, app.claimed_at = app.status, S.WORKING, timezone.now()
        app.save()
        return app, was


def work_once():
    """Do one unit of work. Returns False when there was nothing to do."""
    recover()
    app, was = claim()
    if not app:
        return False
    activity.note("pick", "Approved, sending it" if was == S.APPROVED else "Preparing it", application=app)
    try:
        with web.session() as browser:
            submit(app, browser) if was == S.APPROVED else prepare(app, browser)
    except AIUnavailable:
        raise
    except Exception as e:
        log.exception("Application %s failed", app.pk)
        app.refresh_from_db()
        if app.intent_at:
            set_status(app, S.UNCONFIRMED, "crash", str(e)[:500])
        else:
            set_status(app, S.FAILED, "error", str(e)[:500])
    app.refresh_from_db()
    good = app.status in (S.READY, S.APPROVED, S.CONFIRMED)
    activity.note("submit" if app.intent_at else "review", app.get_status_display() + (f": {app.block_reason}" if app.block_reason else ""),
                  "done" if good else "failed" if app.status == S.FAILED else "stopped", application=app)
    return True


def answers_changed(facts=False):
    """Details, visa or saved answers were edited: prepare everything unsent again, so no old answer can go out."""
    Config.objects.filter(pk=Config.load().pk).update(answers_rev=F("answers_rev") + 1)
    unsent = Application.objects.filter(intent_at__isnull=True).filter(
        Q(status__in=[S.QUEUED, S.READY, S.APPROVED]) | Q(status=S.NEEDS_YOU, block_kind__in=["question", "facts"]))
    if facts:
        unsent.update(resume={}, fact_check={}, cover_letter="", gaps=[])
    unsent.update(status=S.QUEUED, block_kind="", block_reason="", pending=[])


def ready_to_run():
    """What is still missing before the agent can start."""
    from agent.models import Profile, VisaAnswer
    cfg, p, out = Config.load(), Profile.load(), []
    if not p.resume_text:
        out.append("Upload your master resume")
    elif not Fact.objects.filter(confirmed=True, kind="experience").exists():
        out.append("Confirm your resume facts")
    if not (p.full_name and p.email and p.phone):
        out.append("Fill in your name, email and phone")
    if not VisaAnswer.objects.exists():
        out.append("Answer the two visa questions")
    if not cfg.lines(cfg.target_titles):
        out.append("Add your target roles")
    if not (cfg.lines(cfg.boards) or cfg.all_companies or cfg.use_jobright or cfg.use_foorilla and settings.FOORILLA_API_KEY):
        out.append("Add company job boards or turn on Jobright")
    return out
