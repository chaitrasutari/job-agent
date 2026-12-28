from django.conf import settings
from django.template.loader import render_to_string
from django.utils.text import slugify

from agent.models import Profile

from .writing import resume_view


def folder(app):
    d = settings.DATA_DIR / "applications" / str(app.id)
    d.mkdir(parents=True, exist_ok=True)
    return d


def make_pdfs(browser, app):
    """One simple layout, real selectable text. The original resume is never touched."""
    profile = Profile.load()
    who = slugify(profile.full_name) or "candidate"
    ctx = {"p": profile, "r": resume_view(app), "job": app.job,
           "paragraphs": app.cover_letter.split("\n\n") if app.cover_letter else []}
    page = browser.new_context(java_script_enabled=False).new_page()
    for kind, field in (("resume", "resume_file"), ("letter", "letter_file")):
        path = folder(app) / f"{who}-{'resume' if kind == 'resume' else 'cover-letter'}.pdf"
        page.set_content(render_to_string(f"agent/pdf_{kind}.html", ctx))
        page.pdf(path=str(path), format="A4" if app.job.country != "US" else "Letter", print_background=True,
                 margin={"top": "14mm", "bottom": "14mm", "left": "16mm", "right": "16mm"})
        setattr(app, field, str(path))
    page.context.close()
    app.save()


def shot(page, app, name):
    path = folder(app) / f"{name}.png"
    page.screenshot(path=str(path), full_page=True)
    return str(path)
