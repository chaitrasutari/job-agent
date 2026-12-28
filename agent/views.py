import hashlib
import re
import threading
from datetime import timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path

from django.conf import settings as django_settings
from django.db import close_old_connections
from django.db.models import Count, F, Q, Sum
from django.db.models.functions import TruncDate
from django.http import FileResponse, Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from .models import Activity, AICall, Application, Config, Fact, Job, Profile, SavedAnswer, StepLog, VisaAnswer
from .services import activity, feeds, pipeline, profile_links, titles, writing
from .services.llm import MODEL_CHOICES, AIError, total_spend
from .services.places import NAMES
from .services.resume import import_resume

S = Application.Status


def no_password(request):
    return redirect("applied")


ZERO = Decimal(0)
WHY = {"question": "Question", "captcha": "CAPTCHA", "login": "Login", "facts": "Fact check", "form": "Form problem",
       "unclear": "No confirmation", "crash": "Interrupted", "limit": "On hold", "ai": "AI problem", "site": "Site problem",
       "network": "Page did not load", "offsite": "Own site", "closed": "Job closed", "error": "Error"}


def _apps(**f):
    return Application.objects.filter(**f).select_related("job").annotate(spent=Sum("ai_calls__cost"))


def _list_page(request, template, items, page, **extra):
    items = list(items)
    scoring = dict(AICall.objects.filter(application=None, job__in=[a.job_id for a in items]).values_list("job").annotate(c=Sum("cost")))
    for a in items:
        a.why = WHY.get(a.block_kind, "")
        a.spent = (a.spent or ZERO) + scoring.get(a.job_id, ZERO)
    wanted = request.GET.get("open", "")
    chosen = next((a for a in items if str(a.pk) == wanted), items[0] if items and page != "applied" else None)
    return render(request, template, {"items": items, "chosen": chosen, "page": page, **(_detail(chosen) if chosen else {}), **extra})


def applied(request):
    items = _apps(intent_at__isnull=False).order_by("-intent_at")
    day = timezone.localtime().replace(hour=0, minute=0, second=0, microsecond=0)
    n = lambda **f: Application.objects.filter(intent_at__isnull=False, **f).count()
    stats = [("Total", n()), ("Today", n(intent_at__gte=day)), ("This week", n(intent_at__gte=day - timedelta(days=day.weekday()))),
             ("Confirmed", n(status=S.CONFIRMED)), ("AI cost", f"${total_spend():.2f}")]
    return _list_page(request, "agent/applied.html", items[:500], "applied", stats=stats,
                      ready=Application.objects.filter(status=S.READY).count(), missing=pipeline.ready_to_run())


def queue(request):
    order = [S.READY, S.APPROVED, S.SUBMITTING, S.WORKING, S.QUEUED]
    items = sorted(_apps(status__in=order), key=lambda a: (order.index(a.status), -(a.job.fit_score or 0)))
    return _list_page(request, "agent/queue.html", items, "queue", ready=sum(a.status == S.READY for a in items),
                      sent=pipeline.sent_today())


def needs(request):
    items = _apps(status__in=[S.NEEDS_YOU, S.UNCONFIRMED]).order_by("-updated_at")
    return _list_page(request, "agent/needs.html", items, "needs")


def _detail(app):
    app.why = WHY.get(app.block_kind, "")
    by_step = list(app.ai_calls.values("step").annotate(n=Count("id"), cost=Sum("cost"), tin=Sum("tokens_in"),
                                                        cached=Sum("tokens_cached"), tout=Sum("tokens_out")).order_by("step"))
    scoring = AICall.objects.filter(job=app.job, application=None).aggregate(c=Sum("cost"))["c"] or ZERO
    answers = [{**q, "a": app.answers.get(q["key"])} for q in app.questions]
    problems = {p["line"]: p["problem"] for p in app.fact_check.get("problems", [])}
    letter = [{"text": t, "problem": problems.get(t)} for t in app.cover_letter.split("\n\n") if t]
    view = writing.resume_view(app) if app.resume.get("facts") else None
    if view:
        for x in [view["summary"], *view["projects"], *[b for r in view["roles"] for b in r["bullets"]]]:
            if x:
                x["problem"] = problems.get(x["text"])
    return {"app": app, "job": app.job, "answers": answers, "by_step": by_step, "scoring": scoring,
            "app_cost": app.cost + scoring, "steps": app.steps.all(), "resume": view, "letter": letter,
            "hold": pipeline.why_not_send(app) if app.status in (S.READY, S.APPROVED) else ""}


