"""Offline stand-in for the AI so the whole path can be tried free. Its writing is deliberately basic."""
import re

from . import schemas as s


def _words(text):
    return {w for w in re.findall(r"[a-z][a-z+#.]{2,}", text.lower())} - set("the and for with you our are will have this that from your".split())


def answer(step, ctx):
    return globals()[f"_{step}"](ctx)


def _parse_resume(ctx):
    """Reads the simple layout of demo_site/sample_resume.txt only."""
    text = ctx["text"]
    lines = [x.strip() for x in text.splitlines()]
    head = [x for x in lines if x][:3]
    contact = " ".join(head)
    find = lambda rx: (re.search(rx, contact) or [""])[0]
    sec, cur = {}, None
    for line in lines:
        if line in ("SUMMARY", "EXPERIENCE", "PROJECTS", "SKILLS", "EDUCATION", "CERTIFICATIONS"):
            cur = sec.setdefault(line, [])
        elif cur is not None and line:
            cur.append(line)
    roles = []
    for x in sec.get("EXPERIENCE", []):
        if x.startswith("- ") and roles:
            roles[-1].bullets.append(x[2:])
        elif x.count("|") == 3:
            t, e, loc, dates = [y.strip() for y in x.split("|")]
            a, _, b = dates.partition(" - ")
            roles.append(s.ParsedRole(title=t, employer=e, location=loc, start=a, end=b, bullets=[]))
        elif roles and roles[-1].bullets:  # a wrapped line
            roles[-1].bullets[-1] += " " + x
    edu = []
    for x in sec.get("EDUCATION", []):
        d, sch, dates = [y.strip() for y in x.split("|")]
        a, _, b = dates.partition(" - ")
        edu.append(s.ParsedStudy(degree=d, school=sch, start=a, end=b))
    city = head[1].split("|")[0].strip() if len(head) > 1 else ""
    return s.ParsedResume(full_name=head[0] if head else "", email=find(r"\S+@\S+\.\w+"), phone=find(r"\+?\d[\d ()-]{8,}\d"),
                          city=city, country_code="US" if "CA" in city else "", linkedin=find(r"\S*linkedin\.com\S*"), website="", github="",
                          summary=" ".join(sec.get("SUMMARY", [])), experience=roles,
                          projects=[x.lstrip("- ") for x in sec.get("PROJECTS", [])],
                          skills=[x.strip() for l in sec.get("SKILLS", []) for x in l.split(",") if x.strip()],
                          education=edu, certifications=[x.lstrip("- ") for x in sec.get("CERTIFICATIONS", [])])


def _score(ctx):
    jd, skills = ctx["job"].description.lower(), [f.text for f in ctx["facts"] if f.kind == "skill"]
    hit = [x for x in skills if x.lower() in jd]
    return s.JobScore(score=min(95, 40 + 12 * len(hit)), reasons=[f"Uses {x}" for x in hit[:4]],
                      gaps=[r for r in _reqs(ctx["job"]) if not any(x.lower() in r.lower() for x in skills)][:4])


def _reqs(job):
    return [x[2:].strip() for x in job.description.splitlines() if x.startswith("- ")]


def _resume(ctx):
    facts, want = ctx["facts"], _words(ctx["job"].description)
    rank = lambda f: -len(_words(f.text) & want)
    skills = [f for f in facts if f.kind == "skill"]
    reqs = []
    for r in _reqs(ctx["job"]):
        ids = [f.id for f in skills if re.search(rf"(?<!\w){re.escape(f.text.lower())}(?!\w)", r.lower())]
        reqs.append(s.Requirement(text=r, kind="required", fact_ids=ids))
    roles = []
    for i, f in enumerate(f for f in facts if f.kind == "experience"):
        bs = sorted((b for b in facts if b.parent_id == f.id), key=rank)[:4 if i == 0 else 2]
        roles.append(s.TailoredRole(experience_id=f.id, bullets=[s.Line(text=b.text, fact_ids=[b.id]) for b in bs]))
    summary = next((f for f in facts if f.kind == "summary"), None)
    return s.TailoredResume(requirements=reqs, roles=roles,
                            summary=s.Line(text=summary.text if summary else "", fact_ids=[summary.id] if summary else []),
                            projects=[s.Line(text=f.text, fact_ids=[f.id]) for f in facts if f.kind == "project"],
                            skill_ids=[f.id for f in sorted(skills, key=rank)])


def _letter(ctx):
    facts, job = ctx["facts"], ctx["job"]
    want = _words(job.description)
    top = sorted((f for f in facts if f.kind == "bullet"), key=lambda f: -len(_words(f.text) & want))[:2]
    paras = [s.Line(text=f"I am applying for the {job.title} role at {job.company}.", fact_ids=[])]
    paras += [s.Line(text=f"At {f.parent.employer}, my work included this: {f.text}", fact_ids=[f.id]) for f in top]
    paras.append(s.Line(text="I would welcome the chance to talk about the role.", fact_ids=[]))
    return s.Written(cover_letter=paras, answers=[
        s.WrittenAnswer(question_key=q["key"], lines=[
            s.Line(text=f"The {job.title} role at {job.company} fits the work I have been doing.", fact_ids=[]),
            s.Line(text=f"One example: {top[0].text}" if top else "I would enjoy this work.", fact_ids=[top[0].id] if top else [])])
        for q in ctx["questions"]])


def _match(ctx):
    kind = lambda q: "open" if q["kind"] == "textarea" else "unknown"
    return s.QuestionMatches(matches=[s.QuestionMatch(question_key=q["key"], category=kind(q)) for q in ctx["questions"]])


def _titles(ctx):
    """Same last word: 'data engineer' also finds 'analytics engineer'."""
    last = {r.lower().split()[-1] for r in ctx["roles"].splitlines() if r.strip()}
    return s.TitlePicks(yes=[i for i, t in enumerate(ctx["titles"], 1) if t.split()[-1] in last], maybe=[])


def _best_titles(ctx):
    """The titles that share the most words with the user's background."""
    mine = _words(ctx["profile"])
    order = sorted(range(len(ctx["titles"])), key=lambda i: -len(_words(ctx["titles"][i]) & mine))
    return s.BestTitles(best=[s.BestTitle(text=ctx["titles"][i], numbers=[i + 1]) for i in order[:ctx["most"]]])
