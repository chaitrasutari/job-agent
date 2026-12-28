"""Sponsorship filter, Jobright, foorilla, GitHub and LinkedIn. The network is replaced throughout."""
from datetime import date, timedelta
from unittest import mock

import httpx
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.utils import timezone

from agent.models import Application, CompanyBoard, Config, Fact, Job, Profile, Sponsor, VisaAnswer
from agent.services import feeds, leads, pipeline, profile_links, sponsorship
from agent.services.resume import import_resume

from .base import SAMPLE, set_up_user

TODAY = timezone.localdate()
DAY = TODAY.strftime("%b %-d")
LIST = f"""# Jobs
| Company | Job Title | Location | Work Model | Date Posted |
| ----- | --------- |  --------- | ---- | ------- |
| **[Fabrikam, Inc.](http://www.fabrikam.com)** | **[Backend Engineer (Python)](https://jobright.ai/jobs/info/aaa111?utm_campaign=x)** | Austin, TX, United States | On Site | {DAY} |
| ↳ | **[Data Engineer](https://jobright.ai/jobs/info/aaa222?utm_campaign=x)** | Austin, TX, United States | Hybrid | {DAY} |
| **[Tailspin](http://tailspin.com)** | **[Platform Engineer](https://jobright.ai/jobs/info/bbb111?x=1)** | New York, NY, United States | Remote | {DAY} |
| **[Margie](http://margie.com)** | **[Sales Manager](https://jobright.ai/jobs/info/ccc111)** | Boston, MA, United States | Remote | {DAY} |
"""
H1B = """| Company | Job Title |  Level  | Location | H1B status | Link | Date Posted |
| ------- | --------- |  -----  | -------- | ---------- | ---- | ----------- |
| **[Fabrikam](http://fabrikam.com)** | Engineer |  Senior  | Austin, TX | 🥈 | [apply](https://jobright.ai/jobs/info/old1?utm_source=1) | 2026-05-06 |
| **[Tailspin](http://tailspin.com)** | Engineer |  Senior  | Austin, TX | 🏅 | [apply](https://jobright.ai/jobs/info/old2?utm_source=1) | 2026-05-06 |
"""


def gh(i, title, text="Fabrikam builds tools.", loc="Austin, TX"):
    return {"id": i, "title": title, "location": {"name": loc}, "content": text, "company_name": "Fabrikam"}


@override_settings(LLM_PROVIDER="demo")
class Sponsorship(TestCase):
    def test_reading_posts(self):
        for text, want in {
            "We sponsor H-1B visas for this role.": "yes",
            "Benefits\n- Visa sponsorship\n- Lunch": "yes",
            "Visa sponsorship is available for qualified candidates.": "yes",
            "Visa sponsorship: Yes": "yes",
            "We do sponsor visas! However, we aren't able to successfully sponsor visas for every role and every candidate.": "yes",
            "We are unable to sponsor visas at this time.": "no",
            "Applicants must be authorized to work in the U.S. without sponsorship.": "no",
            "Fabrikam will not sponsor applicants for work visas.": "no",
            "Visa sponsorship is not available.": "no",
            "Visa sponsorship: No": "no",
            "Must be a U.S. citizen.": "no",
            "Applicants must be U.S. persons.": "no",
            "U.S. citizenship is required for this position.": "no",
            "We offer H-1B transfers. We cannot offer new H-1B sponsorship.": "no",
            "Will you require visa sponsorship?": "",
            "If you require visa sponsorship, please tell your recruiter.": "",
            "Our executive sponsor leads the project. We sponsor local sports teams.": "",
            "We do not discriminate based on citizenship or race.": "",
            "A normal post about Python.": "", "": ""}.items():
            with self.subTest(text):
                self.assertEqual(sponsorship.read_post(text)[0], want)

    def test_filter_levels(self):
        cfg = Config.load()
        Sponsor.objects.create(key="fabrikam", country="US", note="Has sponsored H-1B")
        cases = {("Fabrikam, Inc.", "US", ""): ("ok", "stop", "ok"), ("Fabrikam", "DE", ""): ("stop", "stop", "ok"),
                 ("Fabrikam", "", ""): ("stop", "stop", "ok"), ("Tailspin", "US", ""): ("stop", "stop", "ok"),
                 ("Tailspin", "US", "Visa sponsorship is available."): ("ok", "ok", "ok"),
                 ("Fabrikam", "US", "We are unable to sponsor visas."): ("stop", "stop", "ok")}
        for (company, country, text), wants in cases.items():
            for level, want in zip(("history", "stated", "any"), wants):
                with self.subTest(company=company, country=country, level=level):
                    cfg.sponsor_filter = level
                    got = sponsorship.block(Job(company=company, country=country, description=text), cfg)
                    self.assertEqual("stop" if got else "ok", want)

    def test_your_own_list_counts(self):
        cfg = Config(sponsor_companies="Tailspin")
        self.assertEqual(sponsorship.block(Job(company="Tailspin LLC", country="US"), cfg), "")

    def test_a_job_that_stops_sponsoring_is_never_sent(self):
        set_up_user()
        Config.objects.update(live_mode=True)
        j = Job.objects.create(source="demo", board="x", external_id="1", company="C", title="Engineer", url="http://x", apply_url="http://x",
                               status="matched", description="We are unable to sponsor visas.")
        a = Application.objects.create(job=j, status="approved", fact_check={"ok": True}, answers_rev=Config.load().answers_rev)
        self.assertIn("no visa sponsorship", pipeline.why_not_send(a))
        a.delete()
        self.assertEqual(pipeline.queue_matches(), 0)
        self.assertEqual(Job.objects.get().status, "skipped")