def detail(request, pk):
    app = get_object_or_404(Application.objects.select_related("job"), pk=pk)
    if request.headers.get("HX-Request"):
        return render(request, "agent/_detail.html", _detail(app))
    return render(request, "agent/detail_page.html", {**_detail(app), "page": ""})


@require_POST
def act(request, pk, action):
    app = get_object_or_404(Application, pk=pk)
    unsent = app.intent_at is None
    if action == "approve" and app.status == S.READY and unsent and Config.load().live_mode:
        # The status in the filter stops a stale page from approving something that has moved on.
        Application.objects.filter(pk=pk, status=S.READY, intent_at__isnull=True).update(status=S.APPROVED, block_kind="", block_reason="")
    elif action == "decline" and unsent and app.status in (S.READY, S.APPROVED, S.QUEUED, S.NEEDS_YOU):
        Application.objects.filter(pk=pk, status=app.status, intent_at__isnull=True).update(status=S.DECLINED)
    elif action == "retry" and unsent and app.status in (S.NEEDS_YOU, S.FAILED, S.READY, S.DECLINED):
        if request.POST.get("rewrite"):
            app.resume, app.fact_check, app.cover_letter = {}, {}, ""
        if request.POST.get("anyway"):
            app.user_answers["__anyway__"] = True
        pipeline.set_status(app, S.QUEUED)
    elif action == "answer" and unsent and app.status == S.NEEDS_YOU:
        for q in app.pending:
            value = "\n".join(x.strip() for x in request.POST.getlist(q["key"]) if x.strip())
            if value:
                app.user_answers[q["key"]] = value
        pipeline.set_status(app, S.QUEUED)
    elif action == "cut" and unsent and app.status == S.NEEDS_YOU and app.block_kind == "facts":
        _cut_flagged(app)
    elif action == "mark-sent" and app.status in (S.UNCONFIRMED, S.NEEDS_YOU):
        now = timezone.now()
        app.sent_by_user = app.sent_by_user or unsent
        app.intent_at = app.intent_at or now
        app.submitted_at, app.confirmation = now, app.confirmation or "Marked as sent by you."
        pipeline.set_status(app, S.CONFIRMED)
    elif action == "mark-not-sent" and app.status in (S.UNCONFIRMED, S.NEEDS_YOU):
        pipeline.set_status(app, S.DECLINED, reason="Marked as not sent by you.")
    back = request.POST.get("next", "")
    return redirect(back if back in {reverse(p) for p in ("applied", "queue", "needs")} else "queue")


def _cut_flagged(app):
    bad = {p["line"] for p in app.fact_check.get("problems", [])}
    keep = lambda lines: [x for x in lines if x["text"] not in bad]
    r = app.resume
    if r.get("summary", {}).get("text") in bad:
        r["summary"] = {"text": "", "fact_ids": []}
    known = {f["id"] for f in r.get("facts", [])}
    r["roles"] = [{**x, "bullets": keep(x["bullets"])} for x in r.get("roles", []) if x["experience_id"] in known]
    skills = {f["id"] for f in r.get("facts", []) if f["kind"] == "skill"}
    r["skill_ids"] = [i for i in r.get("skill_ids", []) if i in skills]
    r["projects"], r["letter"] = keep(r.get("projects", [])), keep(r.get("letter", []))
    r["answers"] = {k: keep(v) for k, v in r.get("answers", {}).items()}
    if writing.recheck(app, {q["key"]: q["label"] for q in app.questions}):
        pipeline.set_status(app, S.QUEUED)


def _send(path, download=None):
    if not path or not Path(path).is_file():
        raise Http404
    r = FileResponse(open(path, "rb"), filename=download)
    r["X-Content-Type-Options"] = "nosniff"
    return r


def app_file(request, pk, kind):
    app = get_object_or_404(Application, pk=pk)
    return _send({"resume": app.resume_file, "letter": app.letter_file, "form": app.screenshot}.get(kind))


def step_shot(request, pk):
    return _send(get_object_or_404(StepLog, pk=pk).screenshot)


# ---- live log ------------------------------------------------------------

def _chat():
    calls = activity.chat()
    body = render_to_string("agent/_chat.html", {"calls": calls})
    return {"chat": body, "chat_version": hashlib.sha256(body.encode()).hexdigest()[:16], "talking": any(c.live for c in calls)}


