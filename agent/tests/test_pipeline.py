"""Real Chromium against the practice site."""
import threading
import time
from datetime import timedelta
from unittest import mock

from django.db import connection
from django.test import TransactionTestCase
from django.utils import timezone
from pypdf import PdfReader

from agent.models import Activity, Application, Config, Fact, Job, VisaAnswer
from agent.services import browser as web
from agent.services import demo_llm, pipeline, schemas
from demo_site.server import RECEIVED

from .base import DemoSite, set_up_user

S = Application.Status


class Case(DemoSite, TransactionTestCase):
    def setUp(self):
        super().setUp()
        set_up_user()

    def cfg(self, **kw):
        Config.objects.filter(pk=1).update(**kw)

    def app(self, key):
        return Application.objects.select_related("job").get(job__external_id=key)

    def search(self, *keep):
        pipeline.search_and_score()
        if keep:
            Job.objects.exclude(external_id__in=keep).update(status="skipped")
        pipeline.queue_matches()

    def drain(self):
        n = 0
        while pipeline.work_once():
            n += 1
            self.assertLess(n, 40, "worker is looping")

    def prepare(self, *keys):
        self.search(*keys)
        self.drain()


class DryRun(Case):
    def test_dry_run_of_everything(self):
        self.prepare()
        got = {a.job.external_id: (a.status, a.block_kind) for a in Application.objects.select_related("job")}
        self.assertEqual(got, {
            "greenhouse": (S.READY, ""), "lever": (S.READY, ""), "ashby": (S.READY, ""), "unclear": (S.READY, ""),
            "legal": (S.NEEDS_YOU, "question"), "germany": (S.NEEDS_YOU, "question"), "captcha": (S.NEEDS_YOU, "captcha"),
            "login": (S.NEEDS_YOU, "login"), "closed": (S.FAILED, "closed")})
        self.assertEqual(RECEIVED, [])
        # Blocked before paying to write anything.
        for key in ("legal", "germany", "captcha"):
            self.assertFalse(self.app(key).ai_calls.filter(step__in=["resume", "letter"]).exists())
        self.assertFalse(Job.objects.filter(external_id="sales").exists())  # not one of the target roles
        self.assertIn("Fit score", Job.objects.get(external_id="ml").skip_reason)
        a = self.app("greenhouse")
        text = PdfReader(a.resume_file).pages[0].extract_text()
        self.assertIn("Alex Rivera", text)
        self.assertIn("Northwind Payments", text)
        self.assertNotIn("Kubernetes", text)
        self.assertIn("Kubernetes", [g["text"] for g in a.gaps])
        self.assertTrue(a.fact_check["ok"])
        page = self.client.get(f"/app/{a.pk}/")
        for line in (a.resume["summary"]["text"], a.resume["letter"][0]["text"]):
            self.assertContains(page, line)
        # The log tells the same story, in the order of the flow map.
        self.assertEqual(list(Activity.objects.filter(job=a.job).order_by("id").values_list("stage", flat=True)), [
            "score", "queue", "pick", "check_form", "check_form", "write_resume", "write_letter", "fact_check", "make_documents", "fill_form", "review"])
        self.assertFalse(Activity.objects.filter(state="running").exists())
        self.assertEqual(Activity.objects.filter(job=self.app("captcha").job).first().state, "stopped")


class Sending(Case):
    def test_live_send_on_all_three_forms(self):
        self.cfg(live_mode=True, require_approval=False)
        self.prepare("greenhouse", "lever", "ashby")
        self.assertEqual(sorted(r["job"] for r in RECEIVED), ["ashby", "greenhouse", "lever"])
        for r in RECEIVED:
            with self.subTest(r["job"]):
                f = r["form"]
                self.assertEqual((f["auth"], f["visa"]), ("Yes", "No"))
                self.assertEqual(f["email"], "alex.rivera@example.com")
                self.assertTrue(f["resume"]["pdf"])
                self.assertFalse(f.get("website_url"), "filled a hidden bot trap")
                self.assertNotIn("marketing", f)
        self.assertEqual(Application.objects.filter(status=S.CONFIRMED, submitted_at__isnull=False).count(), 3)

    def test_waits_for_approval(self):
        self.cfg(live_mode=True)
        self.prepare("greenhouse")
        self.assertEqual((self.app("greenhouse").status, RECEIVED), (S.READY, []))
        self.client.post(f"/app/{self.app('greenhouse').pk}/approve/")
        self.drain()
        self.assertEqual((self.app("greenhouse").status, len(RECEIVED)), (S.CONFIRMED, 1))

    def test_dry_run_ignores_approval(self):
        self.prepare("greenhouse")
        self.client.post(f"/app/{self.app('greenhouse').pk}/approve/")
        self.assertEqual(self.app("greenhouse").status, S.READY)
        Application.objects.update(status=S.APPROVED)
        self.drain()
        self.assertEqual(RECEIVED, [])


