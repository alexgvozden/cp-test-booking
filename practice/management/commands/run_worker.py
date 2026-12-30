import logging
import signal
import sys
import time

from django.core.management.base import BaseCommand
from django.db import close_old_connections, connection
from django.utils import timezone

from practice.worker import send_due_messages

logger = logging.getLogger("practice.worker")


def _reset_connections():
    try:
        if connection.in_atomic_block:
            return
    except Exception:
        pass
    close_old_connections()


class Command(BaseCommand):
    help = "Loops every 30 seconds sending reminder and thank-you mails."

    def add_arguments(self, parser):
        parser.add_argument(
            "--interval",
            type=float,
            default=30.0,
            help="Seconds between runs (default 30).",
        )
        parser.add_argument(
            "--once",
            action="store_true",
            help="Run one pass and exit.",
        )

    def handle(self, *args, **options):
        interval = max(1.0, options["interval"])
        once = options["once"]
        running = True

        def stop(signum, frame):
            nonlocal running
            running = False

        try:
            signal.signal(signal.SIGTERM, stop)
            signal.signal(signal.SIGINT, stop)
        except ValueError:
            pass

        self.stdout.write(
            f"Worker started at {timezone.now().isoformat()} (every {interval:g}s)"
        )
        self.stdout.flush()
        ticks = 0
        try:
            while running:
                ticks += 1
                try:
                    _reset_connections()
                    sent = send_due_messages()
                    if sent["reminder"] or sent["thanks"]:
                        self.stdout.write(
                            f"{timezone.now().isoformat()} sent "
                            f"{sent['reminder']} reminder(s) and {sent['thanks']} thank-you(s)"
                        )
                        self.stdout.flush()
                    else:
                        logger.debug("worker pass %s: nothing due", ticks)
                except Exception:
                    logger.exception("worker pass failed; trying again next interval")
                    _reset_connections()
                if once or not running:
                    break
                time.sleep(interval)
        except KeyboardInterrupt:
            pass
        self.stdout.write("Worker stopped.")
        sys.stdout.flush()