def log_chat(request):
    """Asked every second by the open page, so the AI's words show up as it writes them."""
    chat = _chat()
    if request.GET.get("v") == chat["chat_version"]:
        return HttpResponse(status=204)
    return render(request, "agent/_chat_box.html", {**chat, "oob": True})


def _live(request):
    lines = list(Activity.objects.select_related("job", "call").defer("sent", "got", "thinking")[:100])
    for x in lines:
        x.what = activity.STAGES.get(x.stage, {"name": x.stage, "doing": ""})
    cur, cfg = activity.now(), Config.load()
    alive = bool(cfg.heartbeat and cfg.heartbeat > timezone.now() - timedelta(minutes=15))
    body = render_to_string("agent/_live.html", {
        "current": cur, "idle": "" if cur else activity.idle(cfg, alive, pipeline.ready_to_run()), "flow": activity.flow(cur)})
    rows = render_to_string("agent/_log_list.html", {"lines": lines})
    return {"live": body, "lines": rows, "version": hashlib.sha256((body + rows).encode()).hexdigest()[:16]}


def log(request, pk=None):
    line = get_object_or_404(Activity.objects.select_related("job", "application", "call"), pk=pk) if pk else None
    if line:
        line.what = activity.STAGES.get(line.stage, {"name": line.stage})
        if request.headers.get("HX-Request"):
            return render(request, "agent/_log_line.html", {"line": line})
    else:
        activity.purge()
    return render(request, "agent/log.html", {"page": "log", "line": line, "clock": timezone.now().timestamp(),
                                              "batch": Config.load().score_batch, **_live(request), **_chat()})


def log_live(request):
    """Asked every two seconds by the open page; sends nothing when nothing changed."""
    live = _live(request)
    if request.GET.get("v") == live["version"]:
        return HttpResponse(status=204)
    return render(request, "agent/_live_box.html", {**live, "page": "log", "oob": True})


# ---- costs and funnel ----------------------------------------------------

def costs(request):
    calls, spent = AICall.objects.all(), total_spend()
    confirmed = Application.objects.filter(status=S.CONFIRMED).count()
    prepared = Application.objects.exclude(resume={}).count()
    today = timezone.localdate()
    rows = dict(calls.annotate(d=TruncDate("created_at")).values_list("d").annotate(c=Sum("cost")))
    days = [{"day": d, "cost": rows.get(d) or ZERO} for d in (today - timedelta(days=i) for i in range(13, -1, -1))]
    top = max((d["cost"] for d in days), default=ZERO) or Decimal(1)
    for d in days:
        d["pct"] = float(d["cost"] / top * 100)
    group = lambda k: list(calls.values(k).annotate(n=Count("id"), tin=Sum("tokens_in"), cached=Sum("tokens_cached"),
                                                    tout=Sum("tokens_out"), cost=Sum("cost")).order_by("-cost", k))
    cfg = Config.load()
    each = lambda n: f"${spent / n:.2f}" if n else "–"
    return render(request, "agent/costs.html", {
        "page": "costs", "days": days, "peak": max((d["cost"] for d in days), default=ZERO),
        "stats": [("Total", f"${spent:.2f}"), ("Today", f"${rows.get(today) or ZERO:.2f}"), ("Average per confirmed", each(confirmed)),
                  ("Average per prepared", each(prepared)), ("Limit left", f"${max(cfg.spend_limit - spent, ZERO):.2f}")],
        "tables": [("By step", "step", [{**r, "name": r["step"]} for r in group("step")]),
                   ("By model", "model", [{**r, "name": r["model"]} for r in group("model")])]})


