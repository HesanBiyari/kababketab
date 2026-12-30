import logging
import os
import subprocess
import time
from http.client import HTTPConnection, HTTPException
from logging.handlers import WatchedFileHandler
from datetime import timedelta
from pathlib import Path
from tempfile import NamedTemporaryFile

from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError, close_old_connections, connection, transaction
from django.utils import timezone

from store.catalog_bot import catalog_worker_lock, run_job
from store.catalog_source_state import source_blocked_today
from store.iran_cover import cleanup_due_cover
from store.iran_engine import log_event
from store.iran_fast import run_fast
from store.iran_rebuild import REBUILD_MODES, run_rebuild
from store.iran_live import NETWORK_MODES, run_live
from store.models import CatalogBotJob as Job

logger = logging.getLogger(__name__)


class StorefrontPacer:
    """Leave the queue untouched while the web app is slow to answer a cheap request."""

    def __init__(self, port):
        self.port = port
        self.paused = False
        self.healthy_samples = 0
        self.next_probe = 0

    def ready(self):
        now = time.monotonic()
        if now < self.next_probe:
            return not self.paused

        self.next_probe = now + 10
        client = HTTPConnection("127.0.0.1", self.port, timeout=1)
        try:
            client.request("HEAD", "/robots.txt", headers={
                "Host": "kababoketab.ir", "X-Forwarded-Proto": "https",
            })
            with client.getresponse() as response:
                status = response.status
        except (OSError, HTTPException):
            status = None
        finally:
            client.close()

        elapsed = time.monotonic() - now
        if not self.paused and (status != 200 or elapsed >= 0.6):
            self.paused = True
            logger.info("Catalog pacing paused: storefront status=%s response_seconds=%.3f", status, elapsed)
        elif self.paused:
            self.healthy_samples = self.healthy_samples + 1 if status == 200 and elapsed <= 0.35 else 0
            if self.healthy_samples >= 2:
                self.paused = False
                self.healthy_samples = 0
                logger.info("Catalog pacing resumed: storefront response_seconds=%.3f", elapsed)
        return not self.paused


def backup_database(directory, job_id):
    db = connection.settings_dict
    variables = {
        "NAME": "PGDATABASE", "USER": "PGUSER", "PASSWORD": "PGPASSWORD",
        "HOST": "PGHOST", "PORT": "PGPORT",
    }
    env = {**os.environ, **{name: str(db[key]) for key, name in variables.items()}}
    with NamedTemporaryFile(dir=directory, prefix=f"catalog-{job_id}-", suffix=".partial", delete=False) as temp:
        partial = Path(temp.name)
    try:
        subprocess.run(
            ["pg_dump", "-Fc", "-f", str(partial)], env=env, check=True,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=900,
        )
        subprocess.run(
            ["pg_restore", "-l", str(partial)], check=True,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60,
        )
        backup = partial.rename(partial.with_suffix(".dump"))
    finally:
        partial.unlink(missing_ok=True)
    return backup


