import json
from datetime import timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest import mock

import httpx
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from agent.models import Activity, AICall, Application, Config, Fact, Job, Profile
from agent.services import activity, feeds, llm, resume
from agent.services.schemas import JobScore

from .base import SAMPLE, set_up_user


@override_settings(LLM_PROVIDER="demo")
class Pages(TestCase):
    def test_pages_open_empty_and_set_up(self):
        for _ in range(2):
            for p in ("applied", "queue", "needs", "log", "costs", "funnel", "settings"):
                with self.subTest(p):
                    self.assertEqual(self.client.get(reverse(p)).status_code, 200)
            if not Profile.load().resume_text:
                set_up_user()

    def test_cannot_start_or_go_live_by_accident(self):
        self.assertEqual(self.client.post("/control/start/").status_code, 400)
        self.assertEqual(self.client.post("/control/live/").status_code, 400)
        self.assertEqual((Config.load().paused, Config.load().live_mode), (True, False))
        self.assertEqual(self.client.get("/control/live/").status_code, 405)

    def test_bad_settings_are_refused(self):
        set_up_user()
        for part, data in (("visa", {"country": "US", "authorized": "yes"}), ("filters", {"boards": "https://linkedin.com/jobs"}),
                           ("limits", {"daily_limit": "50"}), ("answer", {"category": "salary"})):
            with self.subTest(part):
                self.assertEqual(self.client.post(f"/settings/{part}/", data).status_code, 400)
        self.assertEqual(Config.load().boards, "demo:practice")

    @override_settings(DASHBOARD_PASSWORD="secret-password")
    def test_password(self):
        for path in ("/", "/settings/", "/file/1/resume/", "/app/1/"):
            self.assertEqual(self.client.get(path).status_code, 302, path)
        self.assertEqual(self.client.post("/settings/limits/", {}).url, "/sign-in/")
        self.assertEqual(self.client.get("/queue/", headers={"hx-request": "true"}).status_code, 401)
        self.assertEqual(self.client.get("/healthz").content, b"ok")
        with mock.patch("agent.middleware.time.sleep"):
            self.assertEqual(self.client.post("/sign-in/", {"password": "no"}).status_code, 401)
        self.assertEqual(self.client.get("/").status_code, 302)
        self.assertEqual(self.client.post("/sign-in/", {"password": "secret-password", "next": "/queue/"}).url, "/queue/")
        self.assertContains(self.client.get("/"), "Sign out")
        for bad in ("https://evil.example", "//evil.example", "/\\\\evil.example"):
            self.assertEqual(self.client.post("/sign-in/", {"password": "secret-password", "next": bad}).url, "/")
        with override_settings(DASHBOARD_PASSWORD="another-password"):
            self.assertEqual(self.client.get("/").status_code, 302)
        self.client.post("/sign-out/")
        self.assertEqual(self.client.get("/").status_code, 302)

    @override_settings(AGENT_HERE=False)
    def test_dashboard_only(self):
        body = self.client.get("/").content.decode()
        self.assertIn("Agent off", body)
        self.assertNotIn("/control/start/", body)

    def test_list_and_details_show_the_same_cost(self):
        j = Job.objects.create(source="x", board="x", external_id="1", company="C", title="T", url="https://x", apply_url="https://x")
        a = Application.objects.create(job=j, status="ready")
        AICall.objects.create(step="score", model="x", job=j, cost=Decimal("0.10"))
        AICall.objects.create(step="resume", model="x", application=a, cost=Decimal("0.23"))
        body = self.client.get("/queue/").content.decode()
        self.assertIn("$0.33", body)
        self.assertIn("Cost $0.330", body)

    def test_log_shows_the_stage_and_job(self):
        j = Job.objects.create(source="x", board="x", external_id="1", company="Acme", title="Data <b>Engineer", url="https://x", apply_url="https://x")
        app = Application.objects.create(job=j, status="working", claimed_at=timezone.now())
        with activity.doing("write_letter", application=app, sent="<script>x\x00"):
            body = self.client.get("/log/").content.decode()
            self.assertIn("Writing the cover letter</b> for <b>Data &lt;b&gt;Engineer</b>, Acme", body)
            marks = {r["key"]: r["mark"] for g in activity.flow(activity.now()) for r in g["rows"]}
            self.assertEqual((marks["write_resume"], marks["write_letter"], marks["fact_check"], marks["search"]), ("done", "now", "", ""))
            v = body.split("log/live/?v=")[1].split('"')[0]
            self.assertEqual(self.client.get(f"/log/live/?v={v}").status_code, 204)
        self.assertContains(self.client.get(f"/log/live/?v={v}"), 'id="lines" hx-swap-oob="true"')
        self.assertEqual(activity.now()["stage"], "write_letter")  # between two steps, the job is still shown
        Application.objects.update(status="ready", claimed_at=None)
        self.assertIsNone(activity.now())
        page = self.client.get(f"/log/{Activity.objects.get().pk}/", headers={"hx-request": "true"}).content.decode()
        self.assertIn("&lt;script&gt;x", page)

    def test_log_forgets_and_recovers(self):
        for days, state in ((31, "done"), (0, "running")):
            Activity.objects.create(stage="score", state=state, created_at=timezone.now() - timedelta(days=days))
        self.client.get("/log/")
        activity.interrupted()
        self.assertEqual(Activity.objects.get().state, "failed")
        with mock.patch.object(Activity, "save", side_effect=RuntimeError("disk full")), self.assertLogs("agent.services.activity"):
            with activity.doing("score"):  # a broken log never stops the work
                pass

    def test_job_text_is_escaped(self):
        j = Job.objects.create(source="x", board="x", external_id="1", company="<script>alert(1)</script>", title="T",
                               description="<img src=x onerror=1>", url="https://x", apply_url="https://x")
        a = Application.objects.create(job=j)
        body = self.client.get(f"/app/{a.pk}/").content.decode()
        self.assertNotIn("<script>alert", body)
        self.assertNotIn("<img src=x", body)

    def test_sample_resume_is_read_in_full(self):
        set_up_user()
        self.assertEqual(Fact.objects.filter(kind="bullet").count(), 7)
        self.assertFalse(Fact.objects.filter(found_in_resume=False).exists())

    def test_invented_fact_is_marked(self):
        from agent.services import demo_llm
        real = demo_llm._parse_resume

        def add(ctx):
            r = real(ctx)
            r.skills.append("Kubernetes")
            return r
        with mock.patch.object(demo_llm, "_parse_resume", add):
            resume.import_resume("r.txt", SAMPLE.read_bytes())
        f = Fact.objects.get(text="Kubernetes")
        self.assertEqual((f.found_in_resume, f.confirmed), (False, False))


