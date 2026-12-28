"""Adds to the master resume from GitHub (public repositories) and from a LinkedIn profile PDF.

Nothing already there is changed, and everything added waits for the user to confirm it.
LinkedIn forbids automated reading of its pages, so the user downloads the PDF themselves.
"""
import re

import httpx
from django.db import transaction

from agent.models import Fact, Profile

from .resume import parse, read_file, squash

MAX_REPOS = 12


def github_user(link):
    m = re.fullmatch(r"(?:https?://)?(?:www\.)?github\.com/([\w-]+)/?|@?([\w-]+)", (link or "").strip())
    if not m:
        raise ValueError("Enter your GitHub profile link, such as github.com/your-name.")
    return m[1] or m[2]


def _have(kind):
    return {squash(t) for t in Fact.objects.filter(kind=kind).values_list("text", flat=True)}


def import_github(link):
    user = github_user(link)
    try:
        r = httpx.get(f"https://api.github.com/users/{user}/repos", params={"per_page": 100, "sort": "pushed", "type": "owner"},
                      headers={"User-Agent": "job-agent-poc", "Accept": "application/vnd.github+json"}, timeout=30)
    except httpx.HTTPError:
        raise ValueError("GitHub could not be reached. Try again later.") from None
    if r.status_code == 404:
        raise ValueError(f"GitHub has no user called {user}.")
    if r.status_code != 200:
        raise ValueError("GitHub refused the request, often because of its hourly limit. Try again in an hour.")
    repos = [x for x in r.json() if not x.get("fork") and not x.get("archived") and (x.get("description") or "").strip()]
    repos = sorted(repos, key=lambda x: -(x.get("stargazers_count") or 0))[:MAX_REPOS]  # stable: newest first among equals
    links, skills, new = set(Fact.objects.exclude(link="").values_list("link", flat=True)), _have("skill"), 0
    with transaction.atomic():
        for i, x in enumerate(repos):
            lang = x.get("language") or ""
            if x["html_url"] not in links:
                text = f"{x['name']}: {x['description'].strip().rstrip('.')}." + (f" Built with {lang}." if lang else "")
                Fact.objects.create(kind="project", text=text[:600], source="github", link=x["html_url"][:300], order=6000 + i)
                new += 1
            if lang and squash(lang) not in skills:
                skills.add(squash(lang))
                Fact.objects.create(kind="skill", text=lang, source="github", order=6500 + i)
                new += 1
    return new


def import_linkedin(name, data):
    """A profile saved from LinkedIn with More > Save to PDF. Adds only what the master resume lacks."""
    text = read_file(name, data)
    parsed, flat, new = parse(text), squash(text), 0

    def add(kind, check, **kw):
        nonlocal new
        new += 1
        return Fact.objects.create(kind=kind, source="linkedin", order=5000 + new,
                                   found_in_resume=all(squash(p) in flat for p in check if p), **kw)
    with transaction.atomic():
        p = Profile.load()
        if parsed.linkedin and not p.linkedin:
            p.linkedin = parsed.linkedin
            p.save()
        roles = {(squash(f.employer), squash(f.title)): f for f in Fact.objects.filter(kind="experience")}
        bullets = _have("bullet")
        for r in parsed.experience:
            role = roles.get((squash(r.employer), squash(r.title))) or add(
                "experience", [r.employer, r.title, r.start, r.end], employer=r.employer, title=r.title, location=r.location, start=r.start, end=r.end)
            for b in r.bullets:
                if squash(b) not in bullets:
                    add("bullet", [b], text=b, parent=role)
        studies = {(squash(f.employer), squash(f.title)) for f in Fact.objects.filter(kind="education")}
        for e in parsed.education:
            if (squash(e.school), squash(e.degree)) not in studies:
                add("education", [e.school, e.degree], employer=e.school, title=e.degree, start=e.start, end=e.end)
        for kind, items in (("project", parsed.projects), ("skill", parsed.skills), ("certification", parsed.certifications)):
            have = _have(kind)
            for x in items:
                if squash(x) not in have:
                    add(kind, [x], text=x)
    return new
