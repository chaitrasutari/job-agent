import logging
import time
from datetime import timedelta

from django.core.management.base import BaseCommand
from django.db import close_old_connections
from django.utils import timezone

from agent.models import Config
from agent.services import activity, pipeline
from agent.services.llm import AIUnavailable


class Command(BaseCommand):
    help = "Runs the agent: finds jobs, prepares applications and sends approved ones."

    def add_arguments(self, parser):
        parser.add_argument("--once", action="store_true", help="Search once, clear the queue, then stop.")

    def handle(self, *args, once=False, **kw):
        logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
        self.stdout.write("Worker started")
        activity.is_worker = True
        activity.interrupted()
        while True:
            close_old_connections()
            busy = False
            cfg = Config.load()
            Config.objects.filter(pk=1).update(heartbeat=timezone.now())
            if not cfg.paused and not pipeline.ready_to_run():
                try:
                    due = not cfg.last_search or cfg.last_search < timezone.now() - timedelta(hours=cfg.search_hours)
                    if due or once:
                        new, scored, problems = pipeline.search_and_score()
                        logging.info("Search: %s new, %s scored, %s problems", new, scored, len(problems))
                        Config.objects.filter(pk=1).update(notice="\n".join(problems)[:2000])
                    pipeline.queue_matches()
                    while pipeline.work_once():
                        busy = True
                        Config.objects.filter(pk=1).update(heartbeat=timezone.now())
                        if Config.load().paused:
                            break
                except AIUnavailable as e:
                    # Stop spending attempts until the user fixes it.
                    Config.objects.filter(pk=1).update(paused=True, notice=f"Paused: {e}"[:2000])
                    logging.error("Paused: %s", e)
            if once:
                return
            time.sleep(1 if busy else 5)