class Stream:
    """Stands in for the SDK's stream: some events, then the message, or a broken connection."""

    def __init__(self, message, error=None):
        self.current_message_snapshot, self.error = message, error

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def __iter__(self):
        yield "event"
        if self.error:
            raise self.error

    def get_final_message(self):
        return self.current_message_snapshot


@override_settings(LLM_PROVIDER="claude")
class AI(TestCase):
    """The Claude client, with the network replaced."""

    def reply(self, text, stop="end_turn", model="claude-opus-5-6"):
        return SimpleNamespace(model=model, stop_reason=stop, content=[SimpleNamespace(type="text", text=text)],
                               usage=SimpleNamespace(input_tokens=10_000, output_tokens=2_000, cache_read_input_tokens=5_000,
                                                     cache_creation_input_tokens=None))

    def ask(self, *replies):
        with mock.patch("anthropic.Anthropic") as c:
            self.create = c.return_value.beta.messages.stream
            self.create.side_effect = [Stream(r) for r in replies]
            return llm.ask("score", "s", "u", JobScore, model="claude-opus-5-6")

    GOOD = json.dumps({"score": 80, "reasons": [], "gaps": []})

    def test_cost_is_saved(self):
        self.assertEqual(self.ask(self.reply(self.GOOD)).score, 80)
        # 10,000 x $4 + 2,000 x $20 + 5,000 x $0.20, per million
        self.assertEqual(AICall.objects.get().cost, Decimal("0.081"))
        kw = self.create.call_args.kwargs
        self.assertNotIn("temperature", kw)
        self.assertEqual(kw["output_config"]["format"]["type"], "json_schema")

    def test_log_keeps_what_was_sent_and_the_reasoning(self):
        r = self.reply(self.GOOD)
        r.content.insert(0, SimpleNamespace(type="thinking", thinking="Python matches."))
        self.ask(self.reply("{oops"), r)
        good, bad = Activity.objects.all()
        self.assertEqual((good.state, good.text, good.thinking, good.got, good.sent), ("done", "Fit 80", "Python matches.", self.GOOD, "s\n\nu"))
        self.assertEqual((good.call.cost, bad.state, bad.got), (Decimal("0.081"), "failed", "{oops"))
        self.assertEqual(self.create.call_args.kwargs["thinking"], {"type": "adaptive", "display": "summarized"})

    def test_half_an_answer_shows_while_it_is_written(self):
        seen = []
        real = activity.show

        def show(line):
            real(line)
            seen.append(self.client.get("/log/").content.decode())

        with mock.patch.object(activity, "show", show):
            self.ask(self.reply('{"score": 80, "reasons": ["Uses <Pyth'), self.reply(self.GOOD))
        self.assertIn("score: 80\nreasons:\n  - Uses &lt;Pyth<i class", seen[0])
        self.assertIn("writing now", seen[0])
        v = self.client.get("/log/chat/").content.decode().split("?v=")[1].split('"')[0]
        self.assertEqual(self.client.get(f"/log/chat/?v={v}").status_code, 204)

    def test_broken_connection_is_paid_for_and_retried_once(self):
        import httpx2
        cut = lambda: Stream(self.reply("half an answer"), httpx2.RemoteProtocolError("cut"))
        with mock.patch("anthropic.Anthropic") as c:
            c.return_value.beta.messages.stream.side_effect = [cut(), Stream(self.reply(self.GOOD)), cut(), cut()]
            self.assertEqual(llm.ask("score", "s", "u", JobScore, model="claude-opus-5-6").score, 80)
            with self.assertRaises(llm.AIUnavailable):
                llm.ask("score", "s", "u", JobScore, model="claude-opus-5-6")
        self.assertEqual(AICall.objects.filter(cost__gt=0).count(), 4)

    def test_bad_answers_are_paid_for_and_retried_once(self):
        self.assertEqual(self.ask(self.reply("{oops"), self.reply(self.GOOD)).score, 80)
        self.assertEqual(AICall.objects.count(), 2)
        for stop in ("refusal", "max_tokens"):
            with self.assertRaises(llm.AIError):
                self.ask(self.reply(self.GOOD, stop), self.reply(self.GOOD, stop))

    def test_facts_form_keeps_ticks(self):
        a, b, c = (Fact.objects.create(kind="skill", text=t) for t in ("Go", "SQL", "Rust"))
        # Deleting one fact keeps the ticks and edits that were not saved yet.
        self.client.post("/settings/facts/", {"all_facts": "1", f"ok-{a.id}": "on", f"text-{a.id}": "Golang", "delete": c.id})
        self.assertEqual(list(Fact.objects.order_by("id").values_list("text", "confirmed")), [("Golang", True), ("SQL", False)])
        self.client.post("/settings/facts/", {"all_facts": "1", f"ok-{a.id}": "on", f"ok-{b.id}": "on"})
        self.assertFalse(Fact.objects.filter(confirmed=False).exists())
        # A request without the form's facts never unticks anything.
        self.client.post("/settings/facts/", {"delete": b.id})
        self.assertTrue(Fact.objects.get().confirmed)

    def test_missing_key_is_explained(self):
        with mock.patch("anthropic.Anthropic") as c:
            c.return_value.beta.messages.stream.side_effect = TypeError("Could not resolve authentication method.")
            r = self.client.post("/settings/resume/", {"resume": SAMPLE.open("rb")})
        self.assertContains(r, "No Claude API key is set", status_code=400)

    def test_spending_limit(self):
        AICall.objects.create(step="x", model="x", cost=25)
        with self.assertRaises(llm.SpendLimitReached):
            self.ask(self.reply(self.GOOD))
        self.create.assert_not_called()