class Command(BaseCommand):
    help = "پردازش صف بات ایران‌کتاب. حالت زنده به فایل نیاز ندارد."

    def add_arguments(self, parser):
        parser.add_argument(
            "--source", type=Path, default=os.getenv("KABAB_CATALOG_CSV") or None
        )
        parser.add_argument("--loop", action="store_true")
        parser.add_argument("--backup-dir", type=Path, help="Verified PostgreSQL backup before each write job")
        parser.add_argument("--workers", type=int, default=3)
        parser.add_argument("--delay", type=float, default=os.getenv("KABAB_IRANKETAB_DELAY", "2"))
        parser.add_argument("--resume", type=int, help="شناسه اجرای زنده متوقف‌شده")
        parser.add_argument("--log-file", type=Path, default=None, help="مسیر فایل لاگ اجرای سرور")
        parser.add_argument("--storefront-probe-port", type=int, default=os.getenv("KABAB_CATALOG_STOREFRONT_PORT", "0"))

    def handle(self, *args, **opts):
        if not 1 <= opts["workers"] <= 6 or not (0.25 <= opts["delay"] <= 5.0):
            raise CommandError(
                "تعداد پردازشگر ۱ تا ۶ و فاصله درخواست بین ۰٫۲۵ تا ۵ ثانیه مجاز است."
            )
        if opts.get("backup_dir") and connection.vendor != "postgresql":
            raise CommandError("--backup-dir requires PostgreSQL")
        if not 0 <= opts["storefront_probe_port"] <= 65535:
            raise CommandError("--storefront-probe-port must be between 0 and 65535")
        channels = {}
        if opts.get("log_file"):
            handler = WatchedFileHandler(opts["log_file"], encoding="utf-8")
            handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
            for name in ("store.iran_live", "store.iran_fast", "store.iran_engine", "store.catalog_bot", "store.management.commands.run_catalog_bot_job"):
                channel = logging.getLogger(name)
                channels[channel] = channel.level
                channel.setLevel(logging.INFO)
                channel.addHandler(handler)
        try:
            self.run_worker(opts)
        finally:
            for channel, level in channels.items():
                channel.removeHandler(handler)
                channel.setLevel(level)
            if channels:
                handler.close()

    def run_worker(self, opts):
        port = opts.get("storefront_probe_port")
        pacer = StorefrontPacer(port) if opts["loop"] and port else None
        next_cover_cleanup = 0
        while True:
            if not connection.in_atomic_block:
                close_old_connections()
            if pacer and not pacer.ready():
                time.sleep(5)
                continue
            postgres = connection.vendor == "postgresql"
            worked = False
            with catalog_worker_lock() as locked:
                if locked:
                    if opts["loop"] and time.monotonic() >= next_cover_cleanup:
                        next_cover_cleanup = time.monotonic() + 60
                        try:
                            cleanup_due_cover()
                        except DatabaseError:
                            logger.warning("Catalog cover cleanup could not reach the database")
                    worked = self.process(opts, postgres)
                    opts["resume"] = None
                elif opts["resume"]:
                    raise CommandError("پردازشگر دیگری فعال است.")
            if not opts["loop"]:
                return
            time.sleep(0.1 if worked else 5)

    def process(self, opts, postgres):
        with transaction.atomic():
            jobs = Job.objects.select_for_update()
            if opts["resume"]:
                job = jobs.filter(
                    pk=opts["resume"], mode__in=NETWORK_MODES, status__in=["failed", "paused", "running"]
                ).first()
                if not job:
                    raise CommandError("اجرای زنده متوقف‌شده پیدا نشد.")
                job.summary.pop("error", None)
                job.summary["failed_batches"] = 0
            else:
                job = jobs.filter(status="running").first()
                if job and (not postgres or job.mode not in NETWORK_MODES):
                    return False
                if not job:
                    queue = jobs.filter(status="queued")
                    job = queue.filter(
                        mode=Job.Mode.LIVE_BOTH, preview=False, summary__has_key="nightly_started"
                    ).order_by("pk").first()
                    if not job:
                        job = queue.exclude(summary__has_key="turn").order_by("pk").first()
                    if not job:
                        job = queue.order_by("summary__turn", "pk").first()
            if job is None:
                return False
            if opts["resume"]:
                job.summary.pop("backup_path", None)
            job.status = "running"
            job.finished_at = None
            job.save(update_fields=["status", "finished_at", "summary"])
        try:
            done = True
            if opts.get("backup_dir") and not job.preview and not job.summary.get("backup_path"):
                try:
                    backup = backup_database(opts["backup_dir"], job.pk)
                except (OSError, subprocess.SubprocessError):
                    raise ValueError("بکاپ پایگاه داده ناموفق بود؛ اجرای واقعی متوقف شد.") from None
                job.summary["backup_path"] = str(backup)
                job.save(update_fields=["summary"])
                logger.info("Verified database backup for job %s: %s", job.pk, backup)
            if job.mode in NETWORK_MODES:
                backoff = Job.objects.filter(summary__has_key="backoff_on", finished_at__gte=timezone.now() - timedelta(hours=24)).order_by("-finished_at").first()
                if source_blocked_today() or (
                    backoff and backoff.summary["backoff_on"] == timezone.localdate().isoformat()
                ):
                    raise ValueError("درخواست‌های ایران‌کتاب پس از محدودیت تا فردا متوقف هستند.")
                delay = float(job.summary.setdefault("configured_delay", job.summary.get("request_delay") or opts["delay"]))
                if backoff and backoff.summary.get("rate_trial", "") == os.getenv("KABAB_IRANKETAB_RATE_TRIAL", ""):
                    delay = max(delay, backoff.summary["next_delay"])
                job.summary["request_delay"] = delay
                if job.mode == Job.Mode.FAST and not job.summary.get("phase"):
                    summary, done = run_fast(job, delay, publisher_budget=1 if opts["loop"] else None)
                elif job.mode in REBUILD_MODES and (
                    job.summary.get("edition_policy") == "iranketab_only"
                    or job.mode in {Job.Mode.REBUILD, Job.Mode.LIVE_META, Job.Mode.LIVE_COVERS}
                ):
                    summary, done = run_rebuild(
                        job, opts["workers"], delay, backup_verified=bool(job.summary.get("backup_path"))
                    )
                elif job.mode == Job.Mode.FAST:
                    summary, done = run_fast(job, delay, publisher_budget=1 if opts["loop"] else None)
                else:
                    summary, done = run_live(
                        job, opts["workers"], delay, one_batch=opts["loop"]
                    )
                if not done:
                    summary["turn"] = time.time_ns()
            else:
                source = opts["source"]
                if not source or not source.is_file():
                    raise ValueError(
                        "برای حالت فایلی مسیر CSV سرور را با KABAB_CATALOG_CSV تنظیم کنید."
                    )
                summary = run_job(job, source)
            status = (
                "failed"
                if summary.get("budget_exhausted") or summary["failed_batches"] or (done and (summary.get("quarantined") or summary.get("skipped_publishers")))
                else ("done" if done else "queued")
            )
            if (
                done
                and summary.get("checked")
                and (summary.get("work_errors") if job.mode == Job.Mode.LIVE_IMPORT else summary.get("errors")) == summary.get("checked")
            ):
                status = "failed"
                summary["error"] = (
                    "هیچ صفحه‌ای با موفقیت بررسی نشد. پس از رفع خطا اجرای تازه ثبت کنید."
                )
        except Exception as exc:
            logger.exception("Catalog job %s failed", job.pk)
            job.refresh_from_db(fields=["summary"])
            summary = {
                **job.summary,
                "error": str(exc)
                if type(exc) is ValueError
                else "خطای اجرا، گزارش سرور را بررسی کنید.",
            }
            status = "failed"
        current_status = Job.objects.filter(pk=job.pk).values_list("status", flat=True).first()
        if current_status == "paused":
            Job.objects.filter(pk=job.pk, status="paused").update(summary=summary)
            status = "paused"
        else:
            Job.objects.filter(pk=job.pk, status="running").update(
                summary=summary,
                status=status,
                finished_at=None if status == "queued" else timezone.now(),
            )
        if status != "queued" and summary.get("nightly_started"):
            counts = {key: summary.get(key, 0) for key in (
                "checked", "available", "unavailable", "unknown_stock", "prices", "stocks",
                "errors", "warnings", "quarantined", "requests", "missed_zeroed",
            )}
            total = summary.get("total")
            remaining = None if total is None else max(0, total - counts["checked"] - counts["quarantined"])
            log_event("nightly_finished", job_id=job.pk, status=status, total=total,
                      remaining=remaining, budget_exhausted=bool(summary.get("budget_exhausted")), **counts)
        if status != "queued":
            self.stdout.write(
                f"job={job.pk} status={status} updated={summary.get('updated', 0)}"
            )
        return True