class Sources(TestCase):
    def setUp(self):
        Config.objects.create(pk=1, all_companies=False, related_titles=False, target_titles="engineer", jobright_lists="My-List")
        self.calls = []

    def run_search(self, boards=None, **extra):
        boards = boards if boards is not None else {"boards-api.greenhouse.io/v1/boards/fabrikam/jobs": {
            "jobs": [gh(1, "Backend Engineer (Python)"), gh(2, "Office Manager"), gh(3, "Data Engineer", "We are unable to sponsor visas.")]}}

        def handler(r):
            self.calls.append(r)
            url = f"{r.url.host}{r.url.path}"
            if "raw.githubusercontent" in url:
                return httpx.Response(200, text=H1B if "H1B" in url else LIST)
            if url in extra.get("api", {}):
                return extra["api"][url]
            return httpx.Response(200, json=boards[url]) if url in boards else httpx.Response(404)
        real = httpx.Client
        with mock.patch("httpx.Client", lambda **kw: real(transport=httpx.MockTransport(handler), headers=kw.get("headers"))):
            return feeds.discover()

    def filter_all(self):
        cfg = Config.load()
        return {(j.source, j.title): feeds.hard_filter(j, cfg) for j in Job.objects.all()}

    def test_list_rows(self):
        rows = leads.parse_list(LIST, TODAY)
        self.assertEqual([(x.company, x.title, x.ext) for x in rows][:2],
                         [("Fabrikam, Inc.", "Backend Engineer (Python)", "aaa111"), ("Fabrikam, Inc.", "Data Engineer", "aaa222")])
        self.assertEqual(rows[0].posted, TODAY)
        self.assertEqual(leads._day("Dec 28", date(2027, 1, 3)), date(2026, 12, 28))
        self.assertIsNone(leads._day("soon", TODAY))

    def test_jobright_jobs_lead_to_the_employers_own_form(self):
        _, problems = self.run_search()
        self.assertEqual(problems, [])
        # Only the listed jobs are taken from the board, not its Office Manager job.
        self.assertEqual(set(Job.objects.filter(source="greenhouse").values_list("title", "found_via")),
                         {("Backend Engineer (Python)", "Jobright"), ("Data Engineer", "Jobright")})
        got = self.filter_all()
        self.assertEqual(got["greenhouse", "Backend Engineer (Python)"], "")
        self.assertEqual(got["greenhouse", "Data Engineer"], "The post says no visa sponsorship")
        self.assertIn("Apply yourself", got["jobright", "Platform Engineer"])
        self.assertFalse(Job.objects.filter(title="Sales Manager").exists())
        self.assertIn("May 2026", Job.objects.get(source="jobright").sponsorship_note)
        # Company lookups are remembered.
        before = len(self.calls)
        self.run_search()
        self.assertLess(len(self.calls) - before, 5)
        self.assertEqual(CompanyBoard.objects.count(), 2)

    def test_same_name_different_company_is_not_used(self):
        self.run_search({"boards-api.greenhouse.io/v1/boards/fabrikam/jobs": {"jobs": [gh(1, "Chef")]},
                         "api.lever.co/v0/postings/tailspin": [{"id": "z", "text": "Platform Engineer", "hostedUrl": "https://jobs.lever.co/tailspin/z",
                                                               "applyUrl": "https://jobs.lever.co/tailspin/z/apply", "descriptionPlain": "Another firm."}]})
        self.assertEqual(set(Job.objects.values_list("source", flat=True)), {"jobright"})

    def test_links_are_never_scored_or_applied_to(self):
        self.run_search({})
        Fact.objects.create(kind="skill", text="Python", confirmed=True)
        Job.objects.update(status="new", skip_reason="")  # as when filters are saved
        with mock.patch("agent.services.pipeline.discover", return_value=(0, [])), mock.patch("agent.services.writing.score_job") as score:
            pipeline.search_and_score()
        score.assert_not_called()
        self.assertEqual(pipeline.queue_matches(), 0)

    @override_settings(FOORILLA_API_KEY="k")
    def test_foorilla(self):
        Config.objects.update(use_jobright=False)
        job = lambda i, title, url, name="Fabrikam": {"id": i, "title": title, "company": {"name": name}, "location": "Austin, TX",
                                                      "apply_url": url, "published": timezone.now().isoformat()}
        reply = httpx.Response(200, json={"results": [
            job(9, "Backend Engineer (Python)", "https://job-boards.greenhouse.io/fabrikam/jobs/1"),
            job(8, "Site Engineer", "https://careers.example.com/8", "Adatum"), job(7, "Bad Engineer", "javascript:alert(1)")]})
        _, problems = self.run_search(api={"foorilla.com/api/v1/hiring/job/": reply})
        self.assertEqual(problems, [])
        asked = [r for r in self.calls if r.url.host == "foorilla.com"]
        self.assertEqual([("visa_stated" in r.url.params, "visa_job_country" in r.url.params) for r in asked], [(True, False), (False, True)])
        self.assertTrue(all(r.headers["api-key"] == "k" for r in asked))
        self.assertFalse(any("api-key" in r.headers for r in self.calls if r.url.host != "foorilla.com"))
        self.assertEqual(set(Job.objects.values_list("source", "title", "found_via")),
                         {("greenhouse", "Backend Engineer (Python)", "foorilla"), ("foorilla", "Site Engineer", "foorilla")})
        self.assertEqual(self.filter_all()["greenhouse", "Backend Engineer (Python)"], "")

    @override_settings(FOORILLA_API_KEY="k")
    def test_foorilla_refusal_is_reported(self):
        Config.objects.update(use_jobright=False)
        _, problems = self.run_search(api={"foorilla.com/api/v1/hiring/job/": httpx.Response(403)})
        self.assertIn("PRO+", problems[0])

    def test_foorilla_is_not_called_without_a_key(self):
        self.run_search()
        self.assertFalse([r for r in self.calls if r.url.host == "foorilla.com"])


