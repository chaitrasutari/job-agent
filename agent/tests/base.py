import tempfile
import threading
from pathlib import Path

from django.conf import settings
from django.test import override_settings

from agent.models import Config, Fact, Profile, VisaAnswer
from agent.services.resume import import_resume
from demo_site import server

SAMPLE = settings.BASE_DIR / "demo_site" / "sample_resume.txt"


def set_up_user():
    import_resume("sample_resume.txt", SAMPLE.read_bytes())
    Fact.objects.update(confirmed=True)
    VisaAnswer.objects.create(country="US", authorized=True, needs_now=False, needs_future=False)
    cfg = Config.load()
    cfg.all_companies = False
    cfg.target_titles, cfg.boards, cfg.paused, cfg.use_jobright = "engineer", "demo:practice", False, False
    cfg.save()
    return Profile.load()


class DemoSite:
    """Practice site on a random port, with its own data folder."""

    @classmethod
    def setUpClass(cls):
        cls.site = server.serve(0)
        threading.Thread(target=cls.site.serve_forever, daemon=True).start()
        cls.tmp = tempfile.TemporaryDirectory()
        cls.over = override_settings(DEMO_SITE=f"http://127.0.0.1:{cls.site.server_port}", ALLOW_DEMO_SITE=True,
                                     DATA_DIR=Path(cls.tmp.name), LLM_PROVIDER="demo")
        cls.over.enable()
        super().setUpClass()

    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        cls.over.disable()
        cls.site.shutdown()
        cls.site.server_close()
        cls.tmp.cleanup()

    def setUp(self):
        server.RECEIVED.clear()
