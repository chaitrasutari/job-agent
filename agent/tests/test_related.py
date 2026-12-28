"""Related job titles, and companies missing from the built-in list."""
import json
from datetime import timedelta
from decimal import Decimal
from unittest import mock

import anthropic
import httpx
import httpx2
from django.test import TestCase, override_settings
from django.utils import timezone

from agent.models import AICall, Activity, Board, CompanyBoard, Config, Fact, Job, Sponsor, TitleMatch
from agent.services import companies, feeds, pipeline, sponsorship, titles
from agent.services.llm import AIError, AIUnavailable
from agent.services.places import in_country
from agent.services.schemas import BestTitle, BestTitles, TitlePicks


class Reader:
    """Stands in for the AI: knows some titles, and remembers what it was asked."""
    def __init__(self, yes=(), maybe=(), cost="0.01"):
        self.yes, self.maybe, self.cost, self.asked = yes, maybe, cost, []

    def __call__(self, step, system, user, schema, *, context, **kw):
        self.asked.append(context["titles"])
        AICall.objects.create(step=step, model=kw["model"], cost=self.cost)
        pick = lambda names: [i for i, t in enumerate(context["titles"], 1) if t in names]
        return TitlePicks(yes=pick(self.yes) + [999], maybe=pick(self.maybe))


def mock_web(handler):
    real = httpx.Client
    return mock.patch("httpx.Client", lambda **kw: real(transport=httpx.MockTransport(handler)))


def patched(reader):
    return mock.patch("agent.services.titles.ask", reader)


