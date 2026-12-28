from datetime import timedelta

from django.conf import settings
from django.utils import timezone

from .models import Application, Config

S = Application.Status


def shell(request):
    cfg = Config.load()
    alive = bool(cfg.heartbeat and cfg.heartbeat > timezone.now() - timedelta(minutes=15))
    count = lambda *s: Application.objects.filter(status__in=s).count()
    return {"cfg": cfg, "worker_alive": alive, "agent_here": settings.AGENT_HERE, "has_password": bool(settings.DASHBOARD_PASSWORD), "demo_ai": settings.LLM_PROVIDER == "demo", "nav": [
        ("applied", "Applied", None), ("queue", "Queue", count(S.READY)),
        ("needs", "Needs you", count(S.NEEDS_YOU, S.UNCONFIRMED)),
        ("costs", "Costs", None), ("funnel", "Funnel", None), ("settings", "Settings", None)]}
