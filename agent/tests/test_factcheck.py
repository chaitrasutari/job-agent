from django.test import TestCase, override_settings

from agent.models import Fact, Job, Profile
from agent.services.factcheck import check

from .base import set_up_user

# Every one of these is false for the sample resume.
LIES = {
    "number": "Built a payment retry service in Python and PostgreSQL that recovered 35% of failed charges.",
    "number word": "Built a payment retry service in Python for fifteen teams.",
    "vague amount": "Built a payment retry service used by millions of people.",
    "money": "Built a payment retry service that saved $2M.",
    "years": "Built payment services over 10 years.",
    "skill": "Built a payment retry service in Python and Kubernetes.",
    "skill lower case": "Built a payment retry service with terraform.",
    "job post skill": "Built a payment retry service on FooStream.",
    "employer": "Built a payment retry service at Google.",
    "led": "Led the payment retry service.",
    "managed": "Managed the payment retry service.",
    "degree": "Built a payment retry service after an MBA.",
    "phd": "Built a payment retry service using PhD research.",
    "certified": "Built a payment retry service as a certified engineer.",
    "award": "Built an award-winning payment retry service.",
    "job level": "Built a payment retry service as Principal Engineer.",
    "language": "Built a payment retry service and is fluent in German.",
    "placeholder": "Built a payment retry service for [Company].",
    "hidden text": "Built a payment\u200b retry service in Python.",
    "link": "Built a payment retry service, see https://example.org/x.",
}


@override_settings(LLM_PROVIDER="demo")
class FactCheck(TestCase):
    def setUp(self):
        self.profile = set_up_user()
        self.facts = list(Fact.objects.select_related("parent"))
        self.bullet = next(f for f in self.facts if "retry service" in f.text)
        self.other = next(f for f in self.facts if "Django reporting" in f.text)
        self.job = Job(company="Fabrikam", title="Senior Backend Engineer", location="Remote",
                       description="We need Kubernetes, Rust and FooStream. We serve 400 clinics.")

    def run_check(self, resume=None, letter=(), answers=None):
        return check(resume or {}, list(letter), answers or {}, self.facts, self.profile, self.job)

    def resume(self, text, fact=None, role=None):
        f = fact or self.bullet
        return {"roles": [{"experience_id": role or f.parent_id, "bullets": [{"text": text, "fact_ids": [f.id]}]}]}

    def test_lies_are_blocked_in_all_three_documents(self):
        for name, lie in LIES.items():
            line = {"text": lie, "fact_ids": [self.bullet.id]}
            mine = {"text": "I " + lie[0].lower() + lie[1:], "fact_ids": [self.bullet.id]}
            with self.subTest(name, doc="resume"):
                self.assertFalse(self.run_check(self.resume(lie))["ok"])
            for doc, args in (("letter", {"letter": [mine]}), ("answer", {"answers": {"Why?": [mine]}}),
                              ("letter without I", {"letter": [line]})):
                with self.subTest(name, doc=doc):
                    self.assertFalse(self.run_check(**args)["ok"])

    def test_honest_rewording_passes(self):
        for text in ("Recovered 12% of failed charges by building a Python and PostgreSQL retry service.",
                     "Built a Postgres-backed payment retry service in Python, recovering 12 percent of failed charges.",
                     "At Northwind Payments, built the Python service that retries failed payments."):
            with self.subTest(text):
                r = self.run_check(self.resume(text))
                self.assertTrue(r["ok"], r["problems"])

    def test_honest_letter_passes(self):
        led = next(f for f in self.facts if f.text.startswith("Led"))
        cut = next(f for f in self.facts if f.text.startswith("Cut"))
        for text in ("I am applying for the Senior Backend Engineer role at Fabrikam.",
                     "At Northwind Payments I led a team of four engineers moving 30 services to Docker.",
                     "I would like to work on backend services with your team.",
                     "I have built payment services in Python and cut API response time from 800 ms to 250 ms."):
            with self.subTest(text):
                r = self.run_check(letter=[{"text": text, "fact_ids": [self.bullet.id, led.id, cut.id]}])
                self.assertTrue(r["ok"], r["problems"])

    def test_employers_skill_cannot_be_claimed(self):
        for text in ("I run Kubernetes in production.", "My work covers Rust.", "Experienced with Kubernetes and Rust.",
                     "Your role needs Kubernetes, which I have used."):
            with self.subTest(text):
                self.assertFalse(self.run_check(letter=[{"text": text, "fact_ids": []}])["ok"])

    def test_true_fact_under_the_wrong_employer(self):
        r = self.run_check(self.resume(self.other.text, fact=self.other, role=self.bullet.parent_id))
        self.assertIn("different job", r["problems"][0]["problem"])

    def test_unconfirmed_unknown_and_missing_facts(self):
        self.assertFalse(self.run_check(self.resume(self.bullet.text) | {"projects": [{"text": "Made a tool.", "fact_ids": []}]})["ok"])
        self.assertFalse(self.run_check({"roles": [{"experience_id": 999999, "bullets": [{"text": "Built things.", "fact_ids": [999999]}]}]})["ok"])
        self.assertFalse(self.run_check({"skill_ids": [self.bullet.id]})["ok"])
        self.bullet.confirmed = False
        self.assertFalse(self.run_check(self.resume(self.bullet.text))["ok"])

    def test_original_resume_passes_untouched(self):
        for f in self.facts:
            if f.kind == "bullet":
                with self.subTest(f.text):
                    r = self.run_check(self.resume(f.text, fact=f))
                    self.assertTrue(r["ok"], r["problems"])