@override_settings(LLM_PROVIDER="demo")
class Titles(TestCase):
    def setUp(self):
        self.cfg = Config.objects.create(pk=1, all_companies=False, use_jobright=False, use_foorilla=False, target_titles="data engineer", boards="greenhouse:acme")

    def test_first_part(self):
        for title, want in {"Senior Data Engineer II, Payments (Remote)": "data engineer", "Member of Technical Staff": "member of technical staff",
                            "Sr. Analytics Engineer - Growth": "analytics engineer", "Manager, Data": "manager", "Senior": "senior",
                            "(Remote) Chef": "chef", "Full-stack Engineer": "full-stack engineer"}.items():
            self.assertEqual(titles._head(title), want)

    def test_each_title_is_paid_for_once_and_unclear_ones_are_read_whole(self):
        ai = Reader(yes=["analytics engineer", "manager, data platform"], maybe=["manager"])
        wanted = ["Analytics Engineer", "Senior Analytics Engineer, Growth", "Chef", "Manager, Data Platform", "Manager, Kitchen"]
        with patched(ai):
            self.assertEqual(titles.judge(wanted, self.cfg), [])
            self.assertEqual(ai.asked, [["analytics engineer", "chef", "manager"], ["manager, data platform", "manager, kitchen"]])
            self.assertEqual([titles.verdict(t, self.cfg) for t in wanted], ["yes", "yes", "no", "yes", "no"])
            titles.judge(wanted, Config.load())
            self.assertEqual(len(ai.asked), 2)
            changed = Config.load()
            changed.target_titles = "chef"
            titles.judge(["Chef de Partie"], changed)
        self.assertEqual(TitleMatch.objects.count(), 1)  # the old roles' answers are gone
        line = Activity.objects.order_by("id").first()
        self.assertEqual((line.text, line.spent), ("5 titles read, 2 related to your roles", Decimal("0.02")))
        self.assertContains(self.client.get("/log/"), '<td class="num">$0.020</td>', html=True)

    def test_daily_limit_and_missing_key_stop_the_reading_but_not_the_search(self):
        self.cfg.search_budget = Decimal("0.02")
        ai = Reader()
        with patched(ai), mock.patch.object(titles, "BATCH", 1):
            self.assertIn("daily limit", titles.judge(["A", "B", "C"], self.cfg)[0])
            self.assertEqual(len(ai.asked), 1)
        off = mock.Mock(side_effect=AIUnavailable("No key"))
        cfg = Config.load()
        with patched(off), mock.patch.object(titles, "BATCH", 1):
            AICall.objects.all().delete()
            self.assertIn("No key", titles.judge(["D", "E"], cfg)[0])
            self.assertEqual(titles.judge(["F"], cfg), [])  # said once
        self.assertEqual((off.call_count, titles.verdict("D", cfg)), (1, ""))

    def test_only_the_best_related_titles_are_kept(self):
        names = [f"role {i:02}" for i in range(30)]
        TitleMatch.objects.bulk_create([TitleMatch(roles=titles._roles(self.cfg), title=t, verdict="yes") for t in [*names, "lead data engineer", "=role 07, data"]])
        Fact.objects.create(kind="experience", title="Analyst", employer="Secret Inc", confirmed=True)
        Fact.objects.create(kind="skill", text="dbt", confirmed=True)
        Fact.objects.create(kind="skill", text="Unchecked", confirmed=False)
        sent = []

        def ai(step, system, user, schema, *, context, **kw):
            sent.append(user)
            at = {t: i for i, t in enumerate(context["titles"], 1)}
            return BestTitles(best=[BestTitle(text="Role 7", numbers=[at["role 07"], at["role 07, data"], 999])]
                              + [BestTitle(text=t, numbers=[at[t]]) for t in names])  # too many, and one twice
        new = Job.objects.create(source="x", board="x", external_id="1", company="C", title="Role 29", url="http://x", apply_url="http://x")
        self.cfg.sponsor_filter = "any"
        with patched(ai):
            self.assertEqual(titles.choose(self.cfg), [])
            self.assertEqual(titles.choose(Config.load()), [])
            self.assertEqual(len(sent), 1)  # nothing changed, so nothing is paid for
        for cfg in (self.cfg, Config.load()):
            self.assertEqual([titles.verdict(t, cfg) for t in ("Role 07", "Senior Role 00", "Role 29", "Chef")], ["yes", "yes", "weak", ""])
        self.assertEqual((len(titles.best(self.cfg)), titles.best(self.cfg)[:2]), (titles.MOST, ["role 07", "role 00"]))
        self.assertIn("experience: Analyst\nskill: dbt", sent[0])
        for hidden in ("Secret", "Unchecked", "lead data engineer", "* "):
            self.assertNotIn(hidden, sent[0])
        pipeline.filter_new(self.cfg)
        new.refresh_from_db()
        self.assertEqual(new.skip_reason, feeds.OTHER_ROLE)
        self.assertContains(self.client.get("/settings/"), "best fit first: role 07, role 00")
        Job.objects.create(source="x", board="x", external_id="2", company="C", title="Scored one", url="http://x", apply_url="http://x", fit_score=0)
        page = self.client.get("/funnel/?show=scored")
        self.assertEqual([(x["name"], x["n"]) for x in page.context["stages"][:2]], [("Found", 2), ("Scored", 1)])
        self.assertEqual([j.title for j in page.context["jobs"]], ["Scored one"])

        TitleMatch.objects.create(roles=titles._roles(self.cfg), title="new title", verdict="yes")
        cfg = Config.load()
        with patched(mock.Mock(side_effect=AIError("Broken"))) as bad:
            self.assertIn("Broken", titles.choose(cfg)[0])
            self.assertEqual((titles.choose(cfg), bad.call_count), ([], 1))
        self.assertEqual(titles.verdict("Role 00", Config.load()), "yes")  # the earlier choice stays
        with patched(ai):
            titles.choose(Config.load())
        self.assertIn("* role 00", sent[1])

    def test_related_jobs_are_kept(self):
        names = ["Data Engineer", "Analytics Engineer", "Chef", "ETL Developer"]
        jobs = [{"id": i, "title": t, "location": {"name": "Austin, TX"}, "content": "Text"} for i, t in enumerate(names)]
        self.cfg.exclude_titles = "etl"
        self.cfg.save()
        Job.objects.create(source="ashby", board="x", external_id="1", company="C", title="Analytics Engineer", url="http://x", apply_url="http://x",
                           status="skipped", skip_reason=feeds.OTHER_ROLE)
        reply = lambda r: httpx.Response(200, json=jobs[int(r.url.path[-1])] if r.url.path[-1].isdigit() else {"jobs": jobs})
        ai = Reader(yes=["analytics engineer", "etl developer"])
        with mock_web(reply), patched(ai):
            self.assertEqual(feeds.discover(), (2, []))
            self.assertEqual(ai.asked, [["analytics engineer", "chef"]])  # excluded titles are not paid for
            self.assertEqual(set(Job.objects.filter(source="greenhouse", status="new").values_list("title", "description")),
                             {("Data Engineer", "Text"), ("Analytics Engineer", "Text")})
            self.assertEqual(Job.objects.get(source="ashby").status, "new")
            feeds.discover()
            self.assertEqual(len(ai.asked), 1)
        cfg = Config.load()
        cfg.sponsor_filter = "any"
        self.assertEqual([j.title for j in pipeline.filter_new(cfg)][0], "Data Engineer")  # scored before related ones
        cfg.related_titles = False
        self.assertEqual(feeds.basic_filter(Job(title="Analytics Engineer", company="C"), cfg), feeds.OTHER_ROLE)


