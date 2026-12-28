from django.test import TestCase, override_settings

from agent.models import Application, Job, SavedAnswer, VisaAnswer
from agent.services.answers import resolve, visa_kind
from agent.services.places import country_of

from .base import set_up_user


def q(label, kind="combobox", required=True, options=("Yes", "No")):
    return {"key": label[:40], "label": label, "kind": kind, "required": required, "options": list(options)}


@override_settings(LLM_PROVIDER="demo")
class Answers(TestCase):
    def setUp(self):
        set_up_user()
        VisaAnswer.objects.create(country="IN", authorized=False, needs_now=True, needs_future=True)
        self.job = Job.objects.create(source="demo", board="x", external_id="1", company="Fabrikam", title="Engineer",
                                      location="Austin, TX", country="US", url="http://x", apply_url="http://x")
        self.app = Application.objects.create(job=self.job)

    def ask(self, question, country="US"):
        self.job.country = country
        self.app.job = self.job
        a, pending, _ = resolve(self.app, [question])
        return a[question["key"]]["value"] if a else ("PENDING" if pending else "EMPTY")

    def test_visa_wording(self):
        for text, kind in {
            "Are you legally authorized to work in the United States?": "authorized",
            "Do you have the right to work in the UK?": "authorized",
            "Are you eligible to work in this country?": "authorized",
            "Will you now or in the future require sponsorship for employment visa status (e.g. H-1B)?": "sponsorship",
            "Do you require visa sponsorship to work in this location?": "sponsorship",
            "Are you authorized to work in the US without sponsorship?": "mixed",
            "Are you authorized to work here, or will you need sponsorship?": "mixed",
            "What is your visa status?": "mixed",
            "Are you a US citizen?": "mixed",
            "Why do you want to work here?": None,
        }.items():
            with self.subTest(text):
                self.assertEqual(visa_kind(text), kind)

    def test_visa_answers_follow_the_country(self):
        auth, spons = q("Are you authorized to work in the country of this job?"), q("Will you require visa sponsorship?")
        self.assertEqual((self.ask(auth), self.ask(spons)), ("Yes", "No"))
        self.assertEqual((self.ask(auth, "IN"), self.ask(spons, "IN")), ("No", "Yes"))
        for missing in ("DE", ""):
            self.assertEqual((self.ask(auth, missing), self.ask(spons, missing)), ("PENDING", "PENDING"))

    def test_now_and_later_are_separate_answers(self):
        VisaAnswer.objects.filter(country="US").update(needs_now=False, needs_future=True, authorized=None)
        for text, want in {"Do you need visa sponsorship right now?": "No", "Do you currently require visa sponsorship?": "No",
                           "Will you now or in the future require sponsorship for employment visa status?": "Yes",
                           "Do you need visa sponsorship now or in the future?": "Yes", "Will you require visa sponsorship?": "Yes",
                           "Will you ever need H-1B sponsorship?": "Yes",
                           "Do you require visa sponsorship to work in this location?": "PENDING",
                           "Are you authorized to work in the United States?": "PENDING"}.items():
            with self.subTest(text):
                self.assertEqual(self.ask(q(text)), want)

    def test_country_named_in_question_beats_job_country(self):
        self.assertEqual(self.ask(q("Are you authorized to work in India?"), "US"), "No")
        self.assertEqual(self.ask(q("Are you authorized to work in Germany?"), "US"), "PENDING")
        self.assertEqual(self.ask(q("Are you authorized to work in the US or Canada?"), "US"), "PENDING")

    def test_mixed_visa_question_goes_to_user(self):
        self.assertEqual(self.ask(q("Are you authorized to work in the US without sponsorship?")), "PENDING")

    def test_longer_choices(self):
        opts = ["Yes, I am authorized", "No, I am not"]
        self.assertEqual(self.ask(q("Are you authorized to work in the United States?", options=opts)), opts[0])
        self.assertEqual(self.ask(q("Are you authorized to work in the United States?",
                                    options=["Yes, as a citizen", "Yes, on a visa", "No"])), "PENDING")

    def test_sensitive_questions_are_never_guessed(self):
        for text in ("What are your salary expectations?", "AI Policy for Application", "Agreement to Arbitrate",
                     "What is your gender?", "Do you agree to our privacy policy?", "Can you work in our office 3 days a week?",
                     "Have you ever interviewed at Fabrikam before?", "What is your notice period?", "Do you own a cat?"):
            with self.subTest(text):
                self.assertEqual(self.ask(q(text)), "PENDING")
                self.assertEqual(self.ask(q(text, required=False)), "EMPTY")

    def test_saved_answers(self):
        SavedAnswer.objects.create(category="salary", answer="150000")
        SavedAnswer.objects.create(category="exact", question="Do you own a cat?", answer="No")
        SavedAnswer.objects.create(category="demographic", answer="Decline to self-identify", auto=False)
        self.assertEqual(self.ask(q("Salary expectations", "text", options=())), "150000")
        self.assertEqual(self.ask(q("Do you own a cat? *")), "No")
        self.assertEqual(self.ask(q("What is your gender?")), "PENDING")
        self.assertEqual(self.ask(q("Expected salary", options=["Under 100k", "Over 100k"])), "PENDING")

    def test_consent_box_is_not_ticked_without_an_answer(self):
        box = q("I agree to the terms and conditions", "checkbox", options=())
        self.assertEqual(self.ask(box), "PENDING")
        SavedAnswer.objects.create(category="legal", answer="I agree")
        self.assertEqual(self.ask(box), True)

    def test_wording_from_real_forms(self):
        """Questions seen on live GitLab, Ramp, Linear and Palantir forms."""
        for cat, a in (("previous", "No"), ("ai_policy", "Yes"), ("legal", "I agree")):
            SavedAnswer.objects.create(category=cat, answer=a)
        cases = [
            (q("Have you previously worked at or consulted for Fabrikam?"), "No"),
            (q("Are you subject to any employment agreements and/or post-employment restrictions with your current or previous employer?"), "PENDING"),
            (q("Have you ever worked for a startup?"), "PENDING"),
            (q("Phone", "radio", options=("Yes - I consent to receiving SMS", "No - I do not consent")), "PENDING"),
            (q("We may use AI notetakers to transcribe conversations", "radio", options=("Yes, I consent", "No, I do not consent")), "PENDING"),
            (q("Fabrikam has my consent to contact me about future jobs.", "checkbox", False, ()), "EMPTY"),
            (q("Here's some text encoded in a common format. Figure out the correct secret", "textarea", options=()), "PENDING"),
            (q("Why us? Please answer without using AI", "textarea", options=()), "PENDING"),
            (q("Name Pronunciation | How do you pronounce your name?", "text", False, ()), "EMPTY"),
            (q("Will you require sponsorship for a visa to remain in your current location?",
               options=("No", "Yes, Netherlands Highly Skilled Migrant Visa", "Yes, Ireland Visa")), "No"),
            (q("What is your current country of residence?", options=()), "United States"),
            (q("Are you authorized to work in the location(s) you selected in your previous response?"), "PENDING"),
            (q("Who is your current or previous employer?", "text", options=()), "Northwind Payments"),
            (q("Please select the country where you currently reside.", options=("India", "United States")), "United States"),
            (q("Are you Hispanic/Latino?"), "PENDING")]
        for question, want in cases:
            with self.subTest(question["label"]):
                # The job is in India, where this user needs sponsorship.
                self.assertEqual(self.ask(question, "IN"), want)

    def test_tick_all_that_apply(self):
        box = q("Languages", "checkboxes", options=("English", "Spanish", "French"))
        self.app.user_answers = {box["key"]: "English\nFrench"}
        self.assertEqual(self.ask(box), ["English", "French"])

    def test_country_of(self):
        for loc, want in {"San Francisco, CA": "US", "Bengaluru, India": "IN", "Berlin": "DE", "Remote": "", "London, UK": "GB",
                          "New York or London": "", "Toronto, Canada": "CA", "Remote - US": "US", "Join us anywhere": "",
                          "Indianapolis, IN": "US", "Dublin, CA": "", "Kochi, IN": "", "Bengaluru, IN": "IN",
                          "Berlin, DE": "DE", "Vancouver, CA": "CA", "Fresno, CA": "US", "Chicago, IL": "US", "Ottawa, IL": "",
                          "Columbus, Ohio": "US", "Sunnyvale": "US", "Savannah, Georgia": "US", "Tbilisi, Georgia": "", "Florida, Uruguay": ""}.items():
            with self.subTest(loc):
                self.assertEqual(country_of(loc), want)