def funnel(request):
    apps = Application.objects
    found = Job.objects.count()
    scored = Q(fit_score__isnull=False)
    stages = [("Found", found), ("Scored", Job.objects.filter(scored).count()),
              ("Matched", Job.objects.filter(Q(status="matched") | Q(application__isnull=False)).distinct().count()),
              ("Prepared", apps.exclude(resume_file="").count()), ("Sent", apps.filter(intent_at__isnull=False).count()),
              ("Confirmed", apps.filter(status=S.CONFIRMED).count())]
    stages = [{"name": n, "n": c, "pct": c / found * 100 if found else 0} for n, c in stages]
    lost = {}
    for r in Job.objects.filter(status__in=["skipped", "closed"]).values_list("skip_reason", flat=True):
        key = "Fit score too low" if r.startswith("Fit score") else r.split(":")[0].split("(")[0].strip()
        lost[key] = lost.get(key, 0) + 1
    for kind, n in apps.filter(status__in=[S.NEEDS_YOU, S.UNCONFIRMED, S.FAILED]).exclude(block_kind="closed").values_list("block_kind").annotate(n=Count("id")):
        label = f"Application stopped: {WHY.get(kind, kind)}"
        lost[label] = lost.get(label, 0) + n
    if n := apps.filter(status=S.DECLINED).count():
        lost["Declined by you"] = n
    q, show = request.GET.get("q", "").strip(), request.GET.get("show", "")
    own = Q(skip_reason__startswith="Apply yourself")
    jobs = Job.objects.filter({"kept": Q(status__in=["new", "matched"]), "scored": scored, "yourself": own}.get(show, Q()))
    if q:
        jobs = jobs.filter(Q(company__icontains=q) | Q(title__icontains=q) | Q(skip_reason__icontains=q))
    return render(request, "agent/funnel.html", {"page": "funnel", "stages": stages, "q": q, "show": show,
                                                 "tabs": [("", "all"), ("kept", "kept"), ("scored", "scored"), ("yourself", "apply yourself")], "n_jobs": jobs.count(),
                                                 "lost": sorted(lost.items(), key=lambda x: -x[1]),
                                                 "jobs": jobs.select_related("application").order_by(*([F("fit_score").desc(nulls_last=True), F("posted_at").desc(nulls_last=True)] if show else ["-found_at", "-fit_score"]))[:200],
                                                 "failed": apps.filter(status=S.FAILED).select_related("job")[:50]})


# ---- settings ------------------------------------------------------------

LIMITS = [("daily_limit", "Applications per day", 1, 10), ("cooldown_days", "Days between applications to one company", 0, 365),
          ("min_score", "Lowest fit score to apply", 0, 100), ("score_batch", "Most jobs scored per search", 1, 500),
          ("search_hours", "Hours between searches", 1, 168)]
FILTERS = [("target_titles", "Target roles", "One per line. With the AI off for titles, a job title must contain one of these."),
           ("exclude_titles", "Skip titles containing", "One per line, such as intern or manager."),
           ("locations", "Locations", "One per line: a country, such as United States, or a city. Leave empty for anywhere."),
           ("blocked_companies", "Companies to avoid", "One per line."),
           ("boards", "More company job boards", "Only for companies missing from the built-in list. One per line: a Greenhouse, Lever or Ashby careers link, or greenhouse:company."),
           ("sponsor_companies", "Companies you know sponsor visas", "One per line. Counts as past sponsorship."),
           ("jobright_lists", "Jobright lists", "One per line: list names from github.com/jobright-ai, such as 2026-Software-Engineer-New-Grad.")]
LINKS = [("github", "GitHub"), ("linkedin", "LinkedIn"), ("website", "Website")]
MODELS = [("model_score", "Scoring"), ("model_write", "Resume and letter"), ("model_match", "Matching form questions")]
CONTACT = [("full_name", "Full name"), ("email", "Email"), ("phone", "Phone"), ("city", "City"), ("country", "Home country")]


def settings_page(request, error="", status=200):
    cfg, p = Config.load(), Profile.load()
    facts = list(Fact.objects.select_related("parent"))
    # Bullets sit under their own job.
    kinds = [k for k, _ in Fact.KINDS]
    facts.sort(key=lambda f: kinds.index(f.kind))
    ordered = [y for f in facts if not f.parent_id for y in (f, *[b for b in facts if b.parent_id == f.id])]
    return render(request, "agent/settings.html", {
        "page": "settings", "error": error, "p": p, "facts": ordered, "unconfirmed": sum(not f.confirmed for f in facts),
        "unmatched": sum(not f.found_in_resume and not f.confirmed for f in facts),
        "missing": pipeline.ready_to_run(), "visa": [(v, NAMES.get(v.country, v.country)) for v in VisaAnswer.objects.all()],
        "countries": sorted(NAMES.items(), key=lambda x: x[1]), "saved": SavedAnswer.objects.all(),
        "best_titles": titles.best(cfg) if cfg.related_titles else [],
        "links": [(k, l, getattr(p, k)) for k, l in LINKS], "foorilla_key": bool(django_settings.FOORILLA_API_KEY),
        "categories": SavedAnswer.CATEGORIES, "contact": [(k, l, getattr(p, k)) for k, l in CONTACT],
        "limits": [(k, l, a, b, getattr(cfg, k)) for k, l, a, b in LIMITS],
        "filters": [(k, l, h, getattr(cfg, k)) for k, l, h in FILTERS],
        "n_companies": len(feeds.all_boards(Config(all_companies=True))),
        "models": [(k, l, getattr(cfg, k)) for k, l in MODELS], "model_choices": MODEL_CHOICES,
        "ready_count": Application.objects.filter(status=S.READY).count()}, status=status)