@override_settings(LLM_PROVIDER="claude")
class Companies(TestCase):
    def setUp(self):
        self.cfg = Config.objects.create(pk=1, target_titles="data engineer", use_jobright=False, use_foorilla=False)

    def reply(self, r):
        self.calls.append(str(r.url))
        if "raw.githubusercontent" in str(r.url):
            return httpx.Response(200, text=json.dumps([{"url": u} for u in (
                "https://jobs.lever.co/newco/123", "https://jobs.lever.co/gone/1", "https://jobs.ashbyhq.com/Known/1", "https://evil.example/x",
                "https://boards.greenhouse.io/embed/job_app?for=fabrikam&token=1")]))
        if "/gone" in r.url.path:
            return httpx.Response(404)
        return httpx.Response(200, json=[{"id": "1", "text": "Chef", "hostedUrl": "http://x", "applyUrl": "http://x"}] if "lever" in r.url.host else {"jobs": [
            {"id": 1, "title": "Chef", "location": "Austin" if "ashby" in r.url.host else {"name": "Austin"}, "jobUrl": "http://x"}]})

    def refresh(self):
        self.calls = []
        with mock.patch.object(feeds, "ALL_BOARDS", ["ashby:known"]), httpx.Client(transport=httpx.MockTransport(self.reply)) as client:
            return companies.refresh(client, Config.load())

    def search(self, handler):
        real = anthropic.Anthropic
        return mock.patch("anthropic.Anthropic", lambda **kw: real(api_key="x", max_retries=0, http_client=httpx2.Client(transport=httpx2.MockTransport(handler))))

    def test_lists_and_web_search(self):
        sent = []

        def claude(r):
            sent.append(json.loads(r.content))
            if "allowed_domains" in sent[-1]["tools"][0]:
                return httpx2.Response(400, json={"type": "error", "error": {"type": "invalid_request_error", "message": "domains not accessible"}})
            return httpx2.Response(200, json={
                "id": "m", "type": "message", "role": "assistant", "model": titles.MODEL, "stop_reason": "end_turn", "stop_sequence": None, "content": [
                    {"type": "server_tool_use", "id": "a", "name": "web_search", "input": {"query": "fintech data engineer"}},
                    {"type": "web_search_tool_result", "tool_use_id": "a", "content": [
                        {"type": "web_search_result", "url": "https://jobs.ashbyhq.com/Webco/9", "title": "t", "encrypted_content": "e", "page_age": None}]},
                    {"type": "web_search_tool_result", "tool_use_id": "b", "content": {"type": "web_search_tool_result_error", "error_code": "unavailable"}},
                    {"type": "text", "text": "done"}],
                "usage": {"input_tokens": 10000, "output_tokens": 100, "server_tool_use": {"web_search_requests": 2, "web_fetch_requests": 0}}})
        CompanyBoard.objects.create(key="traced", source="lever", board="traced")
        with self.search(claude):
            self.assertEqual(self.refresh(), [])
        self.assertEqual(dict(Board.objects.values_list("line", "live")),
                         {"lever:newco": True, "lever:gone": False, "greenhouse:fabrikam": True, "ashby:Webco": True})
        self.assertEqual(AICall.objects.get().cost, Decimal("0.02105"))
        self.assertEqual((sent[-1]["model"], sent[-1]["tools"][0]["max_uses"]), ("claude-haiku-5-5", 5))
        line = Activity.objects.get()
        self.assertEqual(line.text, "2 new companies from public job lists, 1 from web search")
        self.assertIn("fintech data engineer", line.got)
        boards = feeds.all_boards(Config.load())
        self.assertTrue({"lever:newco", "ashby:Webco", "lever:traced"} <= set(boards))
        self.assertNotIn("lever:gone", boards)
        self.refresh()
        self.assertEqual(self.calls, [])  # once a week

    def test_without_a_key_the_free_part_still_works(self):
        refuse = lambda r: httpx2.Response(401, json={"type": "error", "error": {"type": "authentication_error", "message": "bad key"}})
        with self.search(refuse):
            self.assertIn("not searched", self.refresh()[0])
        self.assertTrue(Board.objects.filter(line="lever:newco", live=True).exists())
        self.assertLess(Config.load().companies_checked, timezone.now() - timedelta(days=5))  # tries again tomorrow

    def test_a_link_cut_in_two_is_still_read(self):
        text = json.dumps([{"url": f"https://jobs.lever.co/co-{i}/1"} for i in range(9000)])
        with httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, text=text))) as client:
            self.assertEqual(len(companies.from_lists(client)[0]), 9000)