class SendOnce(Case):
    def test_no_confirmation_is_never_resent(self):
        self.cfg(live_mode=True, require_approval=False)
        self.prepare("unclear")
        a = self.app("unclear")
        self.assertEqual((a.status, len(RECEIVED)), (S.UNCONFIRMED, 1))
        for action in ("retry", "approve", "answer"):
            self.client.post(f"/app/{a.pk}/{action}/")
        Application.objects.filter(pk=a.pk).update(status=S.APPROVED)  # even if the status were wrong
        self.drain()
        a.status = S.WORKING
        a.save()
        with web.session() as b:
            pipeline.submit(a, b)
        self.assertEqual(len(RECEIVED), 1)

    def test_crash_after_click(self):
        self.cfg(live_mode=True, require_approval=False)

        def crash(page, before_click):
            before_click()
            web.submit_button(page).click()
            page.wait_for_timeout(500)
            raise RuntimeError("browser died")

        with mock.patch.object(web, "press_submit", crash):
            self.prepare("greenhouse")
        self.assertEqual((self.app("greenhouse").status, len(RECEIVED)), (S.UNCONFIRMED, 1))
        self.drain()
        self.assertEqual(len(RECEIVED), 1)

    def test_stops_a_site_after_three_failures(self):
        self.search()
        broken = mock.patch.object(web, "open_form", side_effect=web.Blocked("site", "Site changed"))
        with broken as calls:
            self.drain()
            self.assertEqual(calls.call_count, 3)
        self.assertIn("Stopped using demo", Config.load().notice)
        self.client.post(f"/app/{Application.objects.filter(status=S.FAILED).first().pk}/retry/")
        self.assertEqual(pipeline.stopped_sources(), [])

    def test_power_loss_after_click(self):
        self.prepare("greenhouse", "lever")
        old = timezone.now() - timedelta(hours=1)
        Application.objects.filter(job__external_id="greenhouse").update(status=S.SUBMITTING, intent_at=old, claimed_at=old)
        Application.objects.filter(job__external_id="lever").update(status=S.WORKING, claimed_at=old)
        pipeline.recover()
        self.assertEqual((self.app("greenhouse").status, self.app("lever").status), (S.UNCONFIRMED, S.QUEUED))

    def test_two_workers_only_one_can_submit(self):
        self.cfg(live_mode=True)
        self.prepare("greenhouse")
        Application.objects.update(status=S.WORKING)
        wins, gate = [], threading.Barrier(5)

        def go():
            a = Application.objects.select_related("job").get()
            gate.wait()
            try:
                pipeline._claim_submit(a)
                wins.append(1)
            except web.Blocked:
                pass
            finally:
                connection.close()

        ts = [threading.Thread(target=go) for _ in range(5)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        self.assertEqual(len(wins), 1)


class Limits(Case):
    def test_daily_limit_and_cooldown(self):
        self.cfg(live_mode=True, require_approval=False, daily_limit=1)
        self.prepare("greenhouse")
        Job.objects.filter(external_id="lever").update(status="matched", fit_score=80)
        pipeline.queue_matches()
        self.drain()
        self.assertEqual((len(RECEIVED), self.app("lever").status), (1, S.APPROVED))
        self.cfg(daily_limit=10)
        Job.objects.filter(external_id="ashby").update(company="FABRIKAM", status="matched")
        Job.objects.exclude(external_id="ashby").update(status="skipped")
        pipeline.queue_matches()
        self.drain()
        self.assertEqual(sorted(r["job"] for r in RECEIVED), ["greenhouse", "lever"])
        self.assertIn("less than 15 days", self.app("ashby").block_reason)

    def test_changed_visa_answer_blocks_old_preparation(self):
        self.cfg(live_mode=True)
        self.prepare("greenhouse")
        a = self.app("greenhouse")
        Application.objects.update(status=S.APPROVED)
        self.client.post("/settings/visa/", {"country": "US", "authorized": "yes", "needs_now": "no", "needs_future": "yes"})
        self.assertEqual(self.app("greenhouse").status, S.QUEUED)
        Application.objects.update(status=S.APPROVED)  # as if a worker had already taken it
        self.drain()
        self.assertEqual(RECEIVED, [])
        a = self.app("greenhouse")
        self.assertEqual(a.status, S.READY)
        self.assertEqual([v["value"] for k, v in a.answers.items() if "sponsorship" in k], ["Yes"])


class Unblocking(Case):
    def test_user_answers_unblock_a_form(self):
        self.prepare("legal", "germany")
        a = self.app("legal")
        self.assertEqual(len(a.pending), 2)
        self.client.post(f"/app/{a.pk}/answer/", {p["key"]: p["options"][0] for p in a.pending})
        self.client.post("/settings/visa/", {"country": "DE", "authorized": "no", "needs_now": "no", "needs_future": "yes"})
        self.drain()
        self.assertEqual((self.app("legal").status, self.app("germany").status), (S.READY, S.READY))
        self.assertEqual(self.app("legal").answers["ai_policy_for_application"]["value"], "Yes")

    def test_false_claims_get_one_rewrite_then_stop(self):
        real, tries = demo_llm._letter, []

        def lying(ctx):
            tries.append(ctx["problems"])
            r = real(ctx)
            r.cover_letter.append(schemas.Line(text="I have run Kubernetes for 9 years.", fact_ids=[]))
            return r

        with mock.patch.object(demo_llm, "_letter", lying):
            self.prepare("greenhouse")
        a = self.app("greenhouse")
        self.assertEqual((a.status, a.block_kind, len(tries)), (S.NEEDS_YOU, "facts", 2))
        self.assertTrue(tries[1])
        self.assertFalse(a.resume_file)
        self.client.post(f"/app/{a.pk}/cut/")
        self.drain()
        a = self.app("greenhouse")
        self.assertEqual(a.status, S.READY)
        self.assertNotIn("Kubernetes", a.cover_letter)

    def test_pause_stops_sending(self):
        self.cfg(live_mode=True, require_approval=False)
        self.search("greenhouse")
        real = pipeline._claim_submit

        def paused_late(app):
            self.cfg(paused=True)
            real(app)

        with mock.patch.object(pipeline, "_claim_submit", paused_late):
            self.drain()
        self.assertEqual(RECEIVED, [])
        self.assertIsNone(self.app("greenhouse").intent_at)

    def test_only_known_sites_open(self):
        for url in ("http://jobs.lever.co/x", "https://evil.example/lever.co", "https://lever.co.evil.example/", "file:///etc/passwd"):
            self.assertFalse(web.allowed(url), url)
        self.assertTrue(web.allowed("https://jobs.lever.co/acme/1/apply"))
        self.assertEqual(VisaAnswer.objects.count(), 1)


class FindOnly(Case):
    def test_finds_scores_and_queues_without_applying(self):
        self.cfg(score_batch=3)
        self.assertEqual(self.client.post("/control/find/").url, "/log/")
        for _ in range(100):
            if Activity.objects.filter(stage="queue").exists() and not pipeline.finding.locked():
                break
            time.sleep(0.05)
        kept = Job.objects.filter(status="new")
        self.assertEqual(Job.objects.exclude(fit_score=None).count(), 3)
        self.assertRegex(Activity.objects.filter(stage="score").first().text, r"3 scored, \d good matches. \d+ wait for the next search")
        self.assertFalse(Job.objects.filter(external_id="sales").exists())
        self.assertGreater(Application.objects.count(), 0)
        self.assertEqual((set(Application.objects.values_list("status", "step")), RECEIVED), ({("queued", "")}, []))  # nothing prepared or sent
        self.assertContains(self.client.get("/funnel/?show=kept"), "Kept, not scored yet", count=kept.count())
        Fact.objects.update(confirmed=False)
        pipeline.find_jobs()
        self.assertIn("confirm your resume facts", Activity.objects.filter(stage="score").first().text)
        self.cfg(target_titles="")
        self.assertEqual(self.client.post("/control/find/").status_code, 400)