@require_POST
def save_settings(request, part):
    d = request.POST
    try:
        anchor = {"resume": _save_resume, "links": _save_links, "linkedin": _save_linkedin, "facts": _save_facts, "contact": _save_contact, "visa": _save_visa,
                  "answer": _save_answer, "filters": _save_filters, "limits": _save_limits}[part](request, d)
    except KeyError:
        raise Http404 from None
    except (ValueError, InvalidOperation, AIError) as e:
        return settings_page(request, error=str(e) or "Please check the values.", status=400)
    return redirect(f"{reverse('settings')}#{anchor}")


def _upload(request):
    f = request.FILES.get("resume")
    if not f:
        raise ValueError("Choose a file first.")
    if f.size > 10_000_000:
        raise ValueError("That file is over 10 MB.")
    return f.name, f.read()


def _save_resume(request, d):
    import_resume(*_upload(request))
    pipeline.answers_changed(facts=True)
    return "facts"


def _save_links(request, d):
    p = Profile.load()
    for k, _ in LINKS:
        setattr(p, k, d.get(k, "").strip())
    if p.linkedin and not re.search(r"linkedin\.com/", p.linkedin):
        raise ValueError("Enter your LinkedIn profile link, such as linkedin.com/in/your-name.")
    if p.github:
        p.github = f"github.com/{profile_links.github_user(p.github)}"
    p.save()
    pipeline.answers_changed()
    if "import" in d:
        if not p.github:
            raise ValueError("Enter your GitHub link first.")
        profile_links.import_github(p.github)  # waits for the user to confirm, so nothing prepared changes yet
        return "facts"
    return "resume"


def _save_linkedin(request, d):
    profile_links.import_linkedin(*_upload(request))
    return "facts"


def _save_facts(request, d):
    if d.get("all_facts"):  # the whole form came along, so Delete and Add keep unsaved ticks and edits
        for f in Fact.objects.all():
            for field in ("text", "title", "employer", "location", "start", "end"):
                if f"{field}-{f.id}" in d:
                    setattr(f, field, d[f"{field}-{f.id}"].strip())
            f.confirmed = f"ok-{f.id}" in d or bool(d.get("confirm_all"))
            f.save()
    if d.get("delete"):
        Fact.objects.filter(pk=int(d["delete"])).delete()
    elif d.get("add"):
        text = d.get("new_text", "").strip()
        if not text:
            raise ValueError("Write the fact first.")
        parent = Fact.objects.filter(pk=d.get("new_parent") or 0, kind="experience").first()
        kind = d.get("new_kind") if d.get("new_kind") in ("skill", "project", "certification") else "skill"
        Fact.objects.create(kind="bullet" if parent else kind, parent=parent, text=text, confirmed=True, order=9999, source="you")
    pipeline.answers_changed(facts=True)
    return "facts"


def _save_contact(request, d):
    p = Profile.load()
    for k, _ in CONTACT:
        setattr(p, k, d.get(k, "").strip())
    if "@" not in p.email:
        raise ValueError("Enter a valid email.")
    p.save()
    pipeline.answers_changed()
    return "contact"


def _save_visa(request, d):
    if d.get("delete"):
        VisaAnswer.objects.filter(pk=int(d["delete"])).delete()
    else:
        yn = {"yes": True, "no": False}
        now, later = yn.get(d.get("needs_now")), yn.get(d.get("needs_future"))
        if d.get("country") not in NAMES or now is None or later is None:
            raise ValueError("Choose a country and answer both visa questions.")
        if now and not later:
            raise ValueError("If you need sponsorship right now, the answer to now or in the future is also Yes.")
        VisaAnswer.objects.update_or_create(country=d["country"], defaults={
            "needs_now": now, "needs_future": later, "authorized": yn.get(d.get("authorized"))})
    pipeline.answers_changed()
    return "visa"