class Places(TestCase):
    def test_in_the_united_states(self):
        for loc, want in {"Austin, TX": True, "San Francisco": True, "Boulder, CO": True, "Tempe AZ": True, "London, UK; New York, NY": True,
                          "Remote (United States | Canada)": True, "Paris, Texas": True, "Bengaluru, IN": False, "Manila": False, "Remote - EMEA": False,
                          "Toronto, Ontario": False, "Surrey, BC": False, "Remote": None, "Hybrid": None, "": None}.items():
            with self.subTest(loc):
                self.assertIs(in_country(loc, "US"), want)
        self.assertTrue(in_country("HQ", "US", "US"))
        self.assertFalse(in_country("HQ", "US", "DE"))

    def test_only_the_chosen_country_is_kept(self):
        def kept(places, remote_ok=True):
            cfg = Config(locations=places, remote_ok=remote_ok)
            return [x for x in ("Austin, TX", "Berlin", "Remote", "Remote - Germany", "Remote - US", "Hybrid")
                    if not feeds.basic_filter(Job(title="T", company="C", location=x, remote="Remote" in x), cfg)]
        self.assertEqual(kept("United States"), ["Austin, TX", "Remote", "Remote - US"])
        self.assertEqual(kept("usa", remote_ok=False), ["Austin, TX", "Remote - US"])
        self.assertEqual(kept("United States\nBerlin"), ["Austin, TX", "Berlin", "Remote", "Remote - US"])
        self.assertEqual(kept("Germany"), ["Berlin", "Remote", "Remote - Germany"])
        self.assertEqual(kept("Berlin", remote_ok=False), ["Berlin"])
        self.assertEqual(len(kept("")), 6)

    def test_scored_jobs_elsewhere_are_not_queued(self):
        Config.objects.create(pk=1, locations="United States", sponsor_filter="any")
        for i, place in enumerate(("Berlin", "Austin, TX")):
            Job.objects.create(source="x", board="x", external_id=i, company="C", title="T", location=place, status="matched", fit_score=90, url="http://x", apply_url="http://x")
        self.assertEqual(pipeline.queue_matches(), 1)
        self.assertEqual(Job.objects.get(status="skipped").skip_reason, "Location does not match")

    def test_ashby_offices(self):
        job = {"id": "1", "title": "T", "jobUrl": "http://x", "location": "HQ", "address": {"postalAddress": {"addressCountry": "USA"}}}
        with httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, json={"jobs": [
                job, {**job, "location": "London", "secondaryLocations": [{"location": "New York"}]}]}))) as client:
            self.assertEqual([(r["location"], r["country"]) for r in feeds.ashby(client, "x")], [("HQ", "US"), ("London; New York", "")])

    def test_sponsorship_when_a_job_is_open_in_several_countries(self):
        Sponsor.objects.create(key="acme", country="US", note="Has sponsored")
        cfg = Config()
        self.assertEqual(sponsorship.block(Job(company="Acme", location="London; New York"), cfg), "")
        self.assertNotEqual(sponsorship.block(Job(company="Acme", location="London; Paris"), cfg), "")