class Feeds(TestCase):
    def test_board_links(self):
        for line, want in {"https://boards.greenhouse.io/acme": ("greenhouse", "acme"),
                           "https://job-boards.greenhouse.io/acme/jobs/1": ("greenhouse", "acme"),
                           "https://jobs.lever.co/acme/abc": ("lever", "acme"), "https://jobs.ashbyhq.com/Acme%20Inc": ("ashby", "Acme%20Inc"),
                           "ashby:acme": ("ashby", "acme")}.items():
            self.assertEqual(feeds.parse_board(line), want)
        for bad in ("https://linkedin.com/x", "acme", "greenhouse:", "demo:x"):
            with self.assertRaises(ValueError, msg=bad):
                feeds.parse_board(bad)

    # Job sites have their own tests in test_sources.
    def test_one_dead_board_does_not_stop_the_rest(self):
        def handler(r):
            if "dead" in r.url.path:
                return httpx.Response(404)
            return httpx.Response(200, json={"jobs": [{"id": 1, "title": "Engineer", "location": {"name": "Berlin"}, "content": "&lt;p&gt;Hi &amp;amp; bye&lt;/p&gt;"}]})
        Config.objects.create(pk=1, all_companies=False, related_titles=False, use_jobright=False, boards="greenhouse:dead\ngreenhouse:acme")
        client = httpx.Client(transport=httpx.MockTransport(handler))
        with mock.patch("httpx.Client", return_value=client):
            new, problems = feeds.discover()
        self.assertEqual((new, len(problems)), (1, 1))
        j = Job.objects.get()
        self.assertEqual((j.country, j.description), ("DE", "Hi & bye"))

    def test_other_roles_are_counted_but_not_saved(self):
        jobs = [{"id": i, "title": t, "location": {"name": "Austin, TX"}, "content": "x"} for i, t in enumerate(["Data Engineer", "Chef", "Barista"])]
        Config.objects.create(pk=1, all_companies=False, related_titles=False, use_jobright=False, boards="greenhouse:acme", target_titles="data engineer")
        client = lambda **kw: real(transport=httpx.MockTransport(lambda r: httpx.Response(200, json={"jobs": jobs})))
        real = httpx.Client
        with mock.patch("httpx.Client", client):
            self.assertEqual(feeds.discover(), (1, []))
            self.assertEqual(Activity.objects.get().text, "1 of 1 companies: 3 open jobs, 1 match your roles and places, 1 new")
            jobs.pop(0)
            feeds.discover()
        self.assertEqual(Job.objects.get().status, "closed")

    def test_all_companies(self):
        self.assertGreater(len(feeds.ALL_BOARDS), 1500)
        self.assertEqual([":".join(feeds.parse_board(x)) for x in feeds.ALL_BOARDS], feeds.ALL_BOARDS)
        asked = []

        def reply(r):
            asked.append(r.url.path)
            if "/dead/" in r.url.path:
                return httpx.Response(404)
            job = {"id": 1, "title": "Data Engineer " + "x" * 900, "location": {"name": "Austin, TX"}}
            return httpx.Response(200, json={**job, "content": "Text"} if r.url.path.endswith("/1") else {"jobs": [job]})
        real = httpx.Client
        Config.objects.create(pk=1, related_titles=False, find_companies=False, use_jobright=False, target_titles="data engineer")
        with mock.patch.object(feeds, "ALL_BOARDS", ["greenhouse:acme", "greenhouse:dead"]), \
                mock.patch("httpx.Client", lambda **kw: real(transport=httpx.MockTransport(reply))):
            self.assertEqual(feeds.discover(), (1, []))
            self.assertIn("1 companies did not answer", Activity.objects.first().text)
            feeds.discover()  # a known job's text is not fetched or lost
            self.assertEqual((sum(p.endswith("/1") for p in asked), Job.objects.get().description), (1, "Text"))
            self.client.post("/settings/filters/", {"target_titles": "chef", "jobright_lists": ""})
        self.assertFalse(Config.load().all_companies)