def _save_answer(request, d):
    if d.get("delete"):
        SavedAnswer.objects.filter(pk=int(d["delete"])).delete()
    else:
        cat, q, a = d.get("category"), d.get("question", "").strip(), d.get("answer", "").strip()
        if cat not in dict(SavedAnswer.CATEGORIES) or not a:
            raise ValueError("Choose a question type and write an answer.")
        if cat == "exact":
            if not q:
                raise ValueError("Paste the exact question.")
            SavedAnswer.objects.update_or_create(category=cat, question=q, defaults={"answer": a, "auto": "auto" in d})
        else:
            SavedAnswer.objects.update_or_create(category=cat, defaults={"answer": a, "auto": "auto" in d, "question": ""})
    pipeline.answers_changed()
    return "answers"


def _save_filters(request, d):
    cfg = Config.load()
    for k, *_ in FILTERS:
        setattr(cfg, k, d.get(k, ""))
    for line in cfg.lines(cfg.boards):
        feeds.parse_board(line)
    cfg.min_salary = int(d["min_salary"].replace(",", "")) if d.get("min_salary") else None
    cfg.all_companies, cfg.find_companies, cfg.related_titles = ("all_companies" in d), ("find_companies" in d), ("related_titles" in d)
    cfg.search_budget = Decimal(d.get("search_budget") or cfg.search_budget)
    if not cfg.search_budget.is_finite() or not 0 <= cfg.search_budget < 1000:
        raise ValueError("The daily limit for AI in job search must be between 0 and 1000.")
    cfg.remote_ok, cfg.use_jobright, cfg.use_foorilla = ("remote_ok" in d), ("use_jobright" in d), ("use_foorilla" in d)
    if d.get("sponsor_filter") in dict(Config.SPONSOR_FILTERS):
        cfg.sponsor_filter = d["sponsor_filter"]
    if bad := next((x for x in cfg.lines(cfg.jobright_lists) if not re.fullmatch(r"[\w.-]+", x)), None):
        raise ValueError(f"'{bad}' is not a Jobright list name.")
    cfg.last_search = None  # search again with the new filters
    cfg.save(update_fields=[k for k, *_ in FILTERS] + ["min_salary", "remote_ok", "last_search", "all_companies", "find_companies", "related_titles", "search_budget", "use_jobright", "use_foorilla", "sponsor_filter"])
    # Free filters are run again on jobs they skipped; jobs the AI already scored keep their score.
    Job.objects.filter(status="skipped", fit_score__isnull=True).update(status="new", skip_reason="")
    pipeline.filter_new(cfg)
    return "filters"


def _save_limits(request, d):
    cfg = Config.load()
    for k, label, low, high in LIMITS:
        v = int(d.get(k, ""))
        if not low <= v <= high:
            raise ValueError(f"{label} must be between {low} and {high}.")
        setattr(cfg, k, v)
    cfg.spend_limit = Decimal(d.get("spend_limit", ""))
    if not cfg.spend_limit.is_finite() or cfg.spend_limit < 0:
        raise ValueError("The AI spending limit must be zero or more.")
    cfg.require_approval = "require_approval" in d
    for k, _ in MODELS:
        if d.get(k) in MODEL_CHOICES:
            setattr(cfg, k, d[k])
    cfg.save(update_fields=[k for k, *_ in LIMITS] + [k for k, _ in MODELS] + ["spend_limit", "require_approval"])
    return "limits"


def _find():
    try:
        pipeline.find_jobs()
    finally:
        close_old_connections()


@require_POST
def control(request, action):
    cfg = Config.objects.filter(pk=Config.load().pk)
    if action == "pause":
        cfg.update(paused=True)
    elif action == "start":
        if missing := pipeline.ready_to_run():
            return settings_page(request, error="Before starting: " + "; ".join(missing) + ".", status=400)
        cfg.update(paused=False, notice="")
    elif action == "find":
        c = cfg.get()
        if not c.lines(c.target_titles) or not (c.lines(c.boards) or c.all_companies or c.use_jobright):
            return settings_page(request, error="Before searching, add your target roles and at least one job board or Jobright under Job filters.", status=400)
        if not activity.now():
            threading.Thread(target=_find, daemon=True).start()
        return redirect("log")
    elif action == "dry-run":
        cfg.update(live_mode=False)
    elif action == "live":
        if request.POST.get("sure") != "yes":
            return settings_page(request, error="Tick the box to confirm that real applications may be sent.", status=400)
        cfg.update(live_mode=True)
    else:
        raise Http404
    return redirect("settings" if action in ("live", "dry-run") else "applied")