REPOS = [{"name": "ledger", "description": "Double-entry ledger", "language": "Rust", "html_url": "https://github.com/me/ledger", "stargazers_count": 3},
         {"name": "forked", "description": "x", "language": "C", "html_url": "https://github.com/me/forked", "fork": True},
         {"name": "empty", "description": None, "language": "C", "html_url": "https://github.com/me/empty"},
         {"name": "site", "description": "My site.", "language": "Python", "html_url": "https://github.com/me/site", "stargazers_count": 0}]


@override_settings(LLM_PROVIDER="demo")
class MasterResume(TestCase):
    def setUp(self):
        set_up_user()

    def github(self, status=200, body=REPOS):
        return mock.patch("agent.services.profile_links.httpx.get", return_value=httpx.Response(status, json=body))

    def test_github_adds_unconfirmed_facts_once(self):
        with self.github():
            r = self.client.post("/settings/links/", {"github": "https://github.com/me/", "linkedin": "linkedin.com/in/me", "import": "1"})
            self.assertEqual(r.status_code, 302)
            self.assertEqual(profile_links.import_github("me"), 0)
        self.assertEqual(set(Fact.objects.filter(source="github").values_list("kind", "text", "confirmed")), {
            ("project", "ledger: Double-entry ledger. Built with Rust.", False), ("project", "site: My site. Built with Python.", False),
            ("skill", "Rust", False)})
        self.assertEqual(Profile.load().github, "github.com/me")
        self.assertContains(self.client.get("/settings/"), "From GitHub")

    def test_bad_links_and_github_errors(self):
        for data in ({"github": "https://evil.example/me"}, {"linkedin": "https://evil.example"}, {"import": "1"}):
            with self.subTest(data):
                self.assertEqual(self.client.post("/settings/links/", data).status_code, 400)
        for status in (404, 403):
            with self.github(status, {}), self.assertRaises(ValueError):
                profile_links.import_github("me")

    def test_linkedin_adds_only_what_is_missing(self):
        n = Fact.objects.count()
        self.assertEqual(profile_links.import_linkedin("me.txt", SAMPLE.read_bytes()), 0)
        self.assertEqual(Fact.objects.count(), n)
        extra = SAMPLE.read_text().replace("SKILLS\n", "SKILLS\nHaskell, ")
        up = SimpleUploadedFile("me.txt", extra.encode())
        self.assertEqual(self.client.post("/settings/linkedin/", {"resume": up}).status_code, 302)
        f = Fact.objects.get(source="linkedin")
        self.assertEqual((f.kind, f.text, f.confirmed), ("skill", "Haskell", False))

    def test_new_resume_keeps_facts_from_elsewhere(self):
        Fact.objects.create(kind="skill", text="Rust", source="github", confirmed=True)
        import_resume("r.txt", SAMPLE.read_bytes())
        self.assertTrue(Fact.objects.get(text="Rust").confirmed)

    def test_visa_form(self):
        VisaAnswer.objects.all().delete()
        self.assertEqual(self.client.post("/settings/visa/", {"country": "US", "needs_now": "yes", "needs_future": "no"}).status_code, 400)
        self.client.post("/settings/visa/", {"country": "US", "needs_now": "no", "needs_future": "yes"})
        v = VisaAnswer.objects.get()
        self.assertEqual((v.needs_now, v.needs_future, v.authorized), (False, True, None))
